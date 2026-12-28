"""Start and remove one throwaway Compose project that runs Paperless."""

import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import TracebackType
from typing import Self

from stack.api import basic_auth

ROOT = Path(__file__).resolve().parent.parent
COMPOSE_FILE = ROOT / "stack" / "compose.yml"
# The parent of each stack folder. It is in the clone, because Docker in a VM can share the home
# folder but not the temporary folder of the system.
STACKS = ROOT / ".stack"
SCRIPT_NAMES = ("pre-consume.sh", "remove-blank-pages.sh", "removepassword.py")
PREFIX = "paperless-test-"
NAME = re.compile(PREFIX + "[0-9a-f]+")
# The variables that stack/compose.yml needs. `down` needs them set, with any value.
VARIABLES = (
    "PAPERLESS_IMAGE",
    "SCRIPTS_DIR",
    "DB_PASSWORD",
    "DB_ROOT_PASSWORD",
    "SECRET_KEY",
    "ADMIN_PASSWORD",
)
STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


def paperless_image() -> str:
    """Return the Paperless image of Dockerfile.test, so there is one pin."""
    for line in (ROOT / "Dockerfile.test").read_text().splitlines():
        if line.startswith("FROM "):
            return line.split()[1]
    raise ValueError("Dockerfile.test has no FROM line")


def run_compose(
    name: str, variables: dict[str, str], args: tuple[str, ...], data: bytes | None = None
) -> bytes:
    """Run `docker compose` on one project and return its standard output."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("COMPOSE_")} | variables
    command = ["docker", "compose", "-p", name, "-f", str(COMPOSE_FILE), "--env-file", os.devnull]
    # A session of its own keeps the signals of the terminal away, so they cannot stop a `down`.
    process = subprocess.Popen(
        [*command, *args],
        env=env,
        stdin=subprocess.DEVNULL if data is None else subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    try:
        out, err = process.communicate(data, timeout=1800)
    except BaseException:
        # An `up` that still runs could make a container after the `down`.
        with signals_ignored():
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=60)
        raise
    if process.returncode:
        sys.stderr.write(err.decode(errors="replace"))
        raise subprocess.CalledProcessError(process.returncode, process.args, out, err)
    return out


@contextmanager
def signals_ignored() -> Iterator[None]:
    """Ignore further stop signals, so a second one does not cut a cleanup short."""
    before = {number: signal.signal(number, signal.SIG_IGN) for number in STOP_SIGNALS}
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


def remove(name: str, variables: dict[str, str], folder: Path) -> None:
    """Remove the containers, volumes, network and folder of a stack, also if `down` fails."""
    with signals_ignored():
        try:
            run_compose(name, variables, ("down", "--volumes", "--remove-orphans"))
        finally:
            if folder.exists():
                shutil.rmtree(folder)


class Project:
    """One stack with generated credentials. Use it in a `with` block, which always removes it."""

    def __init__(self, api_deadline: float = 600) -> None:
        self.name = PREFIX + secrets.token_hex(6)
        self.folder = STACKS / self.name
        self.admin_password = secrets.token_hex(16)
        self.pdf_password = secrets.token_hex(16)
        self.url = ""
        self._api_deadline = api_deadline
        self._variables = {
            "PAPERLESS_IMAGE": paperless_image(),
            "SCRIPTS_DIR": str(self.folder / "scripts"),
            "DB_PASSWORD": secrets.token_hex(16),
            "DB_ROOT_PASSWORD": secrets.token_hex(16),
            "SECRET_KEY": secrets.token_hex(32),
            "ADMIN_PASSWORD": self.admin_password,
        }
        STACKS.mkdir(exist_ok=True)
        self.folder.mkdir(mode=0o700)
        try:
            self._copy_scripts()
        except BaseException:
            shutil.rmtree(self.folder)
            raise

    def _copy_scripts(self) -> None:
        """Copy the scripts of the working tree. The container reads them as another user."""
        scripts = self.folder / "scripts"
        scripts.mkdir()
        scripts.chmod(0o755)
        for name in SCRIPT_NAMES:
            shutil.copyfile(ROOT / "pre-consume" / name, scripts / name)
            (scripts / name).chmod(0o755)
        passwords = scripts / "passwords.txt"
        passwords.write_text(f"{secrets.token_hex(16)}\n{self.pdf_password}\n")
        passwords.chmod(0o644)

    def compose(self, *args: str, data: bytes | None = None) -> bytes:
        return run_compose(self.name, self._variables, args, data)

    def start(self) -> None:
        self.compose("up", "--detach")
        address = self.compose("port", "webserver", "8000").decode().strip()
        self.url = f"http://{address}"
        self._wait_for_api()

    def _wait_for_api(self) -> None:
        # The health check of the image can give up during the first migrations, so poll here.
        request = urllib.request.Request(
            f"{self.url}/api/", headers={"Authorization": basic_auth(self.admin_password)}
        )
        deadline = time.monotonic() + self._api_deadline
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(request, timeout=10):
                    return
            except OSError:
                time.sleep(2)
        raise TimeoutError(f"no API at {self.url} after {self._api_deadline} seconds")

    def print_logs(self) -> None:
        """Print the logs for a failure report. It never hides the failure that led here."""
        try:
            logs = self.compose("logs", "--no-color", "--tail", "200")
            sys.stderr.write(logs.decode(errors="replace"))
        except (OSError, subprocess.SubprocessError) as error:
            sys.stderr.write(f"no logs: {error}\n")

    def stop(self) -> None:
        remove(self.name, self._variables, self.folder)

    def __enter__(self) -> Self:
        try:
            self.start()
        except BaseException:
            # A second Ctrl-C while the logs print must not skip the cleanup.
            try:
                self.print_logs()
            finally:
                self.stop()
            raise
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.stop()


def clean(name: str) -> None:
    """Remove a stack that a killed run left behind. It refuses every other project."""
    if not NAME.fullmatch(name):
        raise ValueError(f"{name!r} is not a test stack: give a {PREFIX}<hex> name")
    folder = STACKS / name
    # Compose reads a value that is not a path as the name of a volume, and then rejects the file.
    variables = dict.fromkeys(VARIABLES, "unused") | {"SCRIPTS_DIR": str(folder / "scripts")}
    remove(name, variables, folder)


if __name__ == "__main__":
    try:
        clean(sys.argv[1])
    except ValueError as error:
        sys.exit(str(error))
