"""The two hand-made workflows of the access policy: compare them, and make their requests.

The functions take plain values of the Paperless API and do no I/O. A policy entry names each
group and tag, and Paperless gives their IDs.
"""

from typing import Any

# The group that the workflow `Allow paperless-gpt` gives each new document to.
GPT_GROUP = "paperless-gpt"
GPT_WORKFLOW = "Allow paperless-gpt"
# The tag that makes Paperless write a new title.
TITLE_TAG = "Retitle"
# The fields of the policy that hold names, and where Paperless has their IDs.
GROUP_FIELDS = ("assign_view_groups", "assign_change_groups")
TAG_FIELDS = ("filter_has_tags",)
PARTS = ("triggers", "actions")


def trigger(kind: int, **fields: Any) -> dict[str, Any]:
    """Return a trigger. `sources` is explicit, because its Paperless default is not empty."""
    defaults = {
        "sources": [],
        "is_insensitive": True,
        "schedule_recurring_interval_days": 1,
        "schedule_date_field": "added",
    }
    return {"type": kind} | defaults | fields


# A field that an entry does not have must be empty in Paperless.
WORKFLOWS: tuple[dict[str, Any], ...] = (
    {
        "name": GPT_WORKFLOW,
        "order": 1,
        "enabled": True,
        # Trigger 2 is "Document Added". Action 1 is "Assignment".
        "triggers": [trigger(2)],
        "actions": [
            {"type": 1, "assign_view_groups": [GPT_GROUP], "assign_change_groups": [GPT_GROUP]}
        ],
    },
    {
        "name": "Set Document Title on Update",
        "order": 15,
        "enabled": True,
        # Trigger 3 is "Document Updated".
        "triggers": [trigger(3, filter_has_tags=[TITLE_TAG])],
        "actions": [
            {
                "type": 1,
                "assign_title": "{{ created_year }}{{ created_month }}{{ created_day }} "
                "{{ correspondent }} {{ document_type }}",
            }
        ],
    },
)


def is_workflow(item: dict[str, Any]) -> bool:
    """Say whether a reply has each value that the comparison reads."""
    types = {"id": int, "name": str, "order": int, "enabled": bool, "triggers": list}
    types["actions"] = list
    if not all(isinstance(item.get(key), kind) for key, kind in types.items()):
        return False
    entries = [entry for part in PARTS for entry in item[part]]
    return all(
        isinstance(entry, dict)
        and all(is_ids(entry.get(key, [])) for key in (*GROUP_FIELDS, *TAG_FIELDS))
        for entry in entries
    )


def is_ids(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, int) for item in value)


def changed_fields(
    expected: dict[str, Any], live: dict[str, Any], names: dict[str, dict[int, str]]
) -> list[str]:
    """Return the name of each field that differs. It never returns a value, which can be secret.

    `names` gives the name of each ID, for each field that holds names.
    """
    found = [key for key in ("order", "enabled") if live[key] != expected[key]]
    for part in PARTS:
        wanted, got = expected[part], live[part]
        for index in range(max(len(wanted), len(got))):
            where = f"{part}[{index}]"
            if index >= len(got):
                found.append(f"{where} is missing")
            elif index >= len(wanted):
                found.append(f"{where} is extra")
            else:
                keys = sorted((set(wanted[index]) | set(got[index])) - {"id"})
                found += [
                    f"{where}.{key}"
                    for key in keys
                    if not is_same(key, wanted[index], got[index], names)
                ]
    return found


def is_same(
    key: str, wanted: dict[str, Any], got: dict[str, Any], names: dict[str, dict[int, str]]
) -> bool:
    value = got.get(key)
    if key not in wanted:
        return value in (None, False, "", [], {})
    if key in names:
        # A sorted list, so a second tag with the same name is a difference.
        return sorted(names[key].get(i, "") for i in value or []) == sorted(wanted[key])
    return bool(value == wanted[key])


def resolve(
    expected: dict[str, Any],
    live: dict[str, Any] | None,
    groups: list[dict[str, Any]],
    tags: list[dict[str, Any]],
    superusers: set[int],
) -> tuple[dict[str, Any] | None, str | None]:
    """Return the request body of a workflow, or why it cannot be made.

    The body has no ID of a trigger or action. Paperless then makes new ones and deletes the old
    ones, which also resets each field that the policy does not have.
    """
    ids: dict[str, int] = {}
    used = [entry for part in PARTS for entry in expected[part]]
    if any(GPT_GROUP in entry.get(key, []) for entry in used for key in GROUP_FIELDS):
        group = next((g["id"] for g in groups if g["name"] == GPT_GROUP), None)
        if group is None:
            return None, f"group {GPT_GROUP} is missing"
        ids[GPT_GROUP] = group
    if any(TITLE_TAG in entry.get(key, []) for entry in used for key in TAG_FIELDS):
        tag, reason = choose_tag(live, tags, superusers)
        if tag is None:
            return None, reason
        ids[TITLE_TAG] = tag
    parts = {part: [with_ids(entry, ids) for entry in expected[part]] for part in PARTS}
    return expected | parts, None


def with_ids(entry: dict[str, Any], ids: dict[str, int]) -> dict[str, Any]:
    named = (*GROUP_FIELDS, *TAG_FIELDS)
    return {k: [ids[name] for name in v] if k in named else v for k, v in entry.items()}


def choose_tag(
    live: dict[str, Any] | None, tags: list[dict[str, Any]], superusers: set[int]
) -> tuple[int | None, str | None]:
    """Return the tag of the title workflow: the one that it uses, or the one of a superuser.

    A member can make a tag with the same name, so a new filter takes only the tag of a superuser.
    """
    filtered = {
        identity
        for entry in (live or {}).get("triggers", [])
        for identity in entry.get("filter_has_tags", [])
    }
    named = [tag for tag in tags if tag["name"] == TITLE_TAG]
    used = [tag["id"] for tag in named if tag["id"] in filtered]
    if len(used) > 1:
        return None, f"the workflow uses more than one tag {TITLE_TAG!r}"
    if used:
        return used[0], None
    owned = [tag["id"] for tag in named if tag["owner"] in superusers]
    if not owned:
        return None, f"no superuser owns a tag {TITLE_TAG!r}"
    if len(owned) > 1:
        return None, f"superusers own more than one tag {TITLE_TAG!r}"
    return owned[0], None
