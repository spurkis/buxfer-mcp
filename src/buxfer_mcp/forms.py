"""Reading the forms in Buxfer's pages: their fields, check boxes and choices. Sends nothing."""
import re
from html import unescape
from html.parser import HTMLParser


class _FormParser(HTMLParser):
    """Collect the first form's action and field values, as a browser would submit them."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.action, self.fields, self._textarea, self._select, self._forms = None, {}, None, None, 0
        self.options, self._option = {}, None  # select name -> [(value, label)]
        self.boxes, self.ticked = {}, set()  # check box name -> the value it posts when ticked; those ticked
        self.kinds = {}  # field name -> the kinds of control that have it

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form":
            self._forms += 1
            if self._forms == 1:
                self.action = a.get("action")
            return
        if self._forms > 1:
            return
        name = a.get("name")
        if tag == "input" and name:
            kind = (a.get("type") or "text").lower()
            self.kinds.setdefault(name, set()).add(kind)
            if kind == "checkbox":
                self.boxes[name] = a.get("value", "on")
                if "checked" in a:
                    self.ticked.add(name)
            if kind in ("checkbox", "radio"):
                if "checked" in a:
                    self.fields[name] = a.get("value", "on")
            elif kind not in ("submit", "button", "image", "file"):
                self.fields[name] = a.get("value", "")
        elif tag == "textarea" and name:
            self._textarea = name
            self.fields[name] = ""
        elif tag == "select" and name:
            self._select = name
            self.kinds.setdefault(name, set()).add("select")
            self.fields.setdefault(name, "")
        elif tag == "option" and self._select:
            if "selected" in a or not self.fields.get(self._select):
                self.fields[self._select] = a.get("value", "")
            self.options.setdefault(self._select, []).append([a.get("value", ""), ""])
            self._option = self.options[self._select][-1]

    def handle_endtag(self, tag):
        if tag == "textarea":
            self._textarea = None
        elif tag == "select":
            self._select = None
        if tag in ("option", "select"):
            self._option = None

    def handle_data(self, data):
        if self._textarea:
            self.fields[self._textarea] += data
        if self._option is not None:
            self._option[1] = (self._option[1] + data).strip()


def parse_form(html):
    """(action, fields) of the first form in html."""
    p = _FormParser()
    p.feed(html if isinstance(html, str) else "")
    return p.action, p.fields


def parse_boxes(html):
    """The first form's check boxes: ({name: value when ticked}, the names ticked). Its fields can't say which are
    ticked: a hidden field may share a box's name."""
    p = _FormParser()
    p.feed(html if isinstance(html, str) else "")
    return p.boxes, p.ticked


_DROPDOWN_RE = re.compile(r'<div (?:name="([^"]+)" )?[^>]*class="[^"]*UIDropdown')
_DROPDOWN_INPUT_RE = re.compile(r'<input[^>]*\bname="([^"]+)"')
_DROPDOWN_OPTION_RE = re.compile(r'class="[^"]*\brealOption\b[^"]*" value="([^"]*)"><div class="optionValue">(?:<[a-z][^>]*>)*([^<]*)<')


def parse_form_options(html):
    """{field name: [(value, label)]} for the selects and Buxfer's own dropdowns (<div class="UIDropdown">).
    A dropdown's name is on the div, or only on the hidden input inside it."""
    html = html or ""
    p = _FormParser()
    p.feed(html)
    options = {k: [tuple(o) for o in v] for k, v in p.options.items()}
    starts = [(m.start(), m.group(1)) for m in _DROPDOWN_RE.finditer(html)] + [(len(html), None)]
    for (start, name), (end, _) in zip(starts, starts[1:]):
        if not name:
            m = _DROPDOWN_INPUT_RE.search(html, start, end)
            name = m and m.group(1)
        found = [(unescape(v), unescape(l).strip()) for v, l in _DROPDOWN_OPTION_RE.findall(html, start, end)]
        if name and found:
            options[name] = found
    return options


def is_fixed(html, name):
    """Whether a form gives this field without a choice: hidden inputs only, and none inside one of Buxfer's own
    dropdowns, which keep their choice in a hidden input too."""
    html = html if isinstance(html, str) else ""
    p = _FormParser()
    p.feed(html)
    dropdowns = [m.start() for m in _DROPDOWN_RE.finditer(html)] + [len(html)]
    inside = any(re.search(rf'name="{re.escape(name)}"', html[a:b]) for a, b in zip(dropdowns, dropdowns[1:]))
    return p.kinds.get(name) == {"hidden"} and not inside


class _ChoicesParser(HTMLParser):
    """The choices of Buxfer's own dropdowns: {field name: [(value, label, whether it's selected)]}."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.choices, self.depth, self.name, self.found, self.option = {}, 0, None, [], None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        classes = (a.get("class") or "").split()
        if tag == "input" and self.depth and not self.name:
            self.name = a.get("name")
        if tag != "div":
            return
        if self.depth:
            self.depth += 1
        elif "UIDropdown" in classes:
            self.depth, self.name, self.found, self.option = 1, a.get("name"), [], None
        if self.depth and "realOption" in classes:
            self.option = [a.get("value") or "", "", "selected" in classes, self.depth]
            self.found.append(self.option)

    def handle_endtag(self, tag):
        if tag != "div" or not self.depth:
            return
        if self.option and self.depth == self.option[3]:
            self.option = None
        self.depth -= 1
        if not self.depth and self.name:
            self.choices[self.name] = [(v, " ".join(label.split()), on) for v, label, on, _ in self.found]

    def handle_data(self, data):
        if self.option:
            self.option[1] += data


def parse_choices(html):
    p = _ChoicesParser()
    p.feed(html if isinstance(html, str) else "")
    return p.choices
