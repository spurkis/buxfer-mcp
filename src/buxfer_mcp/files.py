"""Saving a file on this computer, for tools that download something. See docs/design.md, "Files".

Call target() before asking Buxfer for anything, so that a path that can't be used sends nothing, then save()."""
import os
import re
import sys

from .formatting import Problem, quote

MAX_COPIES = 100


def _refuse(why, path):
    return Problem(f"{why}. Nothing was saved.", [f"Path: {quote(path)}"])


# Cloud drives keep the person's own folders in places that are otherwise hidden
CLOUD_LIBRARY = ("cloudstorage", "mobile documents")  # in ~/Library, on macOS
CLOUD_HIDDEN = (".shortcut-targets-by-id",)  # Google Drive
WINDOWS_RESERVED = re.compile(r"(con|prn|aux|nul|conin\$|conout\$|(com|lpt)[0-9\u00b9\u00b2\u00b3])\s*(\..*)?", re.I)


def _in_library(parts, home):
    """Whether parts lead into a person's Library folder on macOS, other than to a cloud drive."""
    for i, part in enumerate(parts):
        if part == "library" and (parts[:i] == home or parts[max(0, i - 2):i - 1] == ["users"]):
            return not parts[i + 1:] or parts[i + 1] not in CLOUD_LIBRARY
    return False


def why_not(path, system=sys.platform, home=""):
    """Why a path can't be used, or "". It looks at the text alone and never at the disk: on Windows, just looking
    at a network address contacts that computer. home: the person's home folder, for macOS."""
    windows = system == "win32"
    if re.match(r"[\\/]{2}", path):
        return "The path is a network address, and files are only saved on this computer"
    if re.search(r'[\x00-\x1f?*<>|"]' if windows else r"[\x00-\x1f]", path):
        return "The path has a character that isn't allowed"
    if windows and not re.match(r"~|[A-Za-z]:[\\/]", path):
        # Others can reach a network or a device with a single slash, such as \??\UNC\server and \Device\Mup
        return "Give a full path that starts with a drive letter (one that starts with ~ is fine)"

    def split(text):
        parts = [p.lower() for p in re.split(r"[\\/]" if windows else "/", text) if p and p != "."]
        return [p if p == ".." else p.rstrip(" .") for p in parts] if windows else parts  # as Windows reads them
    parts = split(path)
    if any(p.startswith(".") and p != ".." and p not in CLOUD_HIDDEN for p in parts):
        return "The path has a hidden folder or file (a name that starts with a dot)"
    if windows and "appdata" in parts or system == "darwin" and _in_library(parts, split(home)):
        return "The path is in a folder that's hidden and where programs keep their settings"
    if windows and ":" in path[2:]:
        return "The path has a colon after the drive letter"
    if windows and any(WINDOWS_RESERVED.fullmatch(p) for p in parts):
        return "The path has a name that Windows reserves"
    return ""


def _check(path, shown):
    why = why_not(path, home=os.path.expanduser("~"))
    if why:
        raise _refuse(why, shown)


def target(path, default_name, endings):
    """The full path to save to. path is an existing folder, or a file name in one that ends in one of endings;
    empty means the Downloads folder. Links are followed, and where they lead is
    checked too. Raises Problem when it can't be used."""
    shown = path = (path or "").strip() or os.path.join("~", "Downloads")
    _check(path, shown)
    path = os.path.expanduser(path)
    if not os.path.isabs(path):
        raise _refuse("Give a full path (one that starts with ~ is fine)", shown)
    _check(path, shown)
    folder, name = (path, default_name) if os.path.isdir(path) else os.path.split(path)
    folder = os.path.realpath(folder)
    _check(folder, shown)
    if not os.path.isdir(folder) or not name:
        raise _refuse("There is no such folder on the computer running the Buxfer server, and the server doesn't "
                      "make folders", shown)
    if not name.lower().endswith(tuple(endings)):
        raise _refuse(f"There is no such folder, and a file's name must end in {' or '.join(endings)}", shown)
    return os.path.join(folder, name)


def with_ending(path, ending):
    """path with another ending."""
    return os.path.splitext(path)[0] + ending


def save(data, path):
    """Save data at path, which came from target(), and return the path used. Never overwrites: a name that is
    taken, by a link too, gets a number. Only this user can read the file."""
    stem, ending = os.path.splitext(path)
    for n in range(1, MAX_COPIES + 1):
        name = path if n == 1 else f"{stem} ({n}){ending}"
        try:
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        except FileExistsError:
            continue
        except OSError as e:
            raise _refuse(f"The file couldn't be made ({type(e).__name__})", path) from None
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
        except BaseException as e:
            try:
                os.unlink(name)  # ours: O_EXCL made it
            except OSError:
                raise Problem("Saving failed half-way, and the unfinished file couldn't be removed.",
                              [f"Path: {quote(name)}"]) from None
            if isinstance(e, OSError):
                raise _refuse(f"The file couldn't be written ({type(e).__name__})", path) from None
            raise
        return name
    raise _refuse(f"{MAX_COPIES} files with this name are already there", path)
