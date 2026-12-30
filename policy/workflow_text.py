"""Turn the workflows of the Paperless API into lines of text, with a name beside each ID.

The functions take plain values of the Paperless API and do no I/O. Each table maps the fields of
one level, as Paperless 3.6.3 gives them, to how they are shown.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from paperless_api import ToolError

# The kinds of named objects that a workflow uses: the API name, and the field with the name.
KINDS = {
    "users": "username",
    "groups": "name",
    "tags": "name",
    "correspondents": "name",
    "document_types": "name",
    "storage_paths": "name",
    "custom_fields": "name",
    "mail_rules": "name",
}
# The name of each ID, for each kind.
Names = dict[str, dict[int, str]]
# The value on the line of the field, and the lines below it.
Shown = tuple[str, list[str]]
Show = Callable[[Any, Names], Shown]

TRIGGER_TYPES = {
    1: "Consumption Started",
    2: "Document Added",
    3: "Document Updated",
    4: "Scheduled",
    5: "Manual",
}
SOURCES = {1: "Consume Folder", 2: "Api Upload", 3: "Mail Fetch", 4: "Web UI"}
MATCHING = {
    0: "None",
    1: "Any word",
    2: "All words",
    3: "Exact match",
    4: "Regular expression",
    5: "Fuzzy word",
}
ACTION_TYPES = {
    1: "Assignment",
    2: "Removal",
    3: "Email",
    4: "Webhook",
    5: "Password removal",
    6: "Move to trash",
    7: "Remote OCR",
    8: "Apply AI suggestions",
}


class BadValue(Exception):
    """A known field has a value of an unexpected type."""


@dataclass(frozen=True)
class Field:
    show: Show
    # False leaves the field out when its value is empty.
    always: bool = False


def expect(ok: bool) -> None:
    if not ok:
        raise BadValue


def boolean(value: Any, names: Names) -> Shown:
    expect(type(value) is bool)
    return ("true" if value else "false"), []


def number(value: Any, names: Names) -> Shown:
    expect(type(value) is int)
    return str(value), []


def text(value: Any, names: Names) -> Shown:
    # A user writes the text. repr keeps it on one line, with no control character.
    expect(type(value) is str)
    return repr(value), []


def texts(value: Any, names: Names) -> Shown:
    expect(type(value) is list)
    return ", ".join(text(item, names)[0] for item in value), []


def choice(labels: dict[int, str]) -> Show:
    def show(value: Any, names: Names) -> Shown:
        expect(type(value) is int)
        return f"{value} ({labels.get(value, 'unknown')})", []

    return show


def sources(value: Any, names: Names) -> Shown:
    expect(type(value) is list and all(type(item) is int for item in value))
    label = choice(SOURCES)
    return ", ".join(label(item, names)[0] for item in sorted(value)) or "none", []


def name_of(kind: str, identity: int, names: Names) -> str:
    name = names[kind].get(identity)
    return f"{identity} (name unknown)" if name is None else f"{identity} {name!r}"


def one(kind: str) -> Field:
    def show(value: Any, names: Names) -> Shown:
        expect(type(value) is int)
        return name_of(kind, value, names), []

    return Field(show)


def many(kind: str) -> Field:
    def show(value: Any, names: Names) -> Shown:
        expect(type(value) is list and all(type(item) is int for item in value))
        return ", ".join(name_of(kind, item, names) for item in value), []

    return Field(show)


def hidden(value: Any, names: Names) -> Shown:
    """Say that a value is there. It can be a secret, so it never shows."""
    return "set, not shown", []


def part(table: dict[str, Field]) -> Show:
    """Show the object below a field, such as the webhook of an action."""

    def show(value: Any, names: Names) -> Shown:
        expect(type(value) is dict)
        return "set", fields(value, table, names)

    return show


def query_ids(expression: object) -> list[int]:
    """Return the custom field IDs of a query, as the parser of Paperless reads it.

    A list of two is an operator and its arguments. A list of three is a condition, and its value
    can look like a condition, so this never reads it. Raise ValueError for any other shape.
    """
    match expression:
        case [str(operator), argument] if operator.lower() == "not":
            return query_ids(argument)
        case [str(operator), list(arguments)] if operator.lower() in ("and", "or"):
            return [identity for item in arguments for identity in query_ids(item)]
        case [str(), str(), _]:
            return []  # Paperless also takes the name of a custom field.
        case [int(identity), str(), _] if type(identity) is int:
            return [identity]
        case _:
            raise ValueError("not a custom field query")


def query(value: Any, names: Names) -> Shown:
    expect(type(value) is str)
    try:
        ids = dict.fromkeys(query_ids(json.loads(value)))
        below = [f"custom field {name_of('custom_fields', i, names)}" for i in ids]
    # A very deep query raises RecursionError. Paperless does not take such a query.
    except ValueError, RecursionError:
        below = ["its custom fields are unknown"]
    return repr(value), below


def custom_values(value: Any, names: Names) -> Shown:
    # Paperless stores any empty JSON value here, and an empty field is left out.
    if not value:
        return "", []
    # The keys of a JSON object are strings.
    expect(type(value) is dict and all(key.isdecimal() for key in value))
    below = [
        f"{name_of('custom_fields', int(key), names)}: {'no value' if item is None else repr(item)}"
        for key, item in value.items()
    ]
    return "set", below


# The order of a table is the order of the output.
EMAIL = {
    "subject": Field(hidden),
    "body": Field(hidden),
    "to": Field(hidden),
    "include_document": Field(boolean, always=True),
}
WEBHOOK = {
    "url": Field(hidden),
    "use_params": Field(boolean, always=True),
    "as_json": Field(boolean, always=True),
    "params": Field(hidden),
    "body": Field(hidden),
    "headers": Field(hidden),
    "include_document": Field(boolean, always=True),
}
TRIGGER = {
    "type": Field(choice(TRIGGER_TYPES), always=True),
    "sources": Field(sources, always=True),
    "filter_path": Field(text),
    "filter_filename": Field(text),
    "filter_mailrule": one("mail_rules"),
    "matching_algorithm": Field(choice(MATCHING)),
    "match": Field(text),
    "is_insensitive": Field(boolean, always=True),
    "filter_has_tags": many("tags"),
    "filter_has_all_tags": many("tags"),
    "filter_has_not_tags": many("tags"),
    "filter_has_correspondent": one("correspondents"),
    "filter_has_any_correspondents": many("correspondents"),
    "filter_has_not_correspondents": many("correspondents"),
    "filter_has_document_type": one("document_types"),
    "filter_has_any_document_types": many("document_types"),
    "filter_has_not_document_types": many("document_types"),
    "filter_has_storage_path": one("storage_paths"),
    "filter_has_any_storage_paths": many("storage_paths"),
    "filter_has_not_storage_paths": many("storage_paths"),
    "filter_custom_field_query": Field(query),
    "schedule_offset_days": Field(number),
    "schedule_is_recurring": Field(boolean),
    "schedule_recurring_interval_days": Field(number),
    "schedule_date_field": Field(text),
    "schedule_date_custom_field": one("custom_fields"),
}
ACTION = {
    "type": Field(choice(ACTION_TYPES), always=True),
    "assign_title": Field(text),
    "assign_tags": many("tags"),
    "assign_correspondent": one("correspondents"),
    "assign_document_type": one("document_types"),
    "assign_storage_path": one("storage_paths"),
    "assign_owner": one("users"),
    "assign_view_users": many("users"),
    "assign_view_groups": many("groups"),
    "assign_change_users": many("users"),
    "assign_change_groups": many("groups"),
    "assign_custom_fields": many("custom_fields"),
    "assign_custom_fields_values": Field(custom_values),
    "remove_all_tags": Field(boolean),
    "remove_tags": many("tags"),
    "remove_all_correspondents": Field(boolean),
    "remove_correspondents": many("correspondents"),
    "remove_all_document_types": Field(boolean),
    "remove_document_types": many("document_types"),
    "remove_all_storage_paths": Field(boolean),
    "remove_storage_paths": many("storage_paths"),
    "remove_all_custom_fields": Field(boolean),
    "remove_custom_fields": many("custom_fields"),
    "remove_all_owners": Field(boolean),
    "remove_owners": many("users"),
    "remove_all_permissions": Field(boolean),
    "remove_view_users": many("users"),
    "remove_view_groups": many("groups"),
    "remove_change_users": many("users"),
    "remove_change_groups": many("groups"),
    "ai_suggestion_fields": Field(texts),
    "ai_create_missing": Field(boolean),
    "ai_overwrite_existing": Field(boolean),
    "email": Field(part(EMAIL)),
    "webhook": Field(part(WEBHOOK)),
    "passwords": Field(hidden),
}
WORKFLOW = {"order": Field(number, always=True), "enabled": Field(boolean, always=True)}


def indent(lines: list[str]) -> list[str]:
    return [f"  {line}" for line in lines]


def unreadable(key: str) -> ToolError:
    # It names the field and shows no value, which can be a secret.
    return ToolError(f"unexpected reply from GET /api/workflows/: the field {key}")


def field_lines(key: str, field: Field, value: Any, names: Names) -> list[str]:
    if value is None and not field.always:
        return []
    try:
        inline, below = field.show(value, names)
    except BadValue:
        raise unreadable(key) from None
    return [f"{key}: {inline}", *indent(below)] if value or field.always else []


def fields(
    item: dict[str, Any],
    table: dict[str, Field],
    names: Names,
    elsewhere: tuple[str, ...] = ("id",),
) -> list[str]:
    """Return the lines of the fields of one level.

    `elsewhere` has the fields that another function shows. A field that is in neither place is
    new to the script, so only its name shows.
    """
    lines = []
    for key, field in table.items():
        lines += field_lines(key, field, item.get(key), names)
    for key in item:
        if key not in table and key not in elsewhere:
            name = key if key.isidentifier() else repr(key)
            lines.append(f"{name}: unknown field, value not shown")
    return lines


def entries(workflow: dict[str, Any], key: str) -> list[dict[str, Any]]:
    """Return the triggers or actions of a workflow."""
    found = workflow.get(key)
    if not isinstance(found, list) or not all(
        isinstance(entry, dict) and type(entry.get("id")) is int for entry in found
    ):
        raise unreadable(key)
    return found


def workflow_lines(workflow: dict[str, Any], names: Names) -> list[str]:
    lines = fields(workflow, WORKFLOW, names, ("id", "name", "triggers", "actions"))
    for key, table, word in (("triggers", TRIGGER, "trigger"), ("actions", ACTION, "action")):
        for entry in entries(workflow, key):
            lines += [f"{word} {entry['id']}", *indent(fields(entry, table, names))]
    return [f"workflow {workflow['id']} {workflow['name']!r}", *indent(lines)]
