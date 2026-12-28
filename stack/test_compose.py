"""The throwaway stack removes what it makes, and touches nothing else.

Its folder is in the clone, so Docker can mount it.

This suite can run beside a real deployment. So a test never names a real project where a bug in
the code under test could act on it.
"""

import json
import subprocess
from pathlib import Path

import pytest

from stack.compose import Project, clean

# A Docker address with nothing behind it.
NO_DOCKER = "unix:///nonexistent/docker.sock"


def resources(name: str) -> list[str]:
    """Return each container, volume and network whose name holds the project name."""
    commands = (
        ["docker", "ps", "--all", "--format", "{{.Names}}"],
        ["docker", "volume", "ls", "--format", "{{.Name}}"],
        ["docker", "network", "ls", "--format", "{{.Name}}"],
    )
    listed = [subprocess.run(c, check=True, capture_output=True, text=True) for c in commands]
    return [line for result in listed for line in result.stdout.splitlines() if name in line]


def test_the_stack_folder_is_in_the_clone() -> None:
    clone = Path(__file__).resolve().parent.parent
    project = Project()

    try:
        assert project.folder.parent == clone / ".stack"
    finally:
        project.stop()


def test_the_container_sees_the_scripts() -> None:
    project = Project()
    scripts = "/usr/src/paperless/scripts"
    args = ("run", "--rm", "-T", "--no-deps", "--entrypoint", "ls", "webserver", scripts)

    try:
        listed = project.compose(*args).decode().split()
    finally:
        project.stop()

    assert sorted(listed) == [
        "passwords.txt",
        "pre-consume.sh",
        "remove-blank-pages.sh",
        "removepassword.py",
    ]


def test_a_failed_start_leaves_nothing_behind() -> None:
    project = Project(api_deadline=0)

    with pytest.raises(TimeoutError), project:
        pass

    assert resources(project.name) == []
    assert not project.folder.exists()


def test_a_failed_down_is_reported_and_removes_the_folder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = Project()
    monkeypatch.setenv("DOCKER_HOST", NO_DOCKER)

    with pytest.raises(subprocess.CalledProcessError):
        project.stop()

    assert not project.folder.exists()


def test_inherited_compose_variables_have_no_effect(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "decoy-project")
    monkeypatch.setenv("COMPOSE_FILE", "/nonexistent/docker-compose.yml")
    project = Project()

    try:
        config = json.loads(project.compose("config", "--format", "json"))
    finally:
        project.stop()

    assert config["name"] == project.name
    assert sorted(config["services"]) == ["broker", "db", "webserver"]


def test_clean_removes_a_test_stack() -> None:
    project = Project()

    clean(project.name)

    assert resources(project.name) == []
    assert not project.folder.exists()


@pytest.mark.parametrize(
    "name",
    ["paperless", "paperless-test-", "paperless-test-x", "paperless-test-0a paperless", ""],
)
def test_clean_refuses_any_other_project(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    # If `clean` fails to refuse, it must not reach a Docker daemon.
    monkeypatch.setenv("DOCKER_HOST", NO_DOCKER)

    with pytest.raises(ValueError, match="not a test stack"):
        clean(name)
