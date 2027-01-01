"""Run the policy tool against a throwaway Paperless stack."""

import os
import secrets
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.error import HTTPError

import pytest

from stack.api import Api
from stack.compose import ROOT
from stack.conftest import Stack
from tests.test_pre_consume import INKED, make_pdf

SCRIPT = ROOT / "policy" / "paperless_policy.py"
# The permissions that the policy gives `Family`. This list is apart from the one in the tool, so
# a change there fails a test.
PERMISSIONS = sorted(
    [
        "add_correspondent",
        "add_document",
        "add_documenttype",
        "add_note",
        "add_savedview",
        "add_sharelink",
        "add_sharelinkbundle",
        "add_tag",
        "add_uisettings",
        "change_correspondent",
        "change_document",
        "change_documenttype",
        "change_savedview",
        "change_tag",
        "change_uisettings",
        "delete_document",
        "delete_note",
        "delete_savedview",
        "delete_sharelink",
        "delete_sharelinkbundle",
        "view_correspondent",
        "view_customfield",
        "view_document",
        "view_documenttype",
        "view_group",
        "view_note",
        "view_savedview",
        "view_sharelink",
        "view_sharelinkbundle",
        "view_storagepath",
        "view_tag",
        "view_uisettings",
        "view_user",
    ]
)
# The kinds of objects that the policy shares: the name in the API, and the name in the output.
SHARED = (("tags", "tag"), ("correspondents", "correspondent"), ("document_types", "document type"))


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

    def add_object(self, kind: str, **fields: Any) -> tuple[int, str]:
        name = f"shared-{secrets.token_hex(4)}"
        identity = self.api.add_object(kind, name, **fields)
        self.made.append(f"/api/{kind}/{identity}/")
        return identity, name

    def as_member(self, name: str) -> Api:
        return Api(self.url, self.password, name)

    def list_members(
        self, *names: str, superusers: tuple[str, ...] = (), robots: tuple[str, ...] = ()
    ) -> None:
        """Write the local file. The admin of the stack is always an expected superuser."""
        lists = {
            "members": names,
            "superusers": ("admin", *superusers),
            "paperless_gpt_members": robots,
        }
        self.local.write_text("".join(f"{key} = {list(value)!r}\n" for key, value in lists.items()))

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

    def gpt(self) -> int:
        """Return the ID of `paperless-gpt`, which the stack makes once for all tests."""
        return int(next(g["id"] for g in self.api.groups() if g["name"] == "paperless-gpt"))

    def user(self, name: str) -> dict[str, Any]:
        return next(u for u in self.api.users() if u["username"] == name)

    def members(self) -> list[str]:
        group = self.group()
        assert group is not None
        return sorted(u["username"] for u in self.api.users() if group["id"] in u["groups"])

    def delete_documents(self) -> None:
        """Delete each document of a user of this test, before the user.

        A document of a deleted user has no owner, and `check` reports it, also in the trash.
        """
        for path in self.made:
            if path.startswith("/api/users/"):
                for document in self.api.documents_of(int(path.split("/")[-2])):
                    self.api.delete(f"/api/documents/{document}/")
        if trash := self.api.trash():
            self.api.empty_trash(trash)

    def clean_up(self) -> None:
        self.delete_documents()
        group = self.group()
        if group:
            self.api.delete(f"/api/groups/{group['id']}/")
        # A test can make `Family` itself, so its path can be gone.
        gone = f"/api/groups/{group['id']}/" if group else None
        # Newest first: the delete of a parent tag also deletes its child, and objects go
        # before their owners.
        for path in reversed(self.made):
            if path != gone:
                self.api.delete(path)


@pytest.fixture
def family(stack: Stack, tmp_path: Path) -> Iterator[Family]:
    instance = Family(stack, tmp_path)
    yield instance
    instance.clean_up()


def only_extra_groups(output: str) -> bool:
    """Say whether the only differences are the extra groups that a test made."""
    lines = [x for x in output.splitlines() if not x.startswith("done: ")]
    return all(x.startswith("group 'other-") and x.endswith("not in the policy") for x in lines)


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
    name = family.add_user(groups=[other], user_permissions=["delete_tag"])
    family.list_members(name)

    result = family.run("apply")

    assert result.returncode == 1, result.stdout + result.stderr
    assert only_extra_groups(result.stdout)
    group = family.group()
    assert group is not None
    assert sorted(family.user(name)["groups"]) == sorted([other, group["id"]])
    assert family.user(name)["user_permissions"] == ["delete_tag"]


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
    family.add_group("Family", [*PERMISSIONS, "delete_tag"])
    family.list_members(family.add_user())

    result = family.run("apply")

    assert result.returncode == 1, result.stderr
    assert "group Family has the extra permission delete_tag" in result.stdout
    assert "(blocked: the group has an extra permission)" in result.stdout
    group = family.group()
    assert group is not None
    assert "delete_tag" in group["permissions"]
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


