"""Check and apply the two hand-made workflows, and report risky access."""

import itertools
import secrets
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from stack.api import hand_made_workflows
from stack.conftest import Stack
from stack.test_policy import Family
from tests.test_pre_consume import INKED, make_pdf

GPT = "Allow paperless-gpt"
TITLE = "Set Document Title on Update"
# Paperless refuses a duplicate, so each PDF gets a width that no other stack test uses.
WIDTHS = itertools.count(1000, 10)


@pytest.fixture
def family(stack: Stack, tmp_path: Path) -> Iterator[Family]:
    """Run a test, and put the group, the tag and both workflows back after it."""
    instance = Family(stack, tmp_path)
    instance.list_members()
    assert instance.run("apply").returncode == 0
    try:
        yield instance
    finally:
        instance.clean_up()
        for workflow in stack.api.workflows():
            if workflow["name"].casefold() in (GPT.casefold(), TITLE.casefold()):
                stack.api.delete(f"/api/workflows/{workflow['id']}/")
        stack.add_hand_made()


def named(stack: Stack, name: str) -> dict[str, Any]:
    return next(w for w in stack.api.workflows() if w["name"] == name)


def with_sorted_filter_tags(workflows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return workflows to compare, with the tags of each filter in the order of their IDs.

    Paperless orders tags by name only, so two tags with one name can come in either order.
    """
    return [
        workflow
        | {
            "triggers": [
                trigger | {"filter_has_tags": sorted(trigger["filter_has_tags"])}
                for trigger in workflow["triggers"]
            ]
        }
        for workflow in workflows
    ]


def owner_workflows(stack: Stack) -> list[dict[str, Any]]:
    return [w for w in stack.api.workflows() if w["name"].startswith("Consume owner: ")]


def group_id(stack: Stack) -> int:
    return int(next(g["id"] for g in stack.api.groups() if g["name"] == "paperless-gpt"))


def tag_id(stack: Stack) -> int:
    return int(next(t["id"] for t in stack.api.objects("tags") if t["name"] == "Retitle"))


def assert_as_recorded(stack: Stack, name: str) -> None:
    """Assert that a workflow has what was recorded, and nothing else."""
    wanted = next(
        w for w in hand_made_workflows(group_id(stack), tag_id(stack)) if w["name"] == name
    )
    found = named(stack, name)
    assert (found["order"], found["enabled"]) == (wanted["order"], wanted["enabled"])
    for part in ("triggers", "actions"):
        assert len(found[part]) == len(wanted[part])
        for got, expected in zip(found[part], wanted[part], strict=True):
            assert {key: got[key] for key in expected} == expected
    assert found["triggers"][0]["filter_path"] is None
    assert found["actions"][0]["webhook"] is None


def upload(stack: Stack, folder: Path) -> dict[str, Any]:
    title = f"workflow-{secrets.token_hex(4)}"
    scan = folder / f"{title}.pdf"
    make_pdf([(next(WIDTHS), INKED)]).save(scan)
    stack.consume("alice", scan.name, scan.read_bytes())
    return stack.wait_for_document(title)


def test_apply_creates_each_missing_workflow(family: Family, stack: Stack) -> None:
    owners = owner_workflows(stack)
    for name in (GPT, TITLE):
        stack.api.delete(f"/api/workflows/{named(stack, name)['id']}/")

    checked = family.run("check")
    applied = family.run("apply")

    for name in (GPT, TITLE):
        assert f"workflow {name!r} is missing" in checked.stdout
        assert_as_recorded(stack, name)
    assert applied.returncode == 0, applied.stdout + applied.stderr
    assert family.run("check").stdout == "no differences\n"
    assert owner_workflows(stack) == owners


def test_apply_corrects_a_changed_workflow(family: Family, stack: Stack) -> None:
    owners = owner_workflows(stack)
    for name in (GPT, TITLE):
        workflow = named(stack, name)
        trigger = workflow["triggers"][0] | {"filter_filename": "*.pdf"}
        action = workflow["actions"][0]
        if name == GPT:
            action = action | {"assign_view_groups": []}
        else:
            action = action | {"assign_title": "changed"}
        stack.api.change(
            "workflows",
            workflow["id"],
            order=99,
            enabled=False,
            triggers=[trigger],
            actions=[action, {"type": 1, "assign_title": "second"}],
        )

    checked = family.run("check")
    applied = family.run("apply")

    for name, field in ((GPT, "assign_view_groups"), (TITLE, "assign_title")):
        assert (
            f"workflow {name!r} differs in: order, enabled, triggers[0].filter_filename, "
            f"actions[0].{field}, actions[1] is extra" in checked.stdout
        )
        assert_as_recorded(stack, name)
    assert applied.returncode == 0, applied.stdout + applied.stderr
    changed = stack.api.workflows()
    assert family.run("apply").stdout == "no differences\n"
    assert stack.api.workflows() == changed
    assert owner_workflows(stack) == owners


def test_a_missing_group_blocks_the_workflow(family: Family, stack: Stack) -> None:
    stack.api.delete(f"/api/groups/{group_id(stack)}/")
    before = stack.api.workflows()

    result = family.run("apply")

    assert result.returncode == 1, result.stderr
    assert "(blocked: group paperless-gpt is missing)" in result.stdout
    assert stack.api.workflows() == before


def test_a_missing_tag_blocks_the_workflow(family: Family, stack: Stack) -> None:
    stack.api.delete(f"/api/tags/{tag_id(stack)}/")
    before = stack.api.workflows()

    result = family.run("apply")

    assert result.returncode == 1, result.stderr
    assert "(blocked: no superuser owns a tag 'Retitle')" in result.stdout
    assert stack.api.workflows() == before


def test_two_matching_tags_block_the_workflow(family: Family, stack: Stack) -> None:
    other = family.add_user(is_superuser=True)
    family.list_members(superusers=(other,))
    second = family.as_member(other).add_object("tags", "Retitle")
    family.made.append(f"/api/tags/{second}/")
    stack.api.delete(f"/api/workflows/{named(stack, TITLE)['id']}/")

    result = family.run("apply")

    assert result.returncode == 1, result.stderr
    assert "(blocked: superusers own more than one tag 'Retitle')" in result.stdout
    assert TITLE not in [w["name"] for w in stack.api.workflows()]


def test_two_tags_in_the_filter_block_the_workflow(family: Family, stack: Stack) -> None:
    other = family.add_user(user_permissions=["add_tag", "view_tag"])
    # Read it first. With two tags of this name, `tag_id` can give either one.
    first = tag_id(stack)
    second = family.as_member(other).add_object("tags", "Retitle")
    family.made.append(f"/api/tags/{second}/")
    workflow = named(stack, TITLE)
    trigger = workflow["triggers"][0] | {"filter_has_tags": [first, second]}
    stack.api.change("workflows", workflow["id"], triggers=[trigger])
    before = stack.api.workflows()

    result = family.run("apply")

    assert result.returncode == 1, result.stderr
    assert "(blocked: the workflow uses more than one tag 'Retitle')" in result.stdout
    assert with_sorted_filter_tags(stack.api.workflows()) == with_sorted_filter_tags(before)


def test_an_old_version_in_the_trash_is_not_reported(
    family: Family, stack: Stack, tmp_path: Path
) -> None:
    document = upload(stack, tmp_path)
    identity = document["id"]
    admin = family.user("admin")["id"]
    # A version gets the owner that its document has when the version is made.
    family.api.change("documents", identity, owner=None)
    scan = tmp_path / "version.pdf"
    make_pdf([(next(WIDTHS), INKED)]).save(scan)
    family.api.add_version(identity, scan.name, scan.read_bytes())
    deadline = time.monotonic() + 120
    while len(versions := family.api.get_object("documents", identity)["versions"]) < 2:
        assert time.monotonic() < deadline, "no version after 120 seconds"
        time.sleep(2)
    version = next(v["id"] for v in versions if not v["is_root"])
    family.api.change("documents", identity, owner=admin)
    family.api.delete(f"/api/documents/{identity}/versions/{version}/")
    try:
        assert version in family.api.trash()

        result = family.run("check")

        assert result.stdout == "no differences\n", result.stdout + result.stderr
    finally:
        family.api.delete(f"/api/documents/{identity}/")


@pytest.mark.parametrize("who", ["a stranger", "a member", "a member that is not there"])
def test_an_unsafe_group_keeps_the_workflow_off(family: Family, stack: Stack, who: str) -> None:
    stack.api.change("workflows", named(stack, GPT)["id"], enabled=False)
    name = family.add_user()
    if who == "a member that is not there":
        family.list_members("nobody-by-this-name")
        reason = "a listed member is not in Paperless"
    else:
        identity = family.user(name)["id"]
        stack.api.change("users", identity, groups=[group_id(stack)])
        reason = "paperless-gpt has an unexpected user"
        if who == "a member":
            family.list_members(name, robots=(name,))

    result = family.run("apply")

    assert result.returncode == 1, result.stderr
    assert f"differs in: enabled (blocked: {reason})" in result.stdout
    assert named(stack, GPT)["enabled"] is False


def test_the_title_tag_of_a_member_stays(family: Family, stack: Stack) -> None:
    # #11 moves the superuser rights, so the owner of the tag in use can change.
    owner = family.user(family.add_user())["id"]
    tag = tag_id(stack)
    stack.api.change("tags", tag, owner=owner)
    try:
        result = family.run("check")
        assert "workflow" not in result.stdout, result.stdout

        stack.api.change("workflows", named(stack, TITLE)["id"], order=99)
        corrected = family.run("apply")

        assert corrected.returncode == 0, corrected.stdout + corrected.stderr
        assert_as_recorded(stack, TITLE)
    finally:
        stack.api.change("tags", tag, owner=family.user("admin")["id"])


def test_check_reports_risky_access_and_apply_leaves_it(
    family: Family, stack: Stack, tmp_path: Path
) -> None:
    live, trashed = upload(stack, tmp_path), upload(stack, tmp_path)
    for document in (live, trashed):
        family.api.change("documents", document["id"], owner=None)
    family.api.delete(f"/api/documents/{trashed['id']}/")
    member = family.add_user(is_superuser=True)
    stranger = family.add_user(is_superuser=True)
    expected = family.add_user(is_superuser=True)
    robot, guest = family.add_user(), family.add_user()
    for name in (robot, guest):
        family.api.change("users", family.user(name)["id"], groups=[group_id(stack)])
    extra = f"other-{secrets.token_hex(4)}"
    family.add_group(extra, [])
    family.list_members(member, superusers=(member, expected), robots=(robot,))

    try:
        for command in ("check", "apply"):
            result = family.run(command)

            assert result.returncode == 1, result.stderr
            for text in (
                f"document {live['id']} {live['title']!r} has no owner",
                f"document {trashed['id']} {trashed['title']!r} in the trash has no owner",
                f"user {member} is a superuser that the policy does not expect",
                f"user {stranger} is a superuser that the policy does not expect",
                f"user {guest} is in paperless-gpt, and the policy does not expect it",
                f"group {extra!r} is not in the policy",
            ):
                assert text in result.stdout
            assert f"user {expected} " not in result.stdout
            assert f"user {robot} " not in result.stdout
        assert family.api.get_object("documents", live["id"])["owner"] is None
        assert trashed["id"] in family.api.trash()
        assert family.user(guest)["groups"] == [group_id(stack)]
        assert family.user(stranger)["is_superuser"] is True
    finally:
        family.api.delete(f"/api/documents/{live['id']}/")


def test_the_corrected_title_workflow_runs(family: Family, stack: Stack, tmp_path: Path) -> None:
    stack.api.delete(f"/api/workflows/{named(stack, TITLE)['id']}/")
    assert family.run("apply").returncode == 0
    document = upload(stack, tmp_path)

    family.api.change("documents", document["id"], tags=[tag_id(stack)])

    title = family.api.get_object("documents", document["id"])["title"]
    assert title != document["title"]
    assert title[:8].isdigit()


def test_only_the_order_of_the_filter_tags_is_no_change() -> None:
    def read(*tags: int, enabled: bool = True) -> list[dict[str, Any]]:
        return [{"enabled": enabled, "triggers": [{"filter_has_tags": list(tags)}]}]

    assert with_sorted_filter_tags(read(2, 1)) == with_sorted_filter_tags(read(1, 2))
    assert with_sorted_filter_tags(read(1, 2)) != with_sorted_filter_tags(read(1, 3))
    assert with_sorted_filter_tags(read(1, 2)) != with_sorted_filter_tags(read(1))
    assert with_sorted_filter_tags(read(1, 2)) != with_sorted_filter_tags(read(1, 2, enabled=False))
