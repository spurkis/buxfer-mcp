"""MkDocs hooks for the project website (mkdocs.yml). They let the site use the repo's own files, not copies:

- README.md becomes the "Setup and use" page (guide.md), and the icons in assets/ the site's logo and favicon.
- The Decisions section of the nav lists every ADR in docs/ADR/, in number order.
- A link to a file outside docs/ (the README, LICENSE, a skill) points at the page or at GitHub, so the links
  that work on GitHub work on the site too.
"""
import posixpath
import re
from pathlib import Path

from mkdocs.structure.files import File

ROOT = Path(__file__).parent
GUIDE = "guide.md"  # the site's page for README.md
ICONS = ("assets/icon.svg", "assets/icon.png")
LINK = re.compile(r"(\]\()([^)\s]+)(\))")  # an inline Markdown link's target


def on_config(config):
    """Replace the nav entry "ADR/" with the ADR index and each ADR, titled by its first heading."""
    adrs = sorted((ROOT / "docs" / "ADR").glob("[0-9][0-9][0-9][0-9]-*.md"))
    entries = [{"Overview": "ADR/README.md"}] + [{title_of(path): f"ADR/{path.name}"} for path in adrs]

    def expand(items):
        return [{k: entries if v == "ADR/" else expand(v) if isinstance(v, list) else v for k, v in item.items()}
                if isinstance(item, dict) else item for item in items]

    config["nav"] = expand(config["nav"])
    return config


def title_of(path):
    heading = next((line for line in path.read_text(encoding="utf-8").splitlines() if line.startswith("# ")), path.stem)
    return heading.lstrip("# ").strip()


def on_files(files, config):
    """Add README.md as guide.md, and the icons, without copying them into docs/."""
    files.append(File.generated(config, GUIDE, content=guide_text()))
    for icon in ICONS:
        files.append(File.generated(config, icon, abs_src_path=str(ROOT / icon)))
    return files


def guide_text():
    """README.md, less the icon at its top (the theme shows it), under the page's own title."""
    lines = (ROOT / "README.md").read_text(encoding="utf-8").splitlines()
    lines = [line for line in lines if not line.startswith("<img ")]
    first = next(i for i, line in enumerate(lines) if line.startswith("# "))
    lines[first] = "# Setup and use"
    return "\n".join(lines) + "\n"


def on_page_markdown(markdown, page, config, files):
    """Point each relative link at the site's page for that file, or at the file on GitHub."""
    src = page.file.src_uri
    in_repo = "README.md" if src == GUIDE else f"docs/{src}"
    if src == GUIDE:
        page.edit_url = f"{config['repo_url'].rstrip('/')}/edit/main/README.md"
    here = posixpath.dirname(src) or "."

    def rewrite(match):
        target = match.group(2)
        if re.match(r"[a-z][a-z0-9+.-]*:|#|/", target, re.I):  # a URL, an anchor on this page, or a site path
            return match.group(0)
        path, _, anchor = target.partition("#")
        resolved = posixpath.normpath(posixpath.join(posixpath.dirname(in_repo), path))
        if resolved == "README.md":
            new = posixpath.relpath(GUIDE, here)
        elif resolved.startswith("docs/"):
            new = posixpath.relpath(resolved[len("docs/"):], here)
        else:
            new = f"{config['repo_url'].rstrip('/')}/blob/main/{resolved}"
        return f"{match.group(1)}{new}{'#' + anchor if anchor else ''}{match.group(3)}"

    return LINK.sub(rewrite, markdown)