def test_a_member_can_give_another_member_access_to_their_own_tag(family: Family) -> None:
    name, other = family.add_user(), family.add_user()
    family.list_members(name, other)
    assert family.run("apply").returncode == 0
    member = family.as_member(name)

    # The web interface lists the users to offer them in the permission fields.
    other_id = next(user["id"] for user in member.users() if user["username"] == other)
    tag = member.add_object("tags", f"mine-{secrets.token_hex(4)}")
    family.made.append(f"/api/tags/{tag}/")
    nobody: dict[str, list[int]] = {"users": [], "groups": []}
    view = {"users": [other_id], "groups": []}
    member.change("tags", tag, set_permissions={"view": view, "change": nobody})

    assert grants(family.api.get_object("tags", tag), "view") == ({other_id}, set())


def grants(found: dict[str, Any], action: str) -> tuple[set[int], set[int]]:
    entry = found["permissions"][action]
    return set(entry["users"]), set(entry["groups"])


def line(label: str, identity: int, name: str) -> str:
    return f"{label} {identity} {name!r}"


def test_apply_shares_each_object_of_a_superuser_with_view_only(family: Family) -> None:
    family.list_members()
    made = [(kind, label, *family.add_object(kind)) for kind, label in SHARED]
    child = family.add_object("tags", parent=made[0][2])
    made.append(("tags", "tag", *child))

    before = family.run("check")
    assert before.returncode == 1, before.stderr
    assert "group Family is missing" in before.stdout
    for _, label, identity, name in made:
        assert f"{line(label, identity, name)} is not shared with Family" in before.stdout
    for kind, _, identity, _ in made:
        assert grants(family.api.get_object(kind, identity), "view") == (set(), set())

    applied = family.run("apply")
    assert applied.returncode == 0, applied.stdout + applied.stderr
    group = family.group()
    assert group is not None
    for kind, _, identity, _ in made:
        found = family.api.get_object(kind, identity)
        assert grants(found, "view") == (set(), {group["id"], family.gpt()})
        assert grants(found, "change") == (set(), set())

    again = family.run("apply")
    assert (again.returncode, again.stdout) == (0, "no differences\n")


def test_apply_does_not_share_what_is_private(family: Family) -> None:
    owner = family.user(family.add_user())["id"]
    family.list_members()
    private = [("tags", *family.add_object("tags", is_inbox_tag=True))]
    ownerless = []
    for kind, label in SHARED:
        member, name = family.add_object(kind)
        family.api.change(kind, member, owner=owner)
        private.append((kind, member, name))
        identity, name = family.add_object(kind)
        family.api.change(kind, identity, owner=None)
        private.append((kind, identity, name))
        ownerless.append(line(label, identity, name))

    result = family.run("apply")

    assert result.returncode == 1, result.stderr
    for kind, identity, name in private:
        assert grants(family.api.get_object(kind, identity), "view") == (set(), set())
        assert f"{name!r} is not shared" not in result.stdout
    for text in ownerless:
        assert f"{text} has no owner" in result.stdout


def test_check_reports_what_family_can_change(family: Family) -> None:
    group = family.add_group("Family", PERMISSIONS)
    family.list_members()
    changeable = []
    for kind, label in SHARED:
        identity, name = family.add_object(kind)
        family.api.change(kind, identity, set_permissions={"change": {"groups": [group]}})
        changeable.append((kind, identity, line(label, identity, name)))
    inbox, inbox_name = family.add_object("tags", is_inbox_tag=True)
    family.api.change("tags", inbox, set_permissions={"change": {"groups": [group]}})
    changeable.append(("tags", inbox, line("tag", inbox, inbox_name)))

    checked = family.run("check")
    result = family.run("apply")

    assert result.returncode == 1, result.stderr
    assert all(f"Family can change {text}" in checked.stdout for _, _, text in changeable)
    for kind, identity, text in changeable:
        assert f"Family can change {text}" in result.stdout
        assert grants(family.api.get_object(kind, identity), "change") == (set(), {group})


