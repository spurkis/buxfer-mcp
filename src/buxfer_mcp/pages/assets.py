"""The stylesheets and images of a page of Buxfer's, fetched so that they can be built into a copy of it.

They come from fixed hosts, over HTTPS, and are asked for without the session, which the hosts don't need."""
import asyncio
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
TOTAL_TIMEOUT = 20  # seconds for all of them
IMAGES = {b"\x89PNG\r\n\x1a\n": "image/png", b"\xff\xd8\xff": "image/jpeg", b"GIF8": "image/gif"}
COMMENT_RE = re.compile(r"/\*.*?(?:\*/|\Z)", re.S)
URL_RE = re.compile(r"""url\(\s*(?:"([^"\n]{1,2000})"|'([^'\n]{1,2000})'|([^"'()\s]{1,2000}))\s*\)""", re.I)
IMAGE_SET_RE = re.compile(r"image-set\(([^;{}]*)", re.I)  # which can also name an image without url()
STRING_RE = re.compile(r"""["']([^"']+)["']""")
FONTS = pathlib.Path(__file__).parent.parent / "fonts"


def _address(match):
    """The address in a match of URL_RE."""
    return (match[1] or match[2] or match[3]).strip()


def data_uri(kind, data):
    return f"data:{kind};base64,{base64.b64encode(data).decode()}"


@functools.lru_cache
def lato():
    """The font of Buxfer's website, as CSS that loads nothing. A script of theirs gets it from Google; ours is here."""
    return URL_RE.sub(lambda m: f"url({data_uri('font/woff2', (FONTS / _address(m)).read_bytes())})",
                      (FONTS / "lato.css").read_text("utf-8"))


def _applies(selectors, names):
    """Whether a rule may apply to a page with these names (tags, .classes and #ids). When unsure, it may."""
    for selector in selectors.split(","):
        plain = re.sub(r"\[[^\]]*\]|::?[\w-]+(\([^)]*\))?", "", selector)
        if all((n if n[0] in ".#" else n.lower()) in names for n in re.findall(r"[.#]?[\w-]+", plain)):
            return True
    return selectors.strip().startswith("@")  # such as @font-face


def _outside(css):
    """The addresses that some CSS loads: (those in url(), those that only an image-set() names)."""
    urls = {_address(m) for m in URL_RE.finditer(css)}
    sets = {s for m in IMAGE_SET_RE.finditer(css)
            for s in STRING_RE.findall(re.sub(r"(?i)type\([^)]*\)", "", URL_RE.sub("", m[1])))}
    return tuple(sorted(a for a in found if not a.lower().startswith("data:")) for found in (urls, sets))


def _blocks(css, names):
    """A stylesheet in pieces that "}" joins again, each with whether it may apply to the page."""
    for block in COMMENT_RE.sub("", css).split("}"):
        yield block, _applies(re.split("[{;]", block.rpartition("{")[0])[-1], names)


def _shown(url):
    """An address as an answer may show it: its host and path, as the rest could hold the person's details."""
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname or ""
    except ValueError:
        return "an address that can't be read"
    return host + parts.path if parts.scheme in ("http", "https") else f"{parts.scheme}: address"


class _Loader:
    def __init__(self, client):
        self.client, self.got, self.missing = client, {}, []
        self.end = asyncio.get_running_loop().time() + TOTAL_TIMEOUT

    def miss(self, url):
        if url not in self.missing:
            self.missing.append(url)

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
                self.miss(url)
        return url, self.got[url]

    async def _get(self, url):
        if asyncio.get_running_loop().time() >= self.end:
            return None
        send = pacing.read if url.startswith(apix.SITE + "/") else pacing.read_elsewhere
        try:
            async with asyncio.timeout_at(self.end):  # its wait for a turn included
                r = await send(lambda: self.client.get(url, headers={"user-agent": USER_AGENT}), TIMEOUT)
        except (httpx.HTTPError, httpx.InvalidURL, pacing.BusyError, TimeoutError):
            return None
        return r.content if r.status_code == 200 and 0 < len(r.content) <= MAX_BYTES else None

    async def image(self, address, base):
        """An image as a data: address, or None."""
        url, data = await self.fetch(address, base)
        kind = next((k for start, k in IMAGES.items() if data and data.startswith(start)), None)
        if not kind:
            self.miss(url)
        return data_uri(kind, data) if kind else None

    async def stylesheet(self, address, base, names):
        """A stylesheet's text with the images that the page uses built in, or None."""
        url, data = await self.fetch(address, base)
        if data is None:
            return None
        text = data.decode("utf-8", "replace")
        if "{" not in text or text.lstrip("\ufeff \t\r\n").startswith("<"):  # an error page, say
            self.miss(url)
            return None
        if "@import" in COMMENT_RE.sub("", text).lower():  # more styles, which aren't followed
            self.miss(url)
        blocks = []
        for block, used in _blocks(text, names):
            urls, sets = _outside(block)
            images = {a: await self.image(a, url) if used else None for a in urls}
            if used:
                self.not_followed(sets, url)
            blocks.append(URL_RE.sub(lambda m: m[0] if _address(m) not in images else
                                     f"url({images[_address(m)]})" if images[_address(m)] else "none", block))
        text = "}".join(blocks)
        return (lato() if "lato" in text.lower() else "") + text


    def not_followed(self, addresses, base):
        """Note images in places that Buxfer doesn't use today, so they aren't fetched."""
        for address in addresses:
            try:
                self.miss(urllib.parse.urljoin(base, address))
            except ValueError:
                self.miss(address)


async def load(wanted, base):
    """What a page asks for (safe_html.Wanted), as ({address in the page: CSS or data: address}, [what didn't load, as host
    and path])."""
    if not wanted.stylesheets and not wanted.images and not wanted.inline:
        return {}, []
    loaded = {}
    async with apix.connect("loading an invoice's styles") as client:
        loader = _Loader(client)
        for address in dict.fromkeys(wanted.stylesheets):
            loaded[address] = await loader.stylesheet(address, base, wanted.names)
        for address in dict.fromkeys(wanted.images):
            loaded[address] = await loader.image(address, base)
        for css in wanted.inline:
            for block, used in _blocks(css, wanted.names):
                if used:
                    loader.not_followed([a for found in _outside(block) for a in found], base)
    return {a: text for a, text in loaded.items() if text}, [_shown(url) for url in loader.missing]
