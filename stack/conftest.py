"""One throwaway Paperless stack for the session, set up like the real deployment."""

import signal
import time
from collections.abc import Iterator
from types import FrameType
from typing import Any

import pytest

from stack.api import CONSUME, Api, hand_made_workflows
from stack.compose import Project

DEFAULT_OWNER = "default-owner"
USERS = ("alice", "bob")
# The consumer can miss a new file until its rescan, which runs every 300 seconds.
IMPORT_DEADLINE = 360


def interrupt(signum: int, frame: FrameType | None) -> None:
    # pytest records a SystemExit as one failed test and goes on. It stops on KeyboardInterrupt.
    raise KeyboardInterrupt


class Stack:
    """A running Paperless where each user has a consume folder and an owner workflow."""

    def __init__(self, project: Project) -> None:
        self.project = project
        self.api = Api(project.url, project.admin_password)
        self.users: dict[str, int] = {}

    def set_up(self) -> None:
        default = self.api.add_user(DEFAULT_OWNER)
        self.api.add_owner_workflow("default", f"{CONSUME}/*", default, 0)
        for order, name in enumerate(USERS, start=10):
            self.users[name] = self.api.add_user(name)
            self.api.add_owner_workflow(name, f"{CONSUME}/{name}/*", self.users[name], order)
            self._as_paperless("mkdir", "-p", f"{CONSUME}/{name}")
        self.add_hand_made()

    def add_hand_made(self) -> None:
        """Make what the deployment has from the web interface, where it is missing."""
        group = next((g["id"] for g in self.api.groups() if g["name"] == "paperless-gpt"), None)
        group = group or self.api.add_group("paperless-gpt", [])
        tags = self.api.objects("tags")
        tag = next((t["id"] for t in tags if t["name"] == "Retitle"), None)
        tag = tag or self.api.add_object("tags", "Retitle")
        have = {workflow["name"] for workflow in self.api.workflows()}
        for workflow in hand_made_workflows(group, tag):
            if workflow["name"] not in have:
                self.api.add_workflow(workflow)

    def _as_paperless(self, *command: str, data: bytes | None = None) -> None:
        self.project.compose("exec", "-T", "--user", "paperless", "webserver", *command, data=data)

    def consume(self, user: str, filename: str, content: bytes) -> None:
        """Put a file in the consume folder of a user, as a scanner does."""
        # Paperless ignores a `._` name, so it cannot pick up a half-written file.
        partial = f"{CONSUME}/{user}/._{filename}"
        script = 'cat > "$1" && mv "$1" "$2"'
        target = f"{CONSUME}/{user}/{filename}"
        self._as_paperless("sh", "-c", script, "sh", partial, target, data=content)

    def wait_for_document(self, title: str) -> dict[str, Any]:
        deadline = time.monotonic() + IMPORT_DEADLINE
        while time.monotonic() < deadline:
            document = self.api.find_document(title)
            if document:
                return document
            failed = self.api.failed_imports()
            if failed:
                pytest.fail(f"the import failed: {failed}")
            time.sleep(2)
        pytest.fail(f"no document {title!r} after {IMPORT_DEADLINE} seconds")


@pytest.fixture(scope="session", autouse=True)
def stop_on_signal() -> Iterator[None]:
    """Make SIGTERM and a closed terminal (SIGHUP) run the cleanup, as Ctrl-C does."""
    before = {n: signal.signal(n, interrupt) for n in (signal.SIGTERM, signal.SIGHUP)}
    yield
    for number, handler in before.items():
        signal.signal(number, handler)


@pytest.fixture(scope="session")
def stack(request: pytest.FixtureRequest) -> Iterator[Stack]:
    failed_before = request.session.testsfailed
    with Project() as project:
        try:
            instance = Stack(project)
            instance.set_up()
            yield instance
        except BaseException:
            project.print_logs()
            raise
        else:
            if request.session.testsfailed > failed_before:
                project.print_logs()
