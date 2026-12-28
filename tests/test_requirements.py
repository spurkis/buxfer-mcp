"""requirements*.txt, which people install from, must match the .in files they're made from. See "Dependencies" in
docs/design.md for how to make them again."""
import re
from pathlib import Path

import pytest
from packaging.requirements import Requirement

ROOT = Path(__file__).parent.parent


def locked(name):
    """{(package, version): its hashes} in a .txt file."""
    entries = re.split(r"\n(?=[^\s#])", "\n" + (ROOT / f"{name}.txt").read_text())[1:]
    return {re.match(r"([\w.-]+)==([^\s;]+)", e).groups(): re.findall(r"--hash=sha256:[0-9a-f]{64}\b", e) for e in entries}


def asked(name):
    return [line for line in (ROOT / f"{name}.in").read_text().splitlines() if line and line[0] not in "#-"]


@pytest.mark.parametrize("name", ["requirements", "requirements-dev", "requirements-docs"])
def test_every_package_is_locked_with_hashes(name):
    packages = locked(name)
    assert packages and all(packages.values())
    for line in asked(name):
        wanted = Requirement(line)
        assert [v for p, v in packages if p == wanted.name and v in wanted.specifier], f"{line} isn't in {name}.txt"


def test_both_files_can_be_installed_together():
    versions = dict(locked("requirements").keys())
    assert all(versions.get(package, version) == version for package, version in locked("requirements-dev"))


def test_the_command_line_extra_of_the_sdk_stays_out():
    assert not {"typer", "rich", "python-dotenv"} & {package for package, _ in locked("requirements")}
