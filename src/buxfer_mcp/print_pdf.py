#!/usr/bin/env python3
"""Print a page of HTML (stdin) as a PDF (stdout), in a hidden browser window.

Run by download_membership_invoice as a separate process. The page can't run scripts or load anything, and the
browser has a fresh profile, without the Buxfer session. Exit code: 0 with the PDF, NO_BROWSER, or another number
when printing failed. Nothing about the page goes to stderr."""
import os
import sys

if not __package__:  # run by path: make the package importable
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from buxfer_mcp import login

NO_BROWSER = 3
FAILED = 4
MARGIN = "10mm"
SCALE = 0.75  # leaves room for the 980 px that Buxfer's invoice takes on a screen
PAPER = "<style>html, body { background: white !important; }</style>"  # not the grey around the page on a screen
# A proxy that isn't there, for every address: `offline` and `route` don't stop <object>, <embed> and refreshes from
# opening a connection
NO_NETWORK = ("--proxy-server=http://127.0.0.1:9", "--proxy-bypass-list=<-loopback>")


def print_page(p, html):
    """The PDF's bytes, or None when no browser opens."""
    try:
        browser, _, _ = login.launch(p, headless=True, args=NO_NETWORK)
    except Exception:
        return None
    try:
        context = browser.new_context(java_script_enabled=False, offline=True, device_scale_factor=2)
        page = context.new_page()
        page.route("**/*", lambda route: route.abort())
        page.emulate_media(media="screen")  # Buxfer's styles are for the screen, sharp logo included
        page.set_content(html + PAPER, wait_until="load", timeout=15000)
        return page.pdf(format="Letter", print_background=True, scale=SCALE,
                        margin={side: MARGIN for side in ("top", "right", "bottom", "left")})
    finally:
        browser.close()


def main():
    html = sys.stdin.buffer.read().decode("utf-8", "replace")
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return NO_BROWSER
    try:
        with sync_playwright() as p:
            pdf = print_page(p, html)
    except Exception as e:
        print(f"Printing failed: {type(e).__name__}", file=sys.stderr)
        return FAILED
    if pdf is None:
        return NO_BROWSER
    sys.stdout.buffer.write(pdf)
    return 0


if __name__ == "__main__":
    sys.exit(main())
