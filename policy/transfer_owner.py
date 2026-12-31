#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.14,<3.15"
# dependencies = []
# ///
"""Change the owner of tags, correspondents and document types from a reviewed worksheet.

It reads the URL and the token from PAPERLESS_URL and PAPERLESS_TOKEN. The token must be from a
superuser.
"""

import argparse
import csv
import os
import sys
from pathlib import Path
from typing import Any

from paperless_api import (
    Client,
    ToolError,
    guard,
    has_fields,
    read_token,
    read_url,
    require_superuser,
)
from paperless_policy import EDITED, Kind, describe, read_objects
from worksheet import (
    COLUMNS,
    Found,
    Key,
    changes,
    check_rows,
    default_publish,
    make_row,
    ownerless_inbox,
    warnings,
)

HELP = """Change the owner of tags, correspondents and document types, from a worksheet.

`worksheet FILE --owner USER` writes one row for each object. It only reads Paperless. It proposes
`yes` for the objects of USER, of each `--from` user and with no owner, and leaves the others
blank. It proposes `no` for each inbox tag. Write `yes` or `no` in the `publish` column of each
row. The file can hold private text, so do not commit it.

`apply FILE --owner USER` makes USER the owner of each `yes` row, and keeps each grant. USER must
be a superuser. It changes nothing when one row is wrong. Run it again after a failed run.

Set PAPERLESS_URL to the address of Paperless, and PAPERLESS_TOKEN to the API token of a
superuser.
"""


def read_kind(client: Client, kind: Kind) -> list[dict[str, Any]]:
    """Return the objects of one kind, each with its matching rule."""
    objects = read_objects(client, kind)
    fields = {"match": str, "matching_algorithm": int}
    if not all(has_fields(item, fields) for item in objects):
        raise ToolError(f"unexpected reply from GET /api/{kind.api}/")
    return sorted(objects, key=lambda item: item["id"])


def read_users(client: Client) -> list[dict[str, Any]]:
    return client.get_all("/api/users/", {"id": int, "username": str, "is_superuser": bool})


def superuser_id(users: list[dict[str, Any]], name: str) -> int:
    for user in users:
        if user["username"] == name and user["is_superuser"]:
            return int(user["id"])
    raise ToolError(f"{name} is not a superuser of Paperless")


def write_worksheet(client: Client, path: Path, owner: str, sources: list[str]) -> int:
    users = read_users(client)
    names = {user["id"]: user["username"] for user in users}
    ids = {name: identity for identity, name in names.items()}
    if unknown := [name for name in sources if name not in ids]:
        raise ToolError(f"Paperless has no user {unknown[0]}")
    proposed = {superuser_id(users, owner), *(ids[name] for name in sources)}
    groups = client.get_all("/api/groups/", {"id": int, "name": str})
    group_names = {group["id"]: group["name"] for group in groups}
    rows = [
        make_row(kind.api, item, names, group_names) | {"publish": default_publish(item, proposed)}
        for kind in EDITED
        for item in read_kind(client, kind)
    ]
    # A new file, so it never replaces the decisions of a person. Only the owner can read it.
    try:
        handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise ToolError(f"the file {path} already exists") from None
    except OSError as error:
        raise ToolError(f"cannot write {path}: {error.strerror}") from None
    # The byte order mark tells a spreadsheet that the file is UTF-8.
    with os.fdopen(handle, "w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    print(f"wrote {len(rows)} rows to {path}")
    for notice in ownerless_inbox(read_found(client, users)):
        print(notice)
    return 0


def read_rows(path: Path) -> list[dict[str, str]]:
    """Return the rows of a worksheet. A spreadsheet can add a byte order mark."""
    try:
        with path.open(newline="", encoding="utf-8-sig") as file:
            reader = csv.DictReader(file)
            columns = reader.fieldnames
            # The reader skips empty lines, so keep the line of each row for a message.
            numbered = [(reader.line_num, row) for row in reader]
    except (OSError, UnicodeDecodeError, csv.Error) as error:
        raise ToolError(f"cannot read {path}: {type(error).__name__}") from None
    if list(columns or []) != list(COLUMNS):
        raise ToolError(f"the file {path} must have the columns {', '.join(COLUMNS)}")
    # A row with another number of cells has None as a key or as a value.
    for number, row in numbered:
        if None in row or None in row.values():
            raise ToolError(f"line {number} of {path} does not have {len(COLUMNS)} columns")
    return [row for _, row in numbered]


def read_found(client: Client, users: list[dict[str, Any]]) -> dict[Key, Found]:
    """Return each object of Paperless, by its kind and ID."""
    names = {user["id"]: user["username"] for user in users}
    found = {}
    for kind in EDITED:
        for item in read_kind(client, kind):
            row = make_row(kind.api, item, names, {})
            found[(kind.api, row["id"])] = Found(describe(kind, item), row, item)
    return found


def transfer(client: Client, path: Path, owner: str, dry_run: bool) -> int:
    rows = read_rows(path)
    users = read_users(client)
    target = superuser_id(users, owner)
    found = read_found(client, users)
    problems = check_rows(rows, found, target, owner)
    if problems:
        print("\n".join(problems))
        print(f"nothing changed: {len(problems)} problem(s)")
        return 1
    missing = len(found.keys() - {(row["kind"], row["id"]) for row in rows})
    if missing:
        print(f"{missing} object(s) of Paperless are not in the worksheet, and keep their owner")
    superusers = {user["id"]: user["username"] for user in users if user["is_superuser"]}
    for warning in warnings(rows, found, superusers):
        print(warning)
    keys = changes(rows, found, target)
    for kind in EDITED:
        ids = [int(identity) for api, identity in keys if api == kind.api]
        if not ids:
            continue
        if dry_run:
            for identity in ids:
                print(f"would make {owner} the owner of {found[(kind.api, str(identity))].label}")
            continue
        # With no `permissions` and no `merge`, Paperless changes the owner and keeps each grant.
        body = {
            "object_type": kind.api,
            "objects": ids,
            "operation": "set_permissions",
            "owner": target,
        }
        client.call("POST", "/api/bulk_edit_objects/", body)
        print(f"done: {owner} now owns {len(ids)} more {kind.label}(s)")
    if not keys:
        print(f"nothing to change: {owner} owns each `yes` row")
    return 0


def run(args: argparse.Namespace) -> int:
    client = Client(read_url(), read_token())
    require_superuser(client)
    if args.command == "apply":
        return transfer(client, args.file, args.owner, args.dry_run)
    return write_worksheet(client, args.file, args.owner, args.sources)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        description=HELP, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    sheet = commands.add_parser("worksheet", help="write a new worksheet")
    sheet.add_argument("file", type=Path)
    sheet.add_argument("--owner", required=True, help="the superuser who is to get the objects")
    sheet.add_argument(
        "--from",
        dest="sources",
        action="append",
        default=[],
        metavar="USER",
        help="propose `yes` for the objects of this user too (you can repeat it)",
    )
    apply = commands.add_parser("apply", help="change the owners that a worksheet names")
    apply.add_argument("file", type=Path)
    apply.add_argument("--owner", required=True, help="the superuser who gets the objects")
    apply.add_argument("--dry-run", action="store_true", help="say what would change")
    args = parser.parse_args(argv)
    return guard(lambda: run(args))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
