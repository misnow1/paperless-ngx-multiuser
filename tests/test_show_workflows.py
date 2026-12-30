"""Run the workflow printer as a user runs it, against the fake server of `test_policy`."""

import json
import subprocess
import sys
from typing import Any

import pytest

from tests.test_policy import (
    SCRIPT,
    TOKEN,
    WORKFLOW_LIST,
    Reply,
    Server,
    assert_cannot_run,
    page,
    serve,
    ui_settings_reply,
)

PRINTER = SCRIPT.with_name("show_workflows.py")
UI_SETTINGS = "/api/ui_settings/"
# Each kind of named object, its ID in these tests and its name.
NAMED = {
    "users": (1, "alice"),
    "groups": (2, "paperless-gpt"),
    "tags": (3, "Retitle"),
    "correspondents": (4, "Acme"),
    "document_types": (5, "Invoice"),
    "storage_paths": (6, "Archive"),
    "custom_fields": (7, "Amount"),
    "mail_rules": (8, "Scans"),
}


def list_path(kind: str) -> str:
    return f"/api/{kind}/?page_size=100000&page=1"


def serve_names(server: Server, *workflows: dict[str, Any]) -> None:
    """Make the server answer with a superuser token, one object of each kind and `workflows`."""
    server.replies[UI_SETTINGS] = ui_settings_reply()
    server.replies[WORKFLOW_LIST] = page(*workflows)
    for kind, (identity, name) in NAMED.items():
        key = "username" if kind == "users" else "name"
        server.replies[list_path(kind)] = page({"id": identity, key: name})


def run(url: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(PRINTER), *args],
        env={"PAPERLESS_URL": url, "PAPERLESS_TOKEN": TOKEN},
        capture_output=True,
        text=True,
        timeout=60,
    )


def workflow(
    trigger: dict[str, Any] | None = None,
    action: dict[str, Any] | None = None,
    actions: list[dict[str, Any]] | None = None,
    **fields: object,
) -> dict[str, Any]:
    """Return a workflow with one trigger and one action, each with only the given fields."""
    base = {"id": 9, "name": "Sort scans", "order": 1, "enabled": True}
    triggers = [{"id": 10, "type": 2, "sources": [], "is_insensitive": True} | (trigger or {})]
    actions = actions or [{"id": 11, "type": 1} | (action or {})]
    return base | {"triggers": triggers, "actions": actions} | fields


def show(*workflows: dict[str, Any]) -> str:
    """Print the workflows, and return the output of a run that succeeds."""
    with serve() as server:
        serve_names(server, *workflows)
        result = run(server.url)
    assert result.returncode == 0, result.stdout + result.stderr
    assert set(server.methods) == {"GET"}
    assert result.stderr == ""
    return result.stdout


def test_it_prints_a_workflow_with_names() -> None:
    action = {"assign_view_groups": [2], "assign_owner": 1, "assign_title": None}

    output = show(workflow(action=action))

    assert output == (
        "workflow 9 'Sort scans'\n"
        "  order: 1\n"
        "  enabled: true\n"
        "  trigger 10\n"
        "    type: 2 (Document Added)\n"
        "    sources: none\n"
        "    is_insensitive: true\n"
        "  action 11\n"
        "    type: 1 (Assignment)\n"
        "    assign_owner: 1 'alice'\n"
        "    assign_view_groups: 2 'paperless-gpt'\n"
    )


# Each field of Paperless 3.6.3 that holds an ID, or a list of IDs. This list is apart from the
# one in the printer, so a wrong kind there fails a test.
ONE_OF_A_TRIGGER = {
    "filter_mailrule": "mail_rules",
    "filter_has_correspondent": "correspondents",
    "filter_has_document_type": "document_types",
    "filter_has_storage_path": "storage_paths",
    "schedule_date_custom_field": "custom_fields",
}
MANY_OF_A_TRIGGER = {
    "filter_has_tags": "tags",
    "filter_has_all_tags": "tags",
    "filter_has_not_tags": "tags",
    "filter_has_any_correspondents": "correspondents",
    "filter_has_not_correspondents": "correspondents",
    "filter_has_any_document_types": "document_types",
    "filter_has_not_document_types": "document_types",
    "filter_has_any_storage_paths": "storage_paths",
    "filter_has_not_storage_paths": "storage_paths",
}
ONE_OF_AN_ACTION = {
    "assign_correspondent": "correspondents",
    "assign_document_type": "document_types",
    "assign_storage_path": "storage_paths",
    "assign_owner": "users",
}
MANY_OF_AN_ACTION = {
    "assign_tags": "tags",
    "assign_view_users": "users",
    "assign_view_groups": "groups",
    "assign_change_users": "users",
    "assign_change_groups": "groups",
    "assign_custom_fields": "custom_fields",
    "remove_tags": "tags",
    "remove_correspondents": "correspondents",
    "remove_document_types": "document_types",
    "remove_storage_paths": "storage_paths",
    "remove_custom_fields": "custom_fields",
    "remove_owners": "users",
    "remove_view_users": "users",
    "remove_view_groups": "groups",
    "remove_change_users": "users",
    "remove_change_groups": "groups",
}


