"""files.py: where a download may be saved, and that it never replaces anything."""
import os
import stat
from unittest.mock import patch

import pytest

from buxfer_mcp import files
from buxfer_mcp.formatting import Problem

PDF = (".pdf",)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    (tmp_path / "Downloads").mkdir()
    return tmp_path


def test_downloads_is_the_default(home):
    assert files.target("", "a.pdf", PDF) == os.path.realpath(home / "Downloads" / "a.pdf")


def test_a_folder_takes_our_name_and_a_path_keeps_its_own(home):
    folder = os.path.realpath(home / "Downloads")
    assert files.target("~/Downloads", "a.pdf", PDF) == os.path.join(folder, "a.pdf")
    assert files.target(f"{folder}/Mine.PDF", "a.pdf", PDF) == os.path.join(folder, "Mine.PDF")


@pytest.mark.parametrize("path", [
    "Downloads", "./a.pdf", "~/Missing", "~/Missing/", "~/Missing/a.pdf", "~/Downloads/a.sh", "~/Downloads/a",
    "~/.config", "~/.config/a.pdf", "~/Downloads/.a.pdf", "~/link", "~/link/a.pdf", "\\\\server\\share\\a.pdf",
    "//server/share/a.pdf", "~/Downloads/a\n.pdf", "a\0.pdf"])
def test_refused_paths(home, path):
    (home / ".config").mkdir()
    (home / "link").symlink_to(home / ".config")
    with pytest.raises(Problem) as e:
        files.target(path, "a.pdf", PDF)
    assert "Nothing was saved" in str(e.value) and "Path: " in e.value.rows[0]


@pytest.mark.parametrize("path", ["\\\\server\\share\\a.pdf", "//server/share", "\\\\?\\UNC\\server\\share\\a.pdf", "\\/server/share"])
def test_a_network_address_is_refused_without_looking_at_it(path):
    with patch.object(files.os.path, "isdir") as isdir, patch.object(files.os.path, "realpath") as realpath, \
         patch.object(files.os, "stat") as stat_, patch.object(files.os, "lstat") as lstat, pytest.raises(Problem, match="network address"):
        files.target(path, "a.pdf", PDF)
    isdir.assert_not_called()
    realpath.assert_not_called()
    stat_.assert_not_called()
    lstat.assert_not_called()


MAC, WIN = {"system": "darwin", "home": "/Users/sam"}, {"system": "win32"}


@pytest.mark.parametrize("path, rules, ok", [
    ("/Users/sam/Library/a.pdf", MAC, False), ("/Users/sam/library", MAC, False),
    ("/System/Volumes/Data/Users/sam/Library/x", MAC, False),
    ("/Users/sam/Library/CloudStorage/Drive/a.pdf", MAC, True),
    ("/Users/sam/Library/Mobile Documents/x/a.pdf", MAC, True),
    ("/Users/sam/Documents/Library/a.pdf", MAC, True), ("/Volumes/G/.shortcut-targets-by-id/1/a.pdf", MAC, True),
    ("/Users/sam/Library/CloudStorage/.x/a.pdf", MAC, False), ("/Users/sam/a:b.pdf", MAC, True),
    ("C:\\Users\\sam\\AppData\\Local\\a.pdf", WIN, False), ("C:/Users/sam/appdata./a.pdf", WIN, False),
    ("C:\\a\\notes.txt:x.pdf", WIN, False), ("C:\\a\\NUL.pdf", WIN, False), ("C:\\a\\com1 .pdf", WIN, False),
    ("\\??\\UNC\\server\\share\\x.pdf", WIN, False),
    ("/??/UNC/server/share/x.pdf", WIN, False), ("\\Device\\Mup\\server\\x.pdf", WIN, False), ("\\a\\x.pdf", WIN, False),
    ("C:x.pdf", WIN, False), ("C:\\a\\?\\x.pdf", WIN, False), ("~\\Documents\\x.pdf", WIN, True),
    ("C:\\a\\.b\\x.pdf", WIN, False), ("C:\\a\\Null.pdf", WIN, True), ("C:\\a\\b (2).pdf", WIN, True)])
def test_rules_of_each_system(path, rules, ok):
    assert (files.why_not(path, **rules) == "") is ok


def test_a_taken_name_gets_a_number(tmp_path):
    path = str(tmp_path / "a.pdf")
    assert [os.path.basename(files.save(d, path)) for d in (b"1", b"2", b"3")] == ["a.pdf", "a (2).pdf", "a (3).pdf"]
    assert (tmp_path / "a.pdf").read_bytes() == b"1" and (tmp_path / "a (3).pdf").read_bytes() == b"3"


def test_a_dangling_link_is_not_written_through(tmp_path):
    (tmp_path / "a.pdf").symlink_to(tmp_path / "elsewhere")
    assert files.save(b"x", str(tmp_path / "a.pdf")).endswith("a (2).pdf")
    assert not (tmp_path / "elsewhere").exists()


def test_it_stops_at_a_hundred_copies(tmp_path):
    path = str(tmp_path / "a.pdf")
    for _ in range(100):
        files.save(b"x", path)
    with pytest.raises(Problem, match="100 files"):
        files.save(b"x", path)


@pytest.mark.skipif(os.name == "nt", reason="Windows uses the folder's permissions")
def test_only_this_user_can_read_it(tmp_path):
    assert stat.S_IMODE(os.stat(files.save(b"x", str(tmp_path / "a.pdf"))).st_mode) == 0o600


def test_a_full_disk_leaves_only_what_was_there(tmp_path):
    (tmp_path / "a.pdf").write_bytes(b"old")
    real = os.fdopen

    def full(fd, mode):
        f = real(fd, mode, buffering=0)

        class Full:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                f.close()

            def write(self, data):
                f.write(data[:1])
                raise OSError(28, "No space left")
        return Full()
    with patch.object(files.os, "fdopen", full), pytest.raises(Problem, match="couldn't be written"):
        files.save(b"new", str(tmp_path / "a.pdf"))
    assert [p.name for p in tmp_path.iterdir()] == ["a.pdf"] and (tmp_path / "a.pdf").read_bytes() == b"old"


def test_an_unwritable_folder_is_our_own_error(tmp_path):
    with patch.object(files.os, "open", side_effect=PermissionError), pytest.raises(Problem, match="PermissionError"):
        files.save(b"x", str(tmp_path / "a.pdf"))
