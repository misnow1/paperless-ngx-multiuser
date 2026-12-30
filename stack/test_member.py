"""Use a throwaway Paperless as a member of `Family`, after the tool applied the policy."""

import itertools
import secrets
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.error import HTTPError

import pytest

from stack.api import Api
from stack.conftest import Stack
from stack.test_policy import Family
from tests.test_pre_consume import INKED, make_pdf

# Paperless refuses a duplicate, so each PDF gets a width that no other stack test uses.
WIDTHS = itertools.count(600, 10)


@dataclass
class Household:
    """Two members of `Family`, and the documents that a test uploads."""

    stack: Stack
    family: Family
    folder: Path
    first: Api
    second: Api
    first_id: int

    def upload(self, member: Api) -> dict[str, Any]:
        """Upload a PDF as a member, and wait for the import."""
        title = f"member-{secrets.token_hex(4)}"
        scan = self.folder / f"{title}.pdf"
        make_pdf([(next(WIDTHS), INKED)]).save(scan)
        member.upload(scan.name, title, scan.read_bytes())
        return self.stack.wait_for_document(title)

    def keep(self, kind: str, identity: int) -> None:
        """Delete the object after the test, before its owner."""
        self.family.made.append(f"/api/{kind}/{identity}/")

    def document(self, identity: int) -> dict[str, Any]:
        """Return the document as the superuser sees it."""
        return self.family.api.get_object("documents", identity)


@pytest.fixture
def household(stack: Stack, tmp_path: Path) -> Iterator[Household]:
    family = Family(stack, tmp_path)
    try:
        first, second = family.add_user(), family.add_user()
        family.list_members(first, second)
        result = family.run("apply")
        assert result.returncode == 0, result.stdout + result.stderr
        yield Household(
            stack,
            family,
            tmp_path,
            family.as_member(first),
            family.as_member(second),
            family.user(first)["id"],
        )
    finally:
        family.clean_up()


def refused(call: Callable[[], object]) -> int:
    """Return the HTTP status of a request that Paperless refuses."""
    with pytest.raises(HTTPError) as error:
        call()
    return int(error.value.code)


def test_a_member_uploads_edits_tags_and_deletes_their_document(household: Household) -> None:
    family, member = household.family, household.first
    shared, _ = family.add_object("tags")
    result = family.run("apply")
    assert result.returncode == 0, result.stdout + result.stderr
    own = member.add_object("tags", f"own-{secrets.token_hex(4)}")
    household.keep("tags", own)

    identity = household.upload(member)["id"]
    assert household.document(identity)["owner"] == household.first_id

    title = f"renamed-{secrets.token_hex(4)}"
    member.change("documents", identity, title=title, tags=[shared, own])
    changed = household.document(identity)
    assert (changed["title"], sorted(changed["tags"])) == (title, sorted([shared, own]))

    member.delete(f"/api/documents/{identity}/")
    assert refused(lambda: member.get_object("documents", identity)) == 404
    assert identity in member.trash()


def test_a_member_cannot_touch_a_private_document_of_another(household: Household) -> None:
    identity = household.upload(household.first)["id"]
    household.keep("documents", identity)
    before = household.document(identity)
    other = household.second

    assert refused(lambda: other.get_object("documents", identity)) == 404
    assert refused(lambda: other.change("documents", identity, title="taken")) == 404
    assert refused(lambda: other.delete(f"/api/documents/{identity}/")) == 404
    assert household.document(identity) == before


def test_a_member_cannot_change_a_document_shared_for_view(household: Household) -> None:
    identity = household.upload(household.first)["id"]
    household.keep("documents", identity)
    group = household.family.group()
    assert group is not None
    household.first.change(
        "documents", identity, set_permissions={"view": {"groups": [group["id"]]}}
    )
    before = household.document(identity)
    other = household.second

    assert other.get_object("documents", identity)["id"] == identity
    assert refused(lambda: other.change("documents", identity, title="taken")) == 403
    assert refused(lambda: other.delete(f"/api/documents/{identity}/")) == 403
    assert refused(lambda: other.add_note(identity, "not mine")) == 403
    assert household.document(identity) == before


def test_a_member_adds_and_deletes_a_note(household: Household) -> None:
    member = household.first
    identity = household.upload(member)["id"]
    household.keep("documents", identity)

    notes = member.add_note(identity, "paid")

    assert [note["note"] for note in notes] == ["paid"]
    member.delete(f"/api/documents/{identity}/notes/?id={notes[0]['id']}")
    assert household.document(identity)["notes"] == []


def test_a_member_adds_changes_and_deletes_a_saved_view(household: Household) -> None:
    member = household.first
    name = f"view-{secrets.token_hex(4)}"

    identity = member.add_object("saved_views", name, sort_field="created", filter_rules=[])

    assert member.get_object("saved_views", identity)["owner"] == household.first_id
    member.change("saved_views", identity, name=f"{name}-2")
    assert member.get_object("saved_views", identity)["name"] == f"{name}-2"
    member.delete(f"/api/saved_views/{identity}/")
    assert refused(lambda: member.get_object("saved_views", identity)) == 404


def test_a_member_cannot_touch_a_saved_view_of_another(household: Household) -> None:
    name = f"view-{secrets.token_hex(4)}"
    identity = household.first.add_object(
        "saved_views", name, sort_field="created", filter_rules=[]
    )
    household.keep("saved_views", identity)
    other = household.second

    assert refused(lambda: other.get_object("saved_views", identity)) == 404
    assert refused(lambda: other.change("saved_views", identity, name="taken")) == 404
    assert refused(lambda: other.delete(f"/api/saved_views/{identity}/")) == 404
    assert household.first.get_object("saved_views", identity)["name"] == name


def test_a_member_can_destroy_a_document_with_no_owner(household: Household) -> None:
    # The README states this risk.
    identity = household.upload(household.first)["id"]
    household.family.api.change("documents", identity, owner=None)
    other = household.second

    other.change("documents", identity, title=f"changed-{identity}")
    assert household.document(identity)["title"] == f"changed-{identity}"
    other.delete(f"/api/documents/{identity}/")
    # Paperless answers OK also when the delete fails, so look in the trash.
    assert identity in household.family.api.trash()
    other.empty_trash([identity])
    assert identity not in household.family.api.trash()
