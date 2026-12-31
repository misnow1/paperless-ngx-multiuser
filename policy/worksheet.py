"""The rows of the owner worksheet: make them from objects of the Paperless API, and check them.

The functions take plain values and do no I/O.
"""

import unicodedata
from dataclasses import dataclass
from typing import Any

from paperless_policy import ancestors

# The columns that must still match Paperless when the worksheet is applied.
COMPARED = ("name", "match", "matching_algorithm", "parent", "inbox")
COLUMNS = ("kind", "id", "name", "owner", *COMPARED[1:], "grants", "publish")
# A spreadsheet reads a cell that starts with one of these as a formula. A user chooses a name.
FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")


def cell(value: object) -> str:
    """Return a value as the worksheet holds it."""
    text = "" if value is None else str(value)
    return f"'{text}" if text.startswith(FORMULA_STARTS) else text


def default_publish(item: dict[str, Any], sources: set[int]) -> str:
    """Return the decision that a new worksheet proposes. A blank one needs a person.

    `sources` has the new owner, and each user whose objects the person means to publish.
    """
    if item.get("is_inbox_tag"):
        return "no"
    if item["owner"] is None or item["owner"] in sources:
        return "yes"
    # Publishing takes the object from its owner and cannot be undone, so a person decides.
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


def decision(row: dict[str, str]) -> str:
    """Return what a person wrote in `publish`."""
    return row["publish"].strip().lower()


def check_rows(
    rows: list[dict[str, str]], found: dict[Key, Found], target: int, target_name: str
) -> list[str]:
    """Return each reason not to apply the worksheet. `target` is the ID of the new owner."""
    problems = []
    decided: dict[Key, str] = {}
    for row in rows:
        key = (row["kind"], row["id"])
        if key not in found:
            problems.append(f"Paperless has no {row['kind']} with ID {row['id']!r}")
        elif key in decided:
            problems.append(f"{found[key].label} is in the worksheet twice")
        else:
            decided[key] = decision(row)
            problems += check_row(row, found[key], target)
            problems += check_decision(found[key], decided[key], target, target_name)
    published = publishable(found, decided, target)
    return [
        *problems,
        *check_parents(found, decided, published),
        *check_names(found, published, target, target_name),
    ]


def check_row(row: dict[str, str], found: Found, target: int) -> list[str]:
    """Return each way that Paperless changed since the worksheet."""
    problems = [
        f"{found.label}: {column} is not the same as in Paperless"
        for column in COMPARED
        if row[column] != found.row[column]
    ]
    # After a run that changed it, the owner is the target and not the one in the row.
    if found.item["owner"] != target and row["owner"] != found.row["owner"]:
        problems.append(f"{found.label}: the owner is not the same as in Paperless")
    return problems


def check_decision(found: Found, publish: str, target: int, target_name: str) -> list[str]:
    """Return why the decision of one row cannot be done."""
    label, owner = found.label, found.item["owner"]
    inbox = bool(found.item.get("is_inbox_tag"))
    if inbox and owner is None:
        # Neither decision works: it must stay private, and no user keeps it.
        fix = "Give it an owner in Paperless, then remove this row"
        return [f"{label} is an inbox tag with no owner. {fix}"]
    if publish not in ("yes", "no"):
        return [f"{label}: publish must be yes or no"]
    if publish == "yes":
        return [f"{label} is an inbox tag, which must stay private"] if inbox else []
    if owner is None:
        return [f"{label} has no owner, so it cannot stay without a decision to publish"]
    # The policy tool shares each object of a superuser, except an inbox tag.
    if owner == target and not inbox:
        return [f"{target_name} already owns {label}, so it cannot stay private"]
    return []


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
    tags = {item.item["id"]: item.item for key, item in found.items() if key[0] == "tags"}
    problems = []
    for key, item in found.items():
        if key[0] != "tags" or decided.get(key) != "yes":
            continue
        for parent in ancestors(item.item, tags):
            above = (key[0], str(parent["id"]))
            if above not in published or parent.get("is_inbox_tag"):
                problems.append(
                    f"{item.label} is below {found[above].label}, which is not published"
                )
    return problems


# Letters that MariaDB takes as other letters, and that Unicode does not split.
LETTERS = str.maketrans({"ø": "o", "ł": "l", "đ": "d", "æ": "ae", "œ": "oe"})


def fold(name: str) -> str:
    """Return a name about as MariaDB compares it: no case, no accent and no last space.

    It does not know each rule of the collation. Paperless refuses the change for a pair
    that this misses.
    """
    letters = unicodedata.normalize("NFKD", name).casefold()
    kept = "".join(
        x for x in letters if not unicodedata.combining(x) and unicodedata.category(x) != "Cf"
    )
    return kept.translate(LETTERS).rstrip(" ")


def check_names(
    found: dict[Key, Found], published: set[Key], target: int, target_name: str
) -> list[str]:
    """Return each name that the run would give the target twice for one kind of object.

    Paperless lets one user own only one object of a kind with a name. Two objects that the
    target has already are no conflict, also when `fold` takes their names as one.
    """
    # For each name, whether an object with it changes owner.
    names: dict[tuple[str, str], bool] = {}
    problems = []
    for key in sorted(published):
        item = found[key].item
        folded = (key[0], fold(item["name"]))
        changes_owner = item["owner"] != target
        if folded in names and (changes_owner or names[folded]):
            kind = key[0].replace("_", " ")
            problems.append(f"{target_name} would own two {kind} with the name {item['name']!r}")
        names[folded] = changes_owner or names.get(folded, False)
    return problems


def ownerless_inbox(found: dict[Key, Found]) -> list[str]:
    """Name each tag that `apply` refuses until a person gives it an owner."""
    return [
        f"{item.label} is an inbox tag with no owner. Give it one in Paperless, and remove its row"
        for item in found.values()
        if item.item.get("is_inbox_tag") and item.item["owner"] is None
    ]


def warnings(
    rows: list[dict[str, str]], found: dict[Key, Found], superusers: dict[int, str]
) -> list[str]:
    """Name each object that the run leaves with a superuser and that no row publishes.

    The policy tool shares it, also an object of another superuser than the new owner.
    """
    yes = {(row["kind"], row["id"]) for row in rows if decision(row) == "yes"}
    return [
        f"warning: the superuser {superusers[item.item['owner']]} keeps {item.label}, "
        "and the policy tool shares it"
        for key, item in found.items()
        if key not in yes and item.item["owner"] in superusers and not item.item.get("is_inbox_tag")
    ]


def changes(rows: list[dict[str, str]], found: dict[Key, Found], target: int) -> list[Key]:
    """Return each object whose owner a checked worksheet changes."""
    keys = [(row["kind"], row["id"]) for row in rows if decision(row) == "yes"]
    return [key for key in keys if found[key].item["owner"] != target]
