"""Run the owner script as a user runs it. These cases need no Paperless."""

import csv
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from tests.test_policy import (
    OBJECT_LISTS,
    TOKEN,
    Server,
    page,
    serve,
    serve_lists,
    tag,
    user,
)

SCRIPT = Path(__file__).resolve().parent.parent / "policy" / "transfer_owner.py"
COLUMNS = [
    *("kind", "id", "name", "owner", "match", "matching_algorithm"),
    *("parent", "inbox", "grants", "publish"),
]
ADMIN = user(1, "admin", superuser=True)
ALICE = user(2, "alice")


def run(url: str, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *arguments],
        env={"PAPERLESS_URL": url, "PAPERLESS_TOKEN": TOKEN},
        capture_output=True,
        text=True,
        timeout=60,
    )


def item(identity: int, name: str, owner: int | None, **fields: object) -> dict[str, object]:
    """Return a tag as a list of objects gives it, with a matching rule."""
    rule: dict[str, object] = {"match": "", "matching_algorithm": 0}
    return tag(identity, name, [], owner=owner, **(rule | fields))


def serve_tags(server: Server, *tags: dict[str, object]) -> None:
    serve_lists(server)
    server.replies["/api/users/?page=1"] = page(ADMIN, ALICE)
    server.replies[OBJECT_LISTS[0]] = page(*tags)


