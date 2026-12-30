"""The rows of the owner worksheet: make them from objects of the Paperless API, and check them.

The functions take plain values and do no I/O.
"""

from dataclasses import dataclass
from typing import Any

# The columns that must still match Paperless when the worksheet is applied.
COMPARED = ("name", "match", "matching_algorithm", "parent", "inbox")
COLUMNS = ("kind", "id", "name", "owner", *COMPARED[1:], "grants", "publish")
# A spreadsheet reads a cell that starts with one of these as a formula. A user chooses a name.
FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")


def cell(value: object) -> str:
    """Return a value as the worksheet holds it."""
    text = "" if value is None else str(value)
    return f"'{text}" if text.startswith(FORMULA_STARTS) else text


def default_publish(item: dict[str, Any], superusers: set[int]) -> str:
    """Return the decision that a new worksheet proposes. A blank one needs a person."""
    if item.get("is_inbox_tag"):
        return "no"
    if item["owner"] is None or item["owner"] in superusers:
        return "yes"
    # Publishing takes the object from its owner, so no default does that.
    return ""


def make_row(
    kind: str,
    item: dict[str, Any],
    users: dict[int, str],
    groups: dict[int, str],
) -> dict[str, str]:
    """Return the row of one object, without a decision."""
    owner = item["owner"]
    values = {
        "kind": kind,
        "id": item["id"],
        "name": item["name"],
        "owner": None if owner is None else users.get(owner, f"user {owner}"),
        "match": item["match"],
        "matching_algorithm": item["matching_algorithm"],
        "parent": item.get("parent"),
        "inbox": "yes" if item.get("is_inbox_tag") else "no",
        "grants": describe_grants(item["permissions"], users, groups),
    }
    return {key: cell(value) for key, value in values.items()}


def describe_grants(
    permissions: dict[str, Any], users: dict[int, str], groups: dict[int, str]
) -> str:
    """Name each user and group that has a grant. It is only for the person who decides."""
    found = []
    for action in ("view", "change"):
        entry = permissions.get(action, {})
        for label, names, key in (("user", users, "users"), ("group", groups, "groups")):
            found += [f"{action}: {label} {names.get(i, i)}" for i in entry.get(key, [])]
    return "; ".join(found)


# The kind and the ID of an object.
Key = tuple[str, str]


@dataclass(frozen=True)
class Found:
    """One object of Paperless, and its row as a new worksheet would hold it."""

    label: str  # For a message, such as `tag 3 'bank'`.
    row: dict[str, str]
    item: dict[str, Any]


def check_rows(
    rows: list[dict[str, str]], found: dict[Key, Found], target: int, target_name: str
) -> list[str]:
    """Return each reason not to apply the worksheet. `target` is the ID of the new owner."""
    problems = []
    seen: set[Key] = set()
    decided: dict[Key, str] = {}
    for number, row in enumerate(rows, start=2):
        key = (row["kind"], row["id"])
        if key not in found:
            problems.append(f"row {number}: Paperless has no {row['kind']} with ID {row['id']!r}")
        elif key in seen:
            problems.append(f"row {number}: {found[key].label} is in the worksheet twice")
        else:
            decided[key] = row["publish"].strip().lower()
            problems += check_row(row, found[key], decided[key], target, target_name)
        seen.add(key)
    published = publishable(found, decided, target)
    return [
        *problems,
        *check_parents(found, decided, published),
        *check_names(found, published, target_name),
    ]


def check_row(
    row: dict[str, str], found: Found, publish: str, target: int, target_name: str
) -> list[str]:
    """Return each problem of one row."""
    label, owner = found.label, found.item["owner"]
    problems = [
        f"{label}: {column} is not the same as in Paperless"
        for column in COMPARED
        if row[column] != found.row[column]
    ]
    # After a run that changed it, the owner is the target and not the one in the row.
    if owner != target and row["owner"] != found.row["owner"]:
        problems.append(f"{label}: the owner is not the same as in Paperless")
    if publish not in ("yes", "no"):
        problems.append(f"{label}: publish must be yes or no")
    inbox = bool(found.item.get("is_inbox_tag"))
    if publish == "yes" and inbox:
        problems.append(f"{label} is an inbox tag, which must stay private")
    if publish == "no" and owner is None:
        problems.append(f"{label} has no owner, so it cannot stay without a decision to publish")
    # The policy tool shares each object of a superuser, except an inbox tag.
    if publish == "no" and owner == target and not inbox:
        problems.append(f"{target_name} already owns {label}, so it cannot stay private")
    return problems


def publishable(found: dict[Key, Found], decided: dict[Key, str], target: int) -> set[Key]:
    """Return each object that the target owns after the run."""
    return {
        key
        for key, item in found.items()
        if decided.get(key) == "yes" or item.item["owner"] == target
    }


def check_parents(
    found: dict[Key, Found], decided: dict[Key, str], published: set[Key]
) -> list[str]:
    """Return each tag to publish that has a parent which stays private.

    Paperless puts each parent of a tag on a document, also one that the user cannot view.
    """
    problems = []
    for key, item in found.items():
        if decided.get(key) != "yes":
            continue
        parent = (key[0], str(item.item.get("parent")))
        seen = {key}
        while parent in found and parent not in seen:
            above = found[parent]
            if parent not in published or above.item.get("is_inbox_tag"):
                problems.append(f"{item.label} is below {above.label}, which is not published")
            seen.add(parent)
            parent = (key[0], str(above.item.get("parent")))
    return problems


def check_names(found: dict[Key, Found], published: set[Key], target_name: str) -> list[str]:
    """Return each name that two published objects of one kind have, also in another case.

    Paperless lets one user own only one object of a kind with a name.
    """
    names: set[tuple[str, str]] = set()
    problems = []
    for key in sorted(published):
        name = found[key].item["name"]
        folded = (key[0], name.casefold())
        if folded in names:
            kind = key[0].replace("_", " ")
            problems.append(f"{target_name} would own two {kind} with the name {name!r}")
        names.add(folded)
    return problems


def changes(rows: list[dict[str, str]], found: dict[Key, Found], target: int) -> list[Key]:
    """Return each object whose owner a checked worksheet changes."""
    keys = [(row["kind"], row["id"]) for row in rows if row["publish"].strip().lower() == "yes"]
    return [key for key in keys if found[key].item["owner"] != target]
