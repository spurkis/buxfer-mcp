"""A web page of Buxfer's, reduced to its text, layout and inline styles, so that it can be kept as a file.

Only what is listed here is kept. Scripts, forms (which can hold a form token), links' addresses and comments are left
out. A stylesheet or an image is kept only when the caller gives its contents, which are built in: see pages/assets.py."""
from dataclasses import dataclass, field
from html import escape
from html.parser import HTMLParser

from .formatting import Problem

TAGS = {"div", "span", "p", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6", "b", "strong", "i", "em", "u", "small",
        "sup", "sub", "ul", "ol", "li", "dl", "dt", "dd", "address", "center", "table", "caption", "colgroup", "col",
        "thead", "tbody", "tfoot", "tr", "td", "th", "section", "header", "footer", "main", "article", "a"}
VOID = {"br", "hr", "col"}
ATTRIBUTES = {"class", "id", "style", "align", "valign", "width", "colspan", "rowspan", "cellpadding",
              "cellspacing"}
WITH_CONTENT = {"script", "noscript", "template", "iframe", "object", "svg", "math", "select", "textarea", "button", "title"}
POLICY = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:"
# so that a style can't load anything either


@dataclass
class Wanted:
    """What a page loads from elsewhere, by its address in the page, and the names a stylesheet can call its parts."""
    stylesheets: list = field(default_factory=list)
    images: list = field(default_factory=list)
    inline: list = field(default_factory=list)  # the CSS in the page itself
    names: set = field(default_factory=lambda: {"html", "body"})


class _Cleaner(HTMLParser):
    def __init__(self, loaded):
        super().__init__(convert_charrefs=True)
        self.loaded, self.wanted, self.body_tag = loaded, Wanted(), "<body>"
        self.body, self.styles, self._dropping, self._style = [], [], [], False

    def handle_starttag(self, tag, attrs):
        if tag in WITH_CONTENT:
            self._dropping.append(tag)
        elif self._dropping:
            return
        elif tag == "style":
            self._style = True
            self._open_style(dict(attrs).get("media"))
        elif tag == "link":
            self._stylesheet(dict(attrs))
        elif tag in TAGS or tag in ("body", "img"):
            self._name(tag, attrs)
            kept = "".join(f' {k}="{escape(v or "")}"' for k, v in attrs if k in ATTRIBUTES)
            if tag == "body":
                self.body_tag = f"<body{kept}>"  # its classes are what much of a stylesheet hangs on
            elif tag == "img":
                self._image(dict(attrs), kept)
            else:
                self.body.append(f"<{tag}{kept}>")

    def _name(self, tag, attrs):
        a = dict(attrs)
        self.wanted.names |= {tag, f"#{a.get('id')}", *(f".{c}" for c in (a.get("class") or "").split())}
        if a.get("style"):
            self.wanted.inline.append(a["style"])

    def _stylesheet(self, a):
        rel, address = (a.get("rel") or "").lower().split(), a.get("href")
        if address and "stylesheet" in rel and "alternate" not in rel:
            self.wanted.stylesheets.append(address)
            if self.loaded.get(address):
                self._open_style(a.get("media"))
                self.styles += [self.loaded[address].replace("<", ""), "</style>"]

    def _open_style(self, media):
        self.styles.append("<style" + (f' media="{escape(media)}"' if media else "") + ">")

    def _image(self, a, kept):
        address = a.get("src") or ""
        inside = address.lower().startswith("data:image/")
        if address and not inside:
            self.wanted.images.append(address)
        source = address if inside else self.loaded.get(address)
        if source:
            size = "".join(f' {k}="{escape(a[k])}"' for k in ("alt", "height") if a.get(k))
            self.body.append(f'<img{kept}{size} src="{escape(source)}">')
        else:
            self.body.append(escape(a.get("alt") or ""))

    def handle_startendtag(self, tag, attrs):
        if tag not in ("svg", "math"):  # a browser takes any other tag here as open, whatever its slash says
            self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag in self._dropping:
            del self._dropping[self._dropping.index(tag):]
        elif tag == "style" and self._style:
            self._style = False
            self.styles.append("</style>")
        elif not self._dropping and tag in TAGS - VOID:
            self.body.append(f"</{tag}>")

    def handle_data(self, data):
        if self._dropping:
            return
        if self._style:
            self.wanted.inline.append(data)
            self.styles.append(data.replace("<", ""))  # nothing in it can end the style element
        else:
            self.body.append(escape(data))

    def cut_short(self):
        """Whether an element whose text isn't kept was never closed, so that the rest of the page went with it."""
        return bool(self._dropping or self._style)


def _clean(html, loaded):
    p = _Cleaner(loaded)
    p.feed(html)
    p.close()
    return p


def wanted(html):
    """What the page would load from elsewhere, leaving out the parts that safe_page drops."""
    return _clean(html, {}).wanted


def safe_page(html, title, loaded=None):
    """html as a whole page that runs and loads nothing. loaded: {address in the page: its CSS, or the image as a data:
    address}. Raises Problem when part of its text would be lost."""
    p = _clean(html, loaded or {})
    if p.cut_short():
        raise Problem("Buxfer's page has a part that never ends, so what follows would be missing. Nothing was saved. "
                      "The website may have changed.")
    return ('<!DOCTYPE html>\n<html><head><meta charset="utf-8">'
            f'<meta http-equiv="Content-Security-Policy" content="{POLICY}"><title>{escape(title)}</title>'
            f'{"".join(p.styles)}</head>\n{p.body_tag}{"".join(p.body)}</body></html>\n')
