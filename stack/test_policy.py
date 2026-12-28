"""Run the policy tool against a throwaway Paperless stack."""

import os
import secrets
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from stack.api import Api
from stack.compose import ROOT
from stack.conftest import Stack

SCRIPT = ROOT / "policy" / "paperless_policy.py"
# The permissions that the policy gives `Family`. This list is apart from the one in the tool, so
# a change there fails a test.
PERMISSIONS = sorted(
    [
        "add_correspondent",
        "add_documenttype",
        "add_tag",
        "add_uisettings",
        "change_correspondent",
        "change_documenttype",
        "change_tag",
        "change_uisettings",
        "view_correspondent",
        "view_customfield",
        "view_document",
        "view_documenttype",
        "view_group",
        "view_note",
        "view_savedview",
        "view_storagepath",
        "view_tag",
        "view_uisettings",
    ]
)


class Family:
    """Make the users and groups of one test, and run the tool as a user runs it."""

    def __init__(self, stack: Stack, folder: Path) -> None:
        self.api = stack.api
        self.url = stack.project.url
        self.token = self.api.new_token()
        self.local = folder / "local.toml"
        self.password = secrets.token_hex(16)
        self.made: list[str] = []

    def add_user(self, **fields: Any) -> str:
        name = f"member-{secrets.token_hex(4)}"
        identity = self.api.add_user(name, self.password, **fields)
        self.made.append(f"/api/users/{identity}/")
        return name

    def add_group(self, name: str, permissions: list[str]) -> int:
        identity = self.api.add_group(name, permissions)
        self.made.append(f"/api/groups/{identity}/")
        return identity

    def list_members(self, *names: str) -> None:
        self.local.write_text(f"members = [{', '.join(repr(name) for name in names)}]\n")

    def run(self, command: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), command, "--local", str(self.local)],
            env={"PAPERLESS_URL": self.url, "PAPERLESS_TOKEN": self.token},
            capture_output=True,
            text=True,
            timeout=120,
        )

    def group(self) -> dict[str, Any] | None:
        return next((g for g in self.api.groups() if g["name"] == "Family"), None)

    def user(self, name: str) -> dict[str, Any]:
        return next(u for u in self.api.users() if u["username"] == name)

    def members(self) -> list[str]:
        group = self.group()
        assert group is not None
        return sorted(u["username"] for u in self.api.users() if group["id"] in u["groups"])

    def clean_up(self) -> None:
        group = self.group()
        if group:
            self.api.delete(f"/api/groups/{group['id']}/")
        # A test can make `Family` itself, so its path can be gone.
        gone = f"/api/groups/{group['id']}/" if group else None
        for path in self.made:
            if path != gone:
                self.api.delete(path)


@pytest.fixture
def family(stack: Stack, tmp_path: Path) -> Iterator[Family]:
    instance = Family(stack, tmp_path)
    yield instance
    instance.clean_up()


def test_apply_creates_the_group_and_check_is_then_clean(family: Family) -> None:
    first, second = family.add_user(), family.add_user()
    family.list_members(first, second)

    before = family.run("check")
    assert before.returncode == 1, before.stderr
    assert "group Family is missing" in before.stdout
    assert family.group() is None

    applied = family.run("apply")
    assert applied.returncode == 0, applied.stdout + applied.stderr
    group = family.group()
    assert group is not None
    assert sorted(group["permissions"]) == PERMISSIONS
    assert family.members() == sorted([first, second])

    after = family.run("check")
    assert (after.returncode, after.stdout) == (0, "no differences\n")

    groups, users = family.api.groups(), family.api.users()
    again = family.run("apply")
    assert (again.returncode, again.stdout) == (0, "no differences\n")
    assert (family.api.groups(), family.api.users()) == (groups, users)


def test_a_member_keeps_other_groups_and_permissions(family: Family) -> None:
    other = family.add_group(f"other-{secrets.token_hex(4)}", ["view_tag"])
    name = family.add_user(groups=[other], user_permissions=["add_note"])
    family.list_members(name)

    result = family.run("apply")

    assert result.returncode == 0, result.stdout + result.stderr
    group = family.group()
    assert group is not None
    assert sorted(family.user(name)["groups"]) == sorted([other, group["id"]])
    assert family.user(name)["user_permissions"] == ["add_note"]


def test_apply_adds_the_missing_permissions(family: Family) -> None:
    family.add_group("Family", ["view_tag"])
    family.list_members()

    result = family.run("apply")

    assert result.returncode == 0, result.stdout + result.stderr
    group = family.group()
    assert group is not None
    assert sorted(group["permissions"]) == PERMISSIONS


def test_a_listed_member_who_does_not_exist_is_reported(family: Family) -> None:
    name = family.add_user()
    family.list_members("nobody-by-this-name", name)

    result = family.run("apply")

    assert result.returncode == 1, result.stderr
    assert "user nobody-by-this-name is listed but not in Paperless" in result.stdout
    assert family.members() == [name]


def test_an_extra_permission_stays_and_no_member_is_added(family: Family) -> None:
    family.add_group("Family", [*PERMISSIONS, "delete_document"])
    family.list_members(family.add_user())

    result = family.run("apply")

    assert result.returncode == 1, result.stderr
    assert "group Family has the extra permission delete_document" in result.stdout
    assert "(blocked: the group has an extra permission)" in result.stdout
    group = family.group()
    assert group is not None
    assert "delete_document" in group["permissions"]
    assert family.members() == []


def test_an_extra_member_stays_and_no_permission_is_added(family: Family) -> None:
    identity = family.add_group("Family", ["view_tag"])
    stranger = family.add_user(groups=[identity])
    family.list_members()

    result = family.run("apply")

    assert result.returncode == 1, result.stderr
    assert f"group Family has the extra member {stranger}" in result.stdout
    assert "(blocked: the group has an extra member)" in result.stdout
    group = family.group()
    assert group is not None
    assert group["permissions"] == ["view_tag"]
    assert family.members() == [stranger]


def test_a_member_can_save_their_settings_and_list_the_groups(family: Family) -> None:
    name = family.add_user()
    family.list_members(name)
    assert family.run("apply").returncode == 0

    member = Api(family.url, family.password, name)
    member.save_ui_settings({"permissions": {"default_view_groups": []}})

    assert "Family" in [group["name"] for group in member.groups()]


def test_the_script_runs_by_its_path(family: Family) -> None:
    family.list_members()

    result = subprocess.run(
        [str(SCRIPT), "check", "--local", str(family.local)],
        env={
            "PATH": os.environ["PATH"],
            "HOME": os.environ["HOME"],
            "PAPERLESS_URL": family.url,
            "PAPERLESS_TOKEN": family.token,
        },
        capture_output=True,
        text=True,
        timeout=300,
    )

    assert result.returncode == 1, result.stderr
    assert "group Family is missing" in result.stdout