def read_rows(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as file:
        return list(csv.DictReader(file))


def test_the_worksheet_lists_each_object_with_a_default(tmp_path: Path) -> None:
    sheet = tmp_path / "sheet.csv"
    with serve() as server:
        serve_tags(
            server,
            item(1, "bank", 1, match="account 42", matching_algorithm=3),
            item(2, "todo", 1, is_inbox_tag=True),
            item(3, "of alice", 2),
            item(4, "no owner", None),
            item(5, "=1+1", 1, parent=1),
        )

        result = run(server.url, "worksheet", str(sheet))

    assert result.returncode == 0, result.stderr
    assert set(server.methods) == {"GET"}
    assert stat.S_IMODE(sheet.stat().st_mode) == 0o600
    rows = read_rows(sheet)
    assert list(rows[0]) == COLUMNS
    assert [(x["id"], x["owner"], x["publish"]) for x in rows] == [
        ("1", "admin", "yes"),
        ("2", "admin", "no"),
        ("3", "alice", ""),
        ("4", "", "yes"),
        ("5", "admin", "yes"),
    ]
    assert (rows[0]["match"], rows[0]["matching_algorithm"]) == ("account 42", "3")
    # A spreadsheet must not read a name as a formula.
    assert (rows[4]["name"], rows[4]["parent"]) == ("'=1+1", "1")


def test_the_worksheet_does_not_replace_a_file(tmp_path: Path) -> None:
    sheet = tmp_path / "sheet.csv"
    sheet.write_text("my decisions")
    with serve() as server:
        serve_tags(server)

        result = run(server.url, "worksheet", str(sheet))

    assert result.returncode == 2, result.stdout
    assert "already exists" in result.stderr
    assert sheet.read_text() == "my decisions"


def make_sheet(server: Server, sheet: Path, decisions: dict[str, str]) -> None:
    """Write a worksheet of what the server has, then decide, by the ID of each object."""
    assert run(server.url, "worksheet", str(sheet)).returncode == 0
    edit_sheet(sheet, {key: {"publish": value} for key, value in decisions.items()})


def edit_sheet(sheet: Path, changes: dict[str, dict[str, str]]) -> None:
    rows = read_rows(sheet)
    for row in rows:
        row.update(changes.get(row["id"], {}))
    with sheet.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


def apply(server: Server, sheet: Path, *more: str) -> subprocess.CompletedProcess[str]:
    return run(server.url, "apply", str(sheet), "--owner", "admin", *more)


Tags = list[dict[str, object]]


@pytest.mark.parametrize(
    ("tags", "decisions", "message"),
    [
        ([item(1, "a", 2)], {"1": ""}, "tag 1 'a': publish must be yes or no"),
        ([item(1, "a", 2)], {"1": "ja"}, "tag 1 'a': publish must be yes or no"),
        ([item(1, "a", 1, is_inbox_tag=True)], {"1": "yes"}, "tag 1 'a' is an inbox tag"),
        ([item(1, "a", None)], {"1": "no"}, "tag 1 'a' has no owner, so it cannot stay"),
        ([item(1, "a", 1)], {"1": "no"}, "admin already owns tag 1 'a', so it cannot stay private"),
        (
            [item(1, "top", 2), item(2, "below", 2, parent=1)],
            {"1": "no", "2": "yes"},
            "tag 2 'below' is below tag 1 'top', which is not published",
        ),
        (
            [item(1, "Bank", 1), item(2, "bank", 2)],
            {"2": "yes"},
            "admin would own two tags with the name 'bank'",
        ),
    ],
)
def test_apply_refuses_the_whole_worksheet(
    tmp_path: Path, tags: Tags, decisions: dict[str, str], message: str
) -> None:
    sheet = tmp_path / "sheet.csv"
    with serve() as server:
        # A good row beside the bad one must not be written either.
        serve_tags(server, *tags, item(9, "good", 2))
        make_sheet(server, sheet, {"9": "yes"} | decisions)

        result = apply(server, sheet)

    assert result.returncode == 1, result.stdout + result.stderr
    assert message in result.stdout
    assert set(server.methods) == {"GET"}


@pytest.mark.parametrize(
    ("change", "value"),
    [("name", "other"), ("match", "new rule"), ("matching_algorithm", "1"), ("parent", "9")],
)
def test_apply_refuses_a_row_that_no_longer_matches(
    tmp_path: Path, change: str, value: str
) -> None:
    sheet = tmp_path / "sheet.csv"
    with serve() as server:
        serve_tags(server, item(1, "a", 2))
        make_sheet(server, sheet, {"1": "yes"})
        edit_sheet(sheet, {"1": {change: value}})

        result = apply(server, sheet)

    assert result.returncode == 1, result.stdout + result.stderr
    assert f"{change} is not the same as in Paperless" in result.stdout
    assert set(server.methods) == {"GET"}


def test_apply_refuses_a_new_owner_of_the_object(tmp_path: Path) -> None:
    sheet = tmp_path / "sheet.csv"
    with serve() as server:
        serve_tags(server, item(1, "a", 2))
        make_sheet(server, sheet, {"1": "yes"})
        server.replies["/api/users/?page=1"] = page(ADMIN, ALICE, user(3, "bob"))
        server.replies[OBJECT_LISTS[0]] = page(item(1, "a", 3))

        result = apply(server, sheet)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "the owner is not the same as in Paperless" in result.stdout


@pytest.mark.parametrize("owner", ["alice", "nobody"])
def test_apply_refuses_an_owner_who_is_not_a_superuser(tmp_path: Path, owner: str) -> None:
    sheet = tmp_path / "sheet.csv"
    with serve() as server:
        serve_tags(server, item(1, "a", 2))
        make_sheet(server, sheet, {"1": "yes"})

        result = run(server.url, "apply", str(sheet), "--owner", owner)

    assert result.returncode == 2, result.stdout
    assert f"{owner} is not a superuser" in result.stderr


@pytest.mark.parametrize(
    "content",
    ["", "kind,id\n", ",".join(COLUMNS) + "\ntag,1\n", ",".join(COLUMNS) + "\nnote,x" + "," * 8],
)
def test_apply_refuses_a_file_that_is_not_a_worksheet(tmp_path: Path, content: str) -> None:
    sheet = tmp_path / "sheet.csv"
    sheet.write_text(content)
    with serve() as server:
        serve_tags(server)

        result = apply(server, sheet)

    assert result.returncode in (1, 2), result.stdout
    assert "Traceback" not in result.stderr
    assert "row" in result.stdout or "column" in result.stderr
    assert set(server.methods) == {"GET"}


BULK = "/api/bulk_edit_objects/"
OK: tuple[int, dict[str, str], bytes] = (200, {}, b'{"result": "OK"}')


def owner_body(kind: str, *objects: int) -> dict[str, object]:
    """Return the request that changes only the owner, so it keeps each grant."""
    body = {"object_type": kind, "objects": list(objects), "operation": "set_permissions"}
    return body | {"owner": 1}


def test_apply_changes_only_the_owner_of_each_yes_row(tmp_path: Path) -> None:
    sheet = tmp_path / "sheet.csv"
    with serve() as server:
        serve_tags(server, item(1, "a", 2), item(2, "b", 2), item(3, "c", None))
        server.replies[OBJECT_LISTS[1]] = page(item(4, "d", 2))
        server.replies[BULK] = OK
        make_sheet(server, sheet, {"1": "yes", "2": "no", "3": "yes", "4": "yes"})

        result = apply(server, sheet)

    assert result.returncode == 0, result.stdout + result.stderr
    assert server.bodies == [owner_body("tags", 1, 3), owner_body("correspondents", 4)]


def test_a_dry_run_only_says_what_would_change(tmp_path: Path) -> None:
    sheet = tmp_path / "sheet.csv"
    with serve() as server:
        serve_tags(server, item(1, "a", 2))
        make_sheet(server, sheet, {"1": "yes"})

        result = apply(server, sheet, "--dry-run")

    assert result.returncode == 0, result.stderr
    assert "would make admin the owner of tag 1 'a'" in result.stdout
    assert set(server.methods) == {"GET"}


def test_a_run_after_a_failed_call_does_the_rest(tmp_path: Path) -> None:
    sheet = tmp_path / "sheet.csv"
    with serve() as server:
        serve_tags(server, item(1, "a", 2))
        server.replies[OBJECT_LISTS[1]] = page(item(4, "d", 2))
        make_sheet(server, sheet, {"1": "yes", "4": "yes"})
        # The tags changed, and the call for the correspondents failed.
        server.replies[OBJECT_LISTS[0]] = page(item(1, "a", 1))
        server.replies[BULK] = OK

        result = apply(server, sheet)

        assert result.returncode == 0, result.stdout + result.stderr
        assert server.bodies == [owner_body("correspondents", 4)]
        server.replies[OBJECT_LISTS[1]] = page(item(4, "d", 1))
        again = apply(server, sheet)

    assert again.returncode == 0, again.stdout + again.stderr
    assert "nothing to change" in again.stdout
    assert len(server.bodies) == 1


def test_a_refused_call_stops_the_run(tmp_path: Path) -> None:
    sheet = tmp_path / "sheet.csv"
    with serve() as server:
        serve_tags(server, item(1, "a", 2))
        server.replies[BULK] = (400, {}, b"Error performing bulk permissions edit")
        make_sheet(server, sheet, {"1": "yes"})

        result = apply(server, sheet)

    assert result.returncode == 2, result.stdout
    assert "HTTP 400" in result.stderr
