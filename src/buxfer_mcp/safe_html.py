"""A web page of Buxfer's, reduced to its text, layout and inline styles, so that it can be kept as a file.

Only what is listed here is kept. Scripts, forms (which can hold a form token), links' addresses, comments and anything
loaded from elsewhere are left out."""
from html import escape
from html.parser import HTMLParser

from .formatting import Problem

TAGS = {"div", "span", "p", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6", "b", "strong", "i", "em", "u", "small",
        "sup", "sub", "ul", "ol", "li", "dl", "dt", "dd", "address", "center", "table", "caption", "colgroup", "col",
        "thead", "tbody", "tfoot", "tr", "td", "th", "section", "header", "footer", "main", "article"}
VOID = {"br", "hr", "col"}
ATTRIBUTES = {"class", "id", "style", "align", "valign", "width", "colspan", "rowspan"}
WITH_CONTENT = {"script", "noscript", "template", "iframe", "object", "svg", "math", "select", "textarea", "button", "title"}
POLICY = "default-src 'none'; style-src 'unsafe-inline'"  # so that a style can't load anything either


class _Cleaner(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.body, self.styles, self._dropping, self._style = [], [], [], False

    def handle_starttag(self, tag, attrs):
        if tag in WITH_CONTENT:
            self._dropping.append(tag)
        elif self._dropping:
            return
        elif tag == "style":
            self._style = True
            media = dict(attrs).get("media")
            self.styles.append("<style" + (f' media="{escape(media)}"' if media else "") + ">")
        elif tag in TAGS:
            kept = "".join(f' {k}="{escape(v or "")}"' for k, v in attrs if k in ATTRIBUTES)
            self.body.append(f"<{tag}{kept}>")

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
            self.styles.append(data.replace("<", ""))  # nothing in it can end the style element
        else:
            self.body.append(escape(data))

    def cut_short(self):
        """Whether an element whose text isn't kept was never closed, so that the rest of the page went with it."""
        return bool(self._dropping or self._style)


def safe_page(html, title):
    """html as a whole page that runs and loads nothing. Raises Problem when part of its text would be lost."""
    p = _Cleaner()
    p.feed(html)
    p.close()
    if p.cut_short():
        raise Problem("Buxfer's page has a part that never ends, so what follows would be missing. Nothing was saved. "
                      "The website may have changed.")
    return ('<!DOCTYPE html>\n<html><head><meta charset="utf-8">'
            f'<meta http-equiv="Content-Security-Policy" content="{POLICY}"><title>{escape(title)}</title>'
            f'{"".join(p.styles)}</head>\n<body>{"".join(p.body)}</body></html>\n')
