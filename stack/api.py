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


def basic_auth(password: str, user: str = "admin") -> str:
    """Return the header value for a user. The token endpoint allows only 5 calls a minute."""
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


class Api:
    def __init__(self, url: str, password: str, user: str = "admin") -> None:
        self._url = url
        self._headers = {
            "Authorization": basic_auth(password, user),
            "Accept": "application/json; version=10",
            "Content-Type": "application/json",
        }

    def _call(
        self, path: str, body: dict[str, Any] | None = None, method: str | None = None
    ) -> bytes:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(
            self._url + path, data=data, headers=self._headers, method=method
        )
        with urllib.request.urlopen(request, timeout=60) as response:
            content: bytes = response.read()
        return content

    def add_user(self, name: str, password: str | None = None, **fields: Any) -> int:
        password = password or secrets.token_hex(16)
        user = {"username": name, "password": password, "is_active": True} | fields
        return int(json.loads(self._call("/api/users/", user))["id"])

    def add_group(self, name: str, permissions: list[str]) -> int:
        group = {"name": name, "permissions": permissions}
        return int(json.loads(self._call("/api/groups/", group))["id"])

    def groups(self) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = json.loads(self._call("/api/groups/?page_size=1000"))[
            "results"
        ]
        return results

    def users(self) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = json.loads(self._call("/api/users/?page_size=1000"))[
            "results"
        ]
        return results

    def new_token(self) -> str:
        """Return a new API token for the user of this client."""
        return str(json.loads(self._call("/api/profile/generate_auth_token/", {})))

    def add_object(self, kind: str, name: str, **fields: Any) -> int:
        """Make a tag, correspondent or document type. `kind` is its name in the API."""
        return int(json.loads(self._call(f"/api/{kind}/", {"name": name} | fields))["id"])

    def get_object(self, kind: str, identity: int) -> dict[str, Any]:
        content = self._call(f"/api/{kind}/{identity}/?full_perms=true")
        result: dict[str, Any] = json.loads(content)
        return result

    def change(self, kind: str, identity: int, **fields: Any) -> None:
        self._call(f"/api/{kind}/{identity}/", fields, method="PATCH")

    def save_ui_settings(self, settings: dict[str, Any]) -> None:
        self._call("/api/ui_settings/", {"settings": settings})

    def delete(self, path: str) -> None:
        self._call(path, method="DELETE")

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
