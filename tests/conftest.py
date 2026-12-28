"""Run the pre-consume scripts as Paperless runs them, inside the image of Dockerfile.test."""

import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

SCRIPTS = Path("/usr/src/paperless/scripts")
CONSUME = Path("/usr/src/paperless/consume")
PASSWORDS = SCRIPTS / "passwords.txt"
IMAGE_PYTHON = "/usr/local/bin/python3"


def script_path() -> str:
    """Return PATH without the test venv, so the scripts use the pikepdf of the image."""
    entries = os.environ["PATH"].split(os.pathsep)
    path = os.pathsep.join(e for e in entries if not Path(e).is_relative_to(sys.prefix))
    found = shutil.which("python3", path=path)
    if found != IMAGE_PYTHON:
        pytest.fail(f"the scripts would run {found}, not {IMAGE_PYTHON}")
    return path


class Paperless:
    """The fixed paths that the scripts use. It removes only the files that a test made."""

    def __init__(self) -> None:
        self._made: list[Path] = []
        self._folders: list[Path] = []

    def set_passwords(self, *passwords: str) -> None:
        self._made.append(PASSWORDS)
        PASSWORDS.write_text("".join(f"{p}\n" for p in passwords))

    def consumed(self, name: str) -> Path:
        """Return the path in the consume folder that the test expects a script to write."""
        path = CONSUME / name
        self._made.append(path)
        return path

    def folder(self, path: Path) -> Path:
        """Make a folder that the clean-up removes with all its files."""
        path.mkdir()
        self._folders.append(path)
        return path

    def user_folder(self, name: str = "alice") -> Path:
        """Make the consume folder of a user."""
        return self.folder(CONSUME / name)

    def pre_consume(
        self,
        document: Path,
        tools: Path | None = None,
        remove: str | None = "true",
        source: Path | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        """Run the wrapper. A program in `tools` replaces the one of the image.

        `remove` is the value of REMOVE_BLANK_PAGES. None leaves the variable unset. The script
        itself removes nothing without it, but most tests check what a removal does.
        `source` is the file that Paperless consumes. The working copy is `document`.
        """
        path = script_path()
        if tools:
            path = f"{tools}{os.pathsep}{path}"
        env = {
            "PATH": path,
            "LANG": "C.UTF-8",
            "DOCUMENT_WORKING_PATH": str(document),
        }
        if remove is not None:
            env["REMOVE_BLANK_PAGES"] = remove
        if source is not None:
            env["DOCUMENT_SOURCE_PATH"] = str(source)
        return subprocess.run(
            [str(SCRIPTS / "pre-consume.sh")],
            env=env,
            cwd=document.parent,
            capture_output=True,
            timeout=120,
        )

    def clean_up(self) -> None:
        for path in self._made:
            path.unlink(missing_ok=True)
        for folder in self._folders:
            shutil.rmtree(folder)


@pytest.fixture
def paperless() -> Iterator[Paperless]:
    if os.environ.get("PRE_CONSUME_TEST_IMAGE") != "1":
        pytest.fail("these tests write to real Paperless paths: run them with `make python-test`")
    if PASSWORDS.exists() or any(CONSUME.iterdir()):
        pytest.fail(f"{PASSWORDS} exists or {CONSUME} is not empty: this is not a test container")
    instance = Paperless()
    yield instance
    instance.clean_up()