def test_apply_keeps_owners_and_grants(family: Family) -> None:
    group = family.add_group("Family", PERMISSIONS)
    other = family.add_group(f"other-{secrets.token_hex(4)}", [])
    reader = family.user(family.add_user())["id"]
    family.list_members()
    made = []
    for kind, _ in SHARED:
        identity, _ = family.add_object(kind)
        family.api.change(
            kind,
            identity,
            set_permissions={
                "view": {"users": [reader], "groups": [other]},
                "change": {"users": [reader], "groups": [other]},
            },
        )
        made.append((kind, identity, family.api.get_object(kind, identity)["owner"]))

    result = family.run("apply")

    assert result.returncode == 1, result.stdout + result.stderr
    assert only_extra_groups(result.stdout)
    for kind, identity, owner in made:
        found = family.api.get_object(kind, identity)
        assert found["owner"] == owner
        assert grants(found, "view") == ({reader}, {other, group, family.gpt()})
        assert grants(found, "change") == ({reader}, {other})


def test_a_member_sees_a_shared_tag_and_cannot_change_it(family: Family) -> None:
    name = family.add_user()
    family.list_members(name)
    tag, tag_name = family.add_object("tags")
    result = family.run("apply")
    assert result.returncode == 0, result.stdout + result.stderr
    member = family.as_member(name)
    own = member.add_object("tags", f"own-{secrets.token_hex(4)}")
    family.made.append(f"/api/tags/{own}/")

    assert member.get_object("tags", tag)["name"] == tag_name
    for change in ({"name": f"renamed-{tag}"}, {"parent": own}):
        with pytest.raises(HTTPError) as error:
            member.change("tags", tag, **change)
        assert error.value.code == 403

    found = family.api.get_object("tags", tag)
    assert (found["name"], found["parent"]) == (tag_name, None)


def test_a_shared_tag_does_not_show_a_private_document(
    family: Family, stack: Stack, tmp_path: Path
) -> None:
    name = family.add_user()
    family.list_members(name)
    tag, _ = family.add_object("tags")
    scan = tmp_path / "private.pdf"
    # A width of its own, so Paperless does not see a duplicate.
    make_pdf([(550, INKED)]).save(scan)
    stack.consume("alice", "policy-private.pdf", scan.read_bytes())
    document = stack.wait_for_document("policy-private")
    family.api.change("documents", document["id"], tags=[tag])

    result = family.run("apply")

    assert result.returncode == 0, result.stdout + result.stderr
    member = family.as_member(name)
    assert member.get_object("tags", tag)["id"] == tag
    assert member.find_document("policy-private") is None
    with pytest.raises(HTTPError) as error:
        member.get_object("documents", document["id"])
    assert error.value.code == 404
    assert family.api.get_object("documents", document["id"])["tags"] == [tag]


def test_an_extra_member_blocks_sharing(family: Family) -> None:
    identity = family.add_group("Family", PERMISSIONS)
    family.add_user(groups=[identity])
    family.list_members()
    tag, name = family.add_object("tags")

    result = family.run("apply")

    assert result.returncode == 1, result.stderr
    text = f"{line('tag', tag, name)} is not shared with Family"
    assert f"{text} (blocked: the group has an extra member)" in result.stdout
    assert grants(family.api.get_object("tags", tag), "view") == (set(), set())


def test_an_extra_permission_does_not_block_sharing(family: Family) -> None:
    identity = family.add_group("Family", [*PERMISSIONS, "delete_tag"])
    family.list_members()
    tag, _ = family.add_object("tags")

    result = family.run("apply")

    assert result.returncode == 1, result.stderr
    assert grants(family.api.get_object("tags", tag), "view") == (set(), {identity, family.gpt()})


@pytest.mark.parametrize("permissions", [[], ["view_user", "view_group", "view_uisettings"]])
def test_a_token_that_is_not_from_a_superuser_is_refused(
    family: Family, permissions: list[str]
) -> None:
    name = family.add_user(user_permissions=permissions)
    family.list_members()
    family.token = family.as_member(name).new_token()

    result = family.run("check")

    assert result.returncode == 2, result.stderr
    assert "the token must be from a superuser" in result.stderr