def named(kind: str) -> str:
    identity, name = NAMED[kind]
    return f"{identity} {name!r}"


def test_each_field_with_an_id_shows_the_name() -> None:
    trigger: dict[str, object] = {f: NAMED[k][0] for f, k in ONE_OF_A_TRIGGER.items()}
    trigger |= {f: [NAMED[k][0]] for f, k in MANY_OF_A_TRIGGER.items()}
    action: dict[str, object] = {f: NAMED[k][0] for f, k in ONE_OF_AN_ACTION.items()}
    action |= {f: [NAMED[k][0]] for f, k in MANY_OF_AN_ACTION.items()}

    lines = show(workflow(trigger, action)).splitlines()

    fields = ONE_OF_A_TRIGGER | MANY_OF_A_TRIGGER | ONE_OF_AN_ACTION | MANY_OF_AN_ACTION
    for field, kind in fields.items():
        assert f"    {field}: {named(kind)}" in lines


def test_an_id_with_no_name_says_so() -> None:
    action = {"assign_owner": 99, "assign_view_groups": [2, 98]}

    output = show(workflow(action=action))

    assert "assign_owner: 99 (name unknown)\n" in output
    assert "assign_view_groups: 2 'paperless-gpt', 98 (name unknown)\n" in output


SECRET = "hunter2"
EMAIL = {
    "id": 12,
    "subject": SECRET,
    "body": SECRET,
    "to": f"{SECRET}@example.invalid",
    "include_document": False,
}
WEBHOOK = {
    "id": 13,
    "url": f"https://example.invalid/{SECRET}",
    "use_params": False,
    "as_json": True,
    "params": {SECRET: SECRET},
    "body": SECRET,
    "headers": {"Authorization": SECRET},
    "include_document": False,
}


def test_it_shows_that_a_secret_action_exists_and_no_secret() -> None:
    actions = [
        {"id": 20, "type": 3, "email": EMAIL},
        {"id": 21, "type": 4, "webhook": WEBHOOK},
        {"id": 22, "type": 5, "passwords": [SECRET]},
    ]

    output = show(workflow(actions=actions))

    assert SECRET not in output
    assert output.split("  action 20\n")[1] == (
        "    type: 3 (Email)\n"
        "    email: set\n"
        "      subject: set, not shown\n"
        "      body: set, not shown\n"
        "      to: set, not shown\n"
        "      include_document: false\n"
        "  action 21\n"
        "    type: 4 (Webhook)\n"
        "    webhook: set\n"
        "      url: set, not shown\n"
        "      use_params: false\n"
        "      as_json: true\n"
        "      params: set, not shown\n"
        "      body: set, not shown\n"
        "      headers: set, not shown\n"
        "      include_document: false\n"
        "  action 22\n"
        "    type: 5 (Password removal)\n"
        "    passwords: set, not shown\n"
    )


def query_lines(query: str) -> list[str]:
    """Return the lines below the query of a trigger."""
    lines = show(workflow({"filter_custom_field_query": query})).splitlines()
    start = lines.index(f"    filter_custom_field_query: {query!r}") + 1
    return [line for line in lines[start : lines.index("  action 11")] if line.startswith(" " * 6)]


def test_a_query_names_each_custom_field_id() -> None:
    query = ["or", [[7, "exists", True], ["NOT", [99, "exact", 1]], ["And", [[7, "gt", 2]]]]]

    assert query_lines(json.dumps(query)) == [
        "      custom field 7 'Amount'",
        "      custom field 99 (name unknown)",
    ]


@pytest.mark.parametrize(
    "query",
    [
        # Paperless also takes the name of a custom field.
        ["Amount", "exists", True],
        # The value of a condition is not a condition, so 7 here is not a custom field.
        ["Amount", "in", [7, 7, 7]],
    ],
)
def test_a_query_reads_no_id_from_a_name_or_a_value(query: list[object]) -> None:
    assert query_lines(json.dumps(query)) == []


@pytest.mark.parametrize(
    "query",
    ["not json", "[" * 100000, "{}", "[1]", '["and", 5]', '["xor", []]', '[true, "exists", 1]'],
)
def test_a_query_that_cannot_be_read_does_not_stop_the_script(query: str) -> None:
    assert query_lines(query) == ["      its custom fields are unknown"]


def test_each_assigned_custom_field_shows_its_name_and_value() -> None:
    values = {"7": "a\nb", "99": None}

    output = show(workflow(action={"assign_custom_fields_values": values}))

    assert (
        "    assign_custom_fields_values: set\n"
        "      7 'Amount': 'a\\nb'\n"
        "      99 (name unknown): no value\n"
    ) in output


