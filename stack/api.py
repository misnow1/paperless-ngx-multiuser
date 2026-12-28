"""The calls to the Paperless REST API that the stack tests need."""

import base64
import json
import secrets
import urllib.parse
import urllib.request
from typing import Any

CONSUME = "/usr/src/paperless/consume"


def owner_workflow(name: str, path: str, owner: int, order: int) -> dict[str, Any]:
    """Return the workflow that the Ansible role of the deployment makes for a consume folder."""
    return {
        "name": f"Consume owner: {name}",
        "order": order,
        "enabled": True,
        # Trigger 1 is "Consumption Started", source 1 is the consume folder.
        "triggers": [{"type": 1, "sources": [1], "filter_path": path}],
        "actions": [{"type": 1, "assign_owner": owner}],
    }


def basic_auth(password: str) -> str:
    """Return the header value for the admin. The token endpoint allows only 5 calls a minute."""
    return "Basic " + base64.b64encode(f"admin:{password}".encode()).decode()


class Api:
    def __init__(self, url: str, password: str) -> None:
        self._url = url
        self._headers = {
            "Authorization": basic_auth(password),
            "Accept": "application/json; version=10",
            "Content-Type": "application/json",
        }

    def _call(self, path: str, body: dict[str, Any] | None = None) -> bytes:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self._url + path, data=data, headers=self._headers)
        with urllib.request.urlopen(request, timeout=60) as response:
            content: bytes = response.read()
        return content

    def add_user(self, name: str) -> int:
        user = {"username": name, "password": secrets.token_hex(16), "is_active": True}
        return int(json.loads(self._call("/api/users/", user))["id"])

    def add_owner_workflow(self, name: str, path: str, owner: int, order: int) -> None:
        self._call("/api/workflows/", owner_workflow(name, path, owner, order))

    def find_document(self, title: str) -> dict[str, Any] | None:
        query = urllib.parse.urlencode({"title__iexact": title})
        results = json.loads(self._call(f"/api/documents/?{query}"))["results"]
        return results[0] if results else None

    def failed_imports(self) -> list[dict[str, Any]]:
        query = urllib.parse.urlencode({"task_type": "consume_file", "status": "failure"})
        results: list[dict[str, Any]] = json.loads(self._call(f"/api/tasks/?{query}"))["results"]
        return results

    def download_original(self, document: int) -> bytes:
        return self._call(f"/api/documents/{document}/download/?original=true")
