"""Compare the two workflows of the policy tool, against the fake server of `test_policy`."""

from pathlib import Path
from typing import Any

import pytest

from tests.test_policy import (
    WORKFLOW_LIST,
    assert_cannot_run,
    page,
    run,
    serve,
    serve_objects,
    write_local,
)

SECRET = "hunter2"
GPT = {"id": 8, "name": "paperless-gpt", "permissions": []}


def gpt_workflow(**fields: object) -> dict[str, Any]:
    """Return `Allow paperless-gpt` as Paperless gives it."""
    trigger = {
        "id": 6,
        "type": 2,
        "sources": [],
        "filter_path": None,
        "matching_algorithm": 0,
        "match": "",
        "is_insensitive": True,
        "filter_has_tags": [],
        "schedule_offset_days": 0,
        "schedule_is_recurring": False,
        "schedule_recurring_interval_days": 1,
        "schedule_date_field": "added",
    }
    action: dict[str, Any] = {
        "id": 6,
        "type": 1,
        "assign_title": None,
        "assign_view_groups": [8],
        "assign_change_groups": [8],
        "assign_custom_fields_values": {},
        "webhook": None,
    }
    base = {"id": 6, "name": "Allow paperless-gpt", "order": 1, "enabled": True}
    return base | {"triggers": [trigger], "actions": [action]} | fields


def check(tmp_path: Path, *workflows: dict[str, Any]) -> tuple[int, list[str]]:
    with serve() as server:
        serve_objects(server)
        server.replies["/api/groups/?page=1"] = page(GPT)
        server.replies[WORKFLOW_LIST] = page(*workflows)
        result = run(write_local(tmp_path, b'members = []\nsuperusers = ["admin"]\n'), server.url)
    assert SECRET not in result.stdout + result.stderr
    assert result.returncode in (0, 1), result.stderr
    return result.returncode, [x for x in result.stdout.splitlines() if x.startswith("workflow ")]


def test_check_reports_a_missing_workflow(tmp_path: Path) -> None:
    _, lines = check(tmp_path)

    assert lines == [
        "workflow 'Allow paperless-gpt' is missing",
        "workflow 'Set Document Title on Update' is missing "
        "(blocked: no superuser owns a tag 'Retitle')",
    ]


def test_a_workflow_that_matches_has_no_report(tmp_path: Path) -> None:
    _, lines = check(tmp_path, gpt_workflow())

    assert not [x for x in lines if "paperless-gpt" in x]


def test_check_names_each_changed_field_and_no_value(tmp_path: Path) -> None:
    changed = gpt_workflow(order=2, enabled=False)
    changed["triggers"][0]["filter_path"] = "/consume/*"
    changed["actions"][0]["assign_view_groups"] = []
    changed["actions"].append({"id": 9, "type": 4, "webhook": {"url": SECRET}})

    _, lines = check(tmp_path, changed)

    assert lines[0] == (
        "workflow 'Allow paperless-gpt' differs in: order, enabled, triggers[0].filter_path, "
        "actions[0].assign_view_groups, actions[1] is extra"
    )


def test_a_name_in_another_case_is_blocked(tmp_path: Path) -> None:
    _, lines = check(tmp_path, gpt_workflow(name="Allow Paperless-GPT"))

    assert lines[0] == (
        "workflow 'Allow paperless-gpt' is missing "
        "(blocked: Paperless has 'Allow Paperless-GPT', so rename it)"
    )


@pytest.mark.parametrize(
    "bad",
    [
        gpt_workflow(triggers="none"),
        gpt_workflow(actions=[1]),
        gpt_workflow(actions=[{"assign_view_groups": "paperless-gpt"}]),
        gpt_workflow(enabled="yes"),
    ],
)
def test_a_bad_workflow_stops_the_tool(tmp_path: Path, bad: dict[str, Any]) -> None:
    with serve() as server:
        serve_objects(server)
        server.replies[WORKFLOW_LIST] = page(bad)

        result = run(write_local(tmp_path), server.url)

    assert_cannot_run(result, "unexpected reply")