def test_an_unknown_field_shows_its_name_and_not_its_value() -> None:
    new = {"new_field": SECRET}
    actions = [
        {"id": 20, "type": 3, "email": EMAIL | {"new_in_email": SECRET}},
        {"id": 21, "type": 4, "webhook": WEBHOOK | {"new_in_webhook": ""}} | {"other": [SECRET]},
    ]

    output = show(workflow(new, actions=actions) | {"a_b": SECRET, "a\nb": SECRET})

    assert SECRET not in output
    for line in (
        "  a_b: unknown field, value not shown",
        "  'a\\nb': unknown field, value not shown",
        "    new_field: unknown field, value not shown",
        "      new_in_email: unknown field, value not shown",
        "      new_in_webhook: unknown field, value not shown",
        "    other: unknown field, value not shown",
    ):
        assert line in output.splitlines()


def test_an_empty_field_is_left_out_unless_its_default_is_not_empty() -> None:
    trigger: dict[str, object] = {
        "is_insensitive": False,
        "filter_path": None,
        "match": "",
        "filter_has_tags": [],
    }
    trigger |= {"matching_algorithm": 0, "schedule_is_recurring": False}

    output = show(workflow(trigger, enabled=False, order=0))

    assert output.split("  action 11\n")[0] == (
        "workflow 9 'Sort scans'\n"
        "  order: 0\n"
        "  enabled: false\n"
        "  trigger 10\n"
        "    type: 2 (Document Added)\n"
        "    sources: none\n"
        "    is_insensitive: false\n"
    )


def test_a_value_cannot_add_a_line_and_a_new_choice_has_no_label() -> None:
    trigger = {"match": "a\u2028b", "type": 42, "sources": [4, 1]}

    lines = show(workflow(trigger)).splitlines()

    assert "    match: 'a\\u2028b'" in lines
    assert "    type: 42 (unknown)" in lines
    assert "    sources: 1 (Consume Folder), 4 (Web UI)" in lines


def test_no_workflow_is_said() -> None:
    assert show() == "no workflows\n"


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        (workflow(order="1"), "order"),
        (workflow(enabled=None), "enabled"),
        (workflow(triggers=SECRET), "triggers"),
        (workflow() | {"actions": [SECRET]}, "actions"),
        (workflow(actions=[{"type": 1}]), "actions"),
        (workflow({"is_insensitive": SECRET}), "is_insensitive"),
        (workflow({"filter_has_tags": [SECRET]}), "filter_has_tags"),
        (workflow(action={"assign_owner": SECRET}), "assign_owner"),
        (workflow(action={"assign_custom_fields_values": {SECRET: 1}}), "custom_fields_values"),
        (workflow(action={"webhook": SECRET}), "webhook"),
        (workflow(action={"webhook": WEBHOOK | {"use_params": SECRET}}), "use_params"),
    ],
)
def test_a_known_field_of_a_wrong_type_stops_the_script(bad: dict[str, Any], message: str) -> None:
    with serve() as server:
        serve_names(server, workflow(), bad)

        result = run(server.url)

    assert_cannot_run(result, "unexpected reply")
    assert message in result.stderr
    assert SECRET not in result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize("kind", NAMED)
def test_a_failed_read_of_names_prints_no_workflow(kind: str) -> None:
    with serve() as server:
        serve_names(server, workflow())
        server.replies[list_path(kind)] = (500, {}, b"broken")

        result = run(server.url)

    assert_cannot_run(result, "HTTP 500")
    assert result.stdout == ""


@pytest.mark.parametrize(
    "reply",
    [ui_settings_reply(superuser=False), (403, {}, b'{"detail": "no permission"}')],
)
def test_a_token_that_is_not_from_a_superuser_reads_nothing_else(reply: Reply) -> None:
    with serve() as server:
        serve_names(server, workflow())
        server.replies[UI_SETTINGS] = reply

        result = run(server.url)

    assert_cannot_run(result, "the token must be from a superuser")
    assert result.stdout == ""
    assert server.paths == [UI_SETTINGS]


def test_help_says_what_the_output_hides_and_leaves_out() -> None:
    result = run("http://127.0.0.1:9", "--help")

    assert result.returncode == 0, result.stderr
    text = " ".join(result.stdout.split())
    assert "It does not show a webhook URL, header, parameter or body" in text
    assert "An empty field is left out" in text


@pytest.mark.parametrize("empty", [{}, [], "", 0, False])
def test_an_empty_value_of_the_custom_fields_is_left_out(empty: object) -> None:
    output = show(workflow(action={"assign_custom_fields_values": empty}))

    assert "assign_custom_fields_values" not in output
