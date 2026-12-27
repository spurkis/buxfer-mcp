"""Reading the forms in Buxfer's pages: their fields, check boxes and choices. Sends nothing."""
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


class _DropdownParser(HTMLParser):
    """Buxfer's own dropdowns (<div class="UIDropdown">): each option has class realOption, and the chosen one selected too.
    A dropdown lasts until the next one, so a <div> that a page forgets to close loses no choices. Its name is on the
    div, or only on the hidden input inside it."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.dropdowns = []  # [name, [option]]
        self.names = set()   # every name used in a dropdown, or after the first one
        self._option = None  # {"value", "text": all of it, "first": its text up to the next tag, "selected"}
        self._divs = 0       # how deep we are in the option
        self._first = False  # whether its first text can still come, or go on

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        classes = (a.get("class") or "").split() if tag == "div" else ()
        if self._option and self._option["first"].strip():
            self._first = False
        if "UIDropdown" in classes:
            self.dropdowns.append([a.get("name"), []])
            self._option = None
        if not self.dropdowns:
            return
        self.names.add(a.get("name"))
        dropdown = self.dropdowns[-1]
        if tag == "input" and not dropdown[0]:
            dropdown[0] = a.get("name")
        if "realOption" in classes:
            self._option = {"value": a.get("value") or "", "text": "", "first": "", "selected": "selected" in classes}
            self._divs, self._first = 1, True
            dropdown[1].append(self._option)
        elif tag == "div":
            self._divs += 1

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)  # <img/> closes nothing

    def handle_endtag(self, tag):
        self._first = False
        if tag == "div":
            self._divs -= 1
            if not self._divs:
                self._option = None

    def handle_data(self, data):
        if self._option:
            self._option["text"] += data
            if self._first:
                self._option["first"] += data


def _read_dropdowns(html):
    p = _DropdownParser()
    p.feed(html if isinstance(html, str) else "")
    return p


def parse_choices(html):
    """The choices of Buxfer's own dropdowns: {field name: [(value, all its text, whether it's selected)]}."""
    return {name: [(o["value"], " ".join(o["text"].split()), o["selected"]) for o in found]
            for name, found in _read_dropdowns(html).dropdowns if name and found}


def parse_form_options(html):
    """{field name: [(value, label)]} for the first form's selects and Buxfer's own dropdowns. A dropdown's label is the
    choice's first text, without what may come after it in tags of its own."""
    p = _FormParser()
    p.feed(html if isinstance(html, str) else "")
    return {**{k: [tuple(o) for o in v] for k, v in p.options.items()},
            **{name: [(o["value"], o["first"].strip()) for o in found]
               for name, found in _read_dropdowns(html).dropdowns if name and found}}


def is_fixed(html, name):
    """Whether a form gives this field without a choice: hidden inputs only, and none in one of Buxfer's own dropdowns,
    which keep their choice in a hidden input too. One after a dropdown counts as in it, to be safe."""
    p = _FormParser()
    p.feed(html if isinstance(html, str) else "")
    return p.kinds.get(name) == {"hidden"} and name not in _read_dropdowns(html).names
