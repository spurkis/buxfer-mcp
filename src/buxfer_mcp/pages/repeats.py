"""Buxfer's calendar of repeating transactions. See docs/website-api.md, "Repeating transactions"."""
import urllib.parse
from html.parser import HTMLParser

from .. import apix
from ..formatting import quote


class _LinkParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []

    def handle_starttag(self, tag, attrs):
        self.links += [v for k, v in attrs if k == "href" and v]


async def fetch_repeat_dates(repeat_id, offset):
    """{date: the link's own eventDate} of one repeat in Buxfer's calendar, offset months from this one. Only the
    links to /reminder?id=&eventDate= are read. An unreadable date in one stops it: taken for no date, it would look
    skipped or deleted."""
    body = await apix.site_request("GET", "/reminders", {"periodType": "month_current", "periodOffset": offset})
    apix.check_page(body, "Buxfer's calendar of repeating transactions returned an error")
    p = _LinkParser()
    p.feed(body.get("html") if isinstance(body.get("html"), str) else "")
    dates = {}
    for link in p.links:
        try:
            url = urllib.parse.urlsplit(link)
        except ValueError:
            continue
        query = urllib.parse.parse_qs(url.query)
        if url.path != "/reminder" or query.get("id") != [str(repeat_id)]:
            continue
        raw = (query.get("eventDate") or [""])[0]
        date = apix.parse_day(raw)
        if not date:
            raise apix.BuxferError("A date in Buxfer's calendar of repeating transactions couldn't be read; the website may "
                              "have changed", [f"Date: {quote(raw)}"])
        dates[date] = raw
    return dates
