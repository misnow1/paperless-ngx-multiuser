"""Run the owner script against a throwaway Paperless stack."""

import csv
import subprocess
import sys
from pathlib import Path

from stack.compose import ROOT
from stack.test_policy import SHARED, Family, family

__all__ = ["family"]
SCRIPT = ROOT / "policy" / "transfer_owner.py"


def run(family: Family, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *arguments],
        env={"PAPERLESS_URL": family.url, "PAPERLESS_TOKEN": family.token},
        capture_output=True,
        text=True,
        timeout=120,
    )


def keep_only(sheet: Path, made: set[tuple[str, str]]) -> None:
    """Keep the rows of this test, and publish them. The stack has objects of other tests."""
    with sheet.open(newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)
        columns = list(reader.fieldnames or [])
        rows = [row for row in reader if (row["kind"], row["id"]) in made]
    assert {(row["kind"], row["id"]) for row in rows} == made
    with sheet.open("w", newline="") as file:
        writer = csv.DictWriter(file, columns)
        writer.writeheader()
        writer.writerows(row | {"publish": "yes"} for row in rows)


def test_apply_changes_the_owner_and_keeps_each_grant(family: Family, tmp_path: Path) -> None:
    group = family.add_group("Family", [])
    name = family.add_user()
    member = family.user(name)["id"]
    reader = family.user(family.add_user())["id"]
    admin = family.user("admin")["id"]
    made = [(kind, family.add_object(kind)[0]) for kind, _ in SHARED]
    made.append(("tags", family.add_object("tags", parent=made[0][1])[0]))
    grants = {
        "view": {"users": [reader], "groups": [group]},
        "change": {"users": [reader], "groups": [group]},
    }
    for kind, identity in made:
        family.api.change(kind, identity, owner=member, set_permissions=grants)
    before = [family.api.get_object(kind, identity) for kind, identity in made]
    sheet = tmp_path / "sheet.csv"
    written = run(family, "worksheet", str(sheet), "--owner", "admin")
    assert written.returncode == 0, written.stderr
    keep_only(sheet, {(kind, str(identity)) for kind, identity in made})

    dry = run(family, "apply", str(sheet), "--owner", "admin", "--dry-run")
    assert dry.returncode == 0, dry.stdout + dry.stderr
    assert [family.api.get_object(kind, identity) for kind, identity in made] == before
    applied = run(family, "apply", str(sheet), "--owner", "admin")

    assert applied.returncode == 0, applied.stdout + applied.stderr
    for (kind, identity), old in zip(made, before, strict=True):
        found = family.api.get_object(kind, identity)
        assert found["owner"] == admin
        assert found["permissions"] == old["permissions"]
        assert found["name"] == old["name"]
    again = run(family, "apply", str(sheet), "--owner", "admin")
    assert again.returncode == 0, again.stdout + again.stderr
    assert "nothing to change" in again.stdout
