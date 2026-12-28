"""The stylesheets and images of a page of Buxfer's, fetched so that they can be built into a copy of it.

They come from fixed hosts, over HTTPS, and are asked for without the session, which the hosts don't need."""
import base64
import functools
import pathlib
import re
import urllib.parse

import httpx

from .. import apix, pacing
from ..version import USER_AGENT

HOSTS = ("www.buxfer.com", "dm19v66mgwhwp.cloudfront.net")  # Buxfer's website, and where it keeps its stylesheets
MAX_BYTES = 512 * 1024  # for one file
MAX_FILES = 10
TIMEOUT = 10  # seconds for one file: a page without it is still worth having
IMAGES = {b"\x89PNG\r\n\x1a\n": "image/png", b"\xff\xd8\xff": "image/jpeg", b"GIF8": "image/gif"}
COMMENT_RE = re.compile(r"/\*.*?(?:\*/|\Z)", re.S)
URL_RE = re.compile(r"""url\(\s*(["']?)([^"'()\s]{1,2000})\1\s*\)""", re.I)
FONTS = pathlib.Path(__file__).parent.parent / "fonts"


def data_uri(kind, data):
    return f"data:{kind};base64,{base64.b64encode(data).decode()}"


@functools.lru_cache
def lato():
    """The font of Buxfer's website, as CSS that loads nothing. A script of theirs gets it from Google; ours is here."""
    return URL_RE.sub(lambda m: f"url({data_uri('font/woff2', (FONTS / m[2]).read_bytes())})",
                      (FONTS / "lato.css").read_text("utf-8"))


def _applies(selectors, names):
    """Whether a rule may apply to a page with these names (tags, .classes and #ids). When unsure, it may."""
    for selector in selectors.split(","):
        plain = re.sub(r"\[[^\]]*\]|::?[\w-]+(\([^)]*\))?", "", selector)
        if all(n in names for n in re.findall(r"[.#]?[\w-]+", plain)):
            return True
    return selectors.strip().startswith("@")  # such as @font-face


class _Loader:
    def __init__(self, client):
        self.client, self.got, self.missing = client, {}, []

    async def fetch(self, address, base):
        """(the full address, its bytes), with None for a file that can't be had, which is noted in missing."""
        try:
            url = urllib.parse.urljoin(base, address)
            parts = urllib.parse.urlsplit(url)
        except ValueError:
            url, parts = address, None
        if url not in self.got:
            self.got[url] = None
            if parts and parts.scheme == "https" and parts.netloc in HOSTS and len(self.got) <= MAX_FILES:
                self.got[url] = await self._get(url)
            if self.got[url] is None:
                self.missing.append(url)
        return url, self.got[url]

    async def _get(self, url):
        try:
            r = await pacing.read(lambda: self.client.get(url, headers={"user-agent": USER_AGENT}), TIMEOUT)
        except (httpx.HTTPError, httpx.InvalidURL, pacing.BusyError):
            return None
        return r.content if r.status_code == 200 and 0 < len(r.content) <= MAX_BYTES else None

    async def image(self, address, base):
        """An image as a data: address, or None."""
        url, data = await self.fetch(address, base)
        kind = next((k for start, k in IMAGES.items() if data and data.startswith(start)), None)
        if data and not kind and url not in self.missing:
            self.missing.append(url)
        return data_uri(kind, data) if kind else None

    async def stylesheet(self, address, base, names):
        """A stylesheet's text with the images that the page uses built in, or None."""
        url, data = await self.fetch(address, base)
        if data is None:
            return None
        text = COMMENT_RE.sub("", data.decode("utf-8", "replace"))
        if "{" not in text or "<" in text:  # an error page, say
            self.missing.append(url)
            return None
        if "@import" in text.lower():  # more styles, which aren't followed
            self.missing.append(url)
        blocks = text.split("}")
        for i, block in enumerate(blocks):
            found = {m[2] for m in URL_RE.finditer(block) if not m[2].lower().startswith("data:")}
            if found:
                used = _applies(re.split("[{;]", block.rpartition("{")[0])[-1], names)
                images = {a: await self.image(a, url) if used else None for a in sorted(found)}
                blocks[i] = URL_RE.sub(lambda m: f"url({images[m[2]]})" if images.get(m[2]) else
                                       m[0] if m[2] not in images else "none", block)
        text = "}".join(blocks)
        return (lato() if "lato" in text.lower() else "") + text


async def load(wanted, base):
    """What a page asks for (safe_html.Wanted), as ({address in the page: CSS or data: address}, [what didn't load])."""
    if not wanted.stylesheets and not wanted.images:
        return {}, []
    loaded = {}
    async with apix.connect("loading an invoice's styles") as client:
        loader = _Loader(client)
        for address in dict.fromkeys(wanted.stylesheets):
            loaded[address] = await loader.stylesheet(address, base, wanted.names)
        for address in dict.fromkeys(wanted.images):
            loaded[address] = await loader.image(address, base)
    return {a: text for a, text in loaded.items() if text}, list(dict.fromkeys(loader.missing))