def test_a_listed_superuser_blocks_sharing(family: Family) -> None:
    name = family.add_user(is_superuser=True)
    family.list_members(name)
    tag, tag_name = family.add_object("tags")

    result = family.run("apply")

    assert result.returncode == 1, result.stderr
    text = f"{line('tag', tag, tag_name)} is not shared with Family"
    assert f"{text} (blocked: a listed member is a superuser)" in result.stdout
    assert grants(family.api.get_object("tags", tag), "view") == (set(), set())
    # The rest of the policy still applies.
    assert family.members() == [name]


def test_a_listed_member_who_does_not_exist_blocks_sharing(family: Family) -> None:
    # A wrong spelling of a superuser would else turn off the block for superusers.
    family.list_members("nobody-by-this-name")
    tag, tag_name = family.add_object("tags")

    result = family.run("apply")

    assert result.returncode == 1, result.stderr
    text = f"{line('tag', tag, tag_name)} is not shared with Family"
    assert f"{text} (blocked: a listed member is not in Paperless)" in result.stdout
    assert grants(family.api.get_object("tags", tag), "view") == (set(), set())


def test_check_reports_an_inbox_tag_that_family_can_view(family: Family) -> None:
    group = family.add_group("Family", PERMISSIONS)
    family.list_members()
    tag, name = family.add_object("tags", is_inbox_tag=True)
    family.api.change("tags", tag, set_permissions={"view": {"groups": [group]}})

    checked = family.run("check")
    applied = family.run("apply")

    for result in (checked, applied):
        assert result.returncode == 1, result.stderr
        assert f"Family can view the inbox {line('tag', tag, name)}" in result.stdout
    assert grants(family.api.get_object("tags", tag), "view") == (set(), {group})


def test_check_reports_a_shared_tag_below_a_private_tag(family: Family) -> None:
    owner = family.user(family.add_user())["id"]
    family.list_members()
    of_member, member_name = family.add_object("tags")
    between, between_name = family.add_object("tags", parent=of_member)
    child, child_name = family.add_object("tags", parent=between)
    family.api.change("tags", of_member, owner=owner)
    inbox, inbox_name = family.add_object("tags", is_inbox_tag=True)
    below_inbox, below_inbox_name = family.add_object("tags", parent=inbox)
    ownerless, ownerless_name = family.add_object("tags")
    below_ownerless, below_ownerless_name = family.add_object("tags", parent=ownerless)
    family.api.change("tags", ownerless, owner=None)

    result = family.run("apply")

    assert result.returncode == 1, result.stderr
    ancestor = line("tag", of_member, member_name)
    for text in (
        f"{line('tag', between, between_name)} is below {ancestor}",
        f"{line('tag', child, child_name)} is below {ancestor}",
        f"{line('tag', below_inbox, below_inbox_name)} is below {line('tag', inbox, inbox_name)}",
        f"{line('tag', below_ownerless, below_ownerless_name)} is below "
        f"{line('tag', ownerless, ownerless_name)}",
    ):
        assert f"{text}, which the policy does not share" in result.stdout
    assert f"{child_name!r} is below {line('tag', between, between_name)}" not in result.stdout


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


def test_apply_shares_each_object_of_a_superuser_with_paperless_gpt(family: Family) -> None:
    group = family.gpt()
    # A grant works only when the account also has the permission to view the kind.
    views = ["view_tag", "view_correspondent", "view_documenttype"]
    robot = family.add_user(groups=[group], user_permissions=views)
    name = family.add_user()
    family.list_members(name, robots=(robot,))
    made = [(kind, label, *family.add_object(kind)) for kind, label in SHARED]
    inbox, inbox_name = family.add_object("tags", is_inbox_tag=True)

    before = family.run("check")
    for _, label, identity, item in made:
        assert f"{line(label, identity, item)} is not shared with paperless-gpt" in before.stdout
    applied = family.run("apply")

    assert f"{inbox_name!r} is not shared" not in before.stdout
    assert "with paperless-gpt" in applied.stdout, applied.stdout + applied.stderr
    assert "is not shared with" not in family.run("check").stdout
    for kind, _, identity, _ in made:
        found = family.api.get_object(kind, identity)
        assert group in grants(found, "view")[1]
        assert group not in grants(found, "change")[1]
        assert family.as_member(robot).get_object(kind, identity)["id"] == identity
    assert group not in family.api.get_object("tags", inbox)["permissions"]["view"]["groups"]
