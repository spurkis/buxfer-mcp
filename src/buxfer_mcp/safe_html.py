"""A web page of Buxfer's, reduced to its text, layout and inline styles, so that it can be kept as a file.

Only what is listed here is kept. Scripts, forms (which can hold a form token), links' addresses, comments and anything
loaded from elsewhere are left out."""
from html import escape
from html.parser import HTMLParser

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
        elif tag in TAGS:
            kept = "".join(f' {k}="{escape(v or "")}"' for k, v in attrs if k in ATTRIBUTES)
            self.body.append(f"<{tag}{kept}>")

    def handle_startendtag(self, tag, attrs):
        if tag not in WITH_CONTENT:
            self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag in self._dropping:
            del self._dropping[self._dropping.index(tag):]
        elif tag == "style":
            self._style = False
        elif not self._dropping and tag in TAGS - VOID:
            self.body.append(f"</{tag}>")

    def handle_data(self, data):
        if self._dropping:
            return
        if self._style:
            self.styles.append(data.replace("<", ""))  # nothing in it can end the style element
        else:
            self.body.append(escape(data))


def safe_page(html, title):
    """html as a whole page that runs and loads nothing."""
    p = _Cleaner()
    p.feed(html)
    p.close()
    return ('<!DOCTYPE html>\n<html><head><meta charset="utf-8">'
            f'<meta http-equiv="Content-Security-Policy" content="{POLICY}"><title>{escape(title)}</title>'
            f'<style>{"".join(p.styles)}</style></head>\n<body>{"".join(p.body)}</body></html>\n')
