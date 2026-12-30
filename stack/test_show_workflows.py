"""Print the workflows of a throwaway Paperless stack."""

import json
import os
import secrets
import subprocess
import sys
from collections.abc import Iterator
from typing import Any

import pytest

from stack.api import Api
from stack.compose import ROOT
from stack.conftest import Stack

SCRIPT = ROOT / "policy" / "show_workflows.py"
SECRET = "hunter2"


class Printer:
    """Make the objects of one test, and run the printer as a user runs it."""

    def __init__(self, stack: Stack) -> None:
        self.stack = stack
        self.api = stack.api
        self.made: list[str] = []

    def run(self, token: str | None = None) -> subprocess.CompletedProcess[str]:
        env = {
            "PAPERLESS_URL": self.stack.project.url,
            "PAPERLESS_TOKEN": token or self.api.new_token(),
        }
        return subprocess.run(
            [sys.executable, str(SCRIPT)], env=env, capture_output=True, text=True, timeout=120
        )

    def output(self) -> str:
        """Return the output of a run that succeeds and knows each field."""
        result = self.run()
        assert result.returncode == 0, result.stdout + result.stderr
        assert result.stderr == ""
        # A Paperless upgrade that adds a field fails here.
        assert "unknown field" not in result.stdout, result.stdout
        return result.stdout

    def add(self, kind: str, **fields: Any) -> tuple[int, str]:
        name = f"printed-{secrets.token_hex(4)}"
        identity = self.api.add_object(kind, name, **fields)
        self.made.append(f"/api/{kind}/{identity}/")
        return identity, name

    def add_workflow(
        self, triggers: list[dict[str, Any]], actions: list[dict[str, Any]]
    ) -> list[str]:
        """Add a disabled workflow, and return the lines that the printer gives it."""
        name = f"printed-{secrets.token_hex(4)}"
        self.api.add_workflow(
            {
                "name": name,
                "order": 90,
                "enabled": False,
                "triggers": triggers,
                "actions": actions,
            }
        )
        identity = next(w["id"] for w in self.api.workflows() if w["name"] == name)
        self.made.append(f"/api/workflows/{identity}/")
        after = self.output().split(f"workflow {identity} {name!r}\n")[1]
        # The next workflow starts at the first line with no indent.
        lines: list[str] = []
        for line in after.splitlines():
            if not line.startswith(" "):
                break
            lines.append(line.strip())
        return lines

    def clean_up(self) -> None:
        # Newest first: a workflow goes before the objects that it uses.
        for path in reversed(self.made):
            self.api.delete(path)


@pytest.fixture
def printer(stack: Stack) -> Iterator[Printer]:
    instance = Printer(stack)
    try:
        yield instance
    finally:
        instance.clean_up()


def test_it_prints_each_workflow_of_the_stack_and_changes_nothing(
    printer: Printer, stack: Stack
) -> None:
    workflows = stack.api.workflows()
    group = next(g["id"] for g in stack.api.groups() if g["name"] == "paperless-gpt")
    tag = next(t["id"] for t in stack.api.objects("tags") if t["name"] == "Retitle")

    output = printer.output()

    for workflow in workflows:
        assert f"workflow {workflow['id']} {workflow['name']!r}\n" in output
    for name, identity in stack.users.items():
        assert f"assign_owner: {identity} {name!r}\n" in output
    assert f"assign_view_groups: {group} 'paperless-gpt'\n" in output
    assert f"filter_has_tags: {tag} 'Retitle'\n" in output
    assert stack.api.workflows() == workflows


def test_the_script_runs_by_its_path(printer: Printer, stack: Stack) -> None:
    env = {
        "PATH": os.environ["PATH"],
        "HOME": os.environ["HOME"],
        "PAPERLESS_URL": stack.project.url,
        "PAPERLESS_TOKEN": printer.api.new_token(),
    }

    result = subprocess.run([str(SCRIPT)], env=env, capture_output=True, text=True, timeout=300)

    assert result.returncode == 0, result.stderr
    assert "'Allow paperless-gpt'\n" in result.stdout


def test_it_names_each_kind_of_object(printer: Printer, stack: Stack) -> None:
    user = stack.users["alice"]
    group = next(g["id"] for g in stack.api.groups() if g["name"] == "paperless-gpt")
    tag, tag_name = printer.add("tags")
    correspondent, correspondent_name = printer.add("correspondents")
    kind, kind_name = printer.add("document_types")
    path, path_name = printer.add("storage_paths", path="{{ title }}")
    field, field_name = printer.add("custom_fields", data_type="string")
    # The API makes a mail account without a connection to the server.
    account, _ = printer.add(
        "mail_accounts",
        imap_server="imap.example.invalid",
        imap_port=993,
        username="nobody",
        password=SECRET,
    )
    rule, rule_name = printer.add("mail_rules", account=account)
    query = json.dumps(["AND", [["OR", [[field, "exists", True]]]]])

    lines = printer.add_workflow(
        [
            {"type": 1, "sources": [3], "filter_mailrule": rule},
            {
                "type": 4,
                "schedule_date_field": "custom_field",
                "schedule_date_custom_field": field,
                "filter_has_tags": [tag],
                "filter_has_correspondent": correspondent,
                "filter_has_document_type": kind,
                "filter_has_storage_path": path,
                "filter_custom_field_query": query,
            },
        ],
        [
            {
                "type": 1,
                "assign_owner": user,
                "assign_view_groups": [group],
                "assign_custom_fields": [field],
                "assign_custom_fields_values": {str(field): "seen"},
            }
        ],
    )

    for line in (
        f"filter_mailrule: {rule} {rule_name!r}",
        f"schedule_date_custom_field: {field} {field_name!r}",
        f"filter_has_tags: {tag} {tag_name!r}",
        f"filter_has_correspondent: {correspondent} {correspondent_name!r}",
        f"filter_has_document_type: {kind} {kind_name!r}",
        f"filter_has_storage_path: {path} {path_name!r}",
        f"custom field {field} {field_name!r}",
        f"assign_owner: {user} 'alice'",
        f"assign_view_groups: {group} 'paperless-gpt'",
        f"assign_custom_fields: {field} {field_name!r}",
        f"{field} {field_name!r}: 'seen'",
    ):
        assert line in lines


def test_it_shows_no_secret_of_an_action(printer: Printer) -> None:
    lines = printer.add_workflow(
        [{"type": 3, "sources": []}],
        [
            {
                "type": 3,
                "email": {"subject": SECRET, "body": SECRET, "to": f"{SECRET}@example.invalid"},
            },
            {
                "type": 4,
                "webhook": {
                    "url": f"https://example.invalid/{SECRET}",
                    "params": {SECRET: SECRET},
                    "headers": {"Authorization": SECRET},
                    "body": SECRET,
                    "use_params": True,
                },
            },
            {"type": 5, "passwords": [SECRET]},
        ],
    )

    assert not [line for line in lines if SECRET in line]
    for line in ("email: set", "webhook: set", "url: set, not shown", "passwords: set, not shown"):
        assert line in lines


def test_the_token_of_a_member_prints_no_workflow(printer: Printer, stack: Stack) -> None:
    name, password = f"member-{secrets.token_hex(4)}", secrets.token_hex(16)
    identity = stack.api.add_user(name, password)
    printer.made.append(f"/api/users/{identity}/")
    token = Api(stack.project.url, password, name).new_token()

    result = printer.run(token)

    assert result.returncode == 2, result.stderr
    assert result.stdout == ""
    assert "the token must be from a superuser" in result.stderr
