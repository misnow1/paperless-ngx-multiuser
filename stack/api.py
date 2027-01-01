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


def hand_made_workflows(group: int, tag: int) -> list[dict[str, Any]]:
    """Return the two workflows that were set up by hand, as the policy must keep them.

    This is apart from the tool, so a change there fails a test.
    """
    title = (
        "{{ created_year }}{{ created_month }}{{ created_day }} {{ correspondent }} "
        "{{ document_type }}"
    )
    grant = {"type": 1, "assign_view_groups": [group], "assign_change_groups": [group]}
    return [
        {
            "name": "Allow paperless-gpt",
            "order": 1,
            "enabled": True,
            "triggers": [{"type": 2, "sources": []}],
            "actions": [grant],
        },
        {
            "name": "Set Document Title on Update",
            "order": 15,
            "enabled": True,
            "triggers": [{"type": 3, "sources": [], "filter_has_tags": [tag]}],
            "actions": [{"type": 1, "assign_title": title}],
        },
    ]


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
        return self._send(path, data, self._headers, method)

    def _send(
        self, path: str, data: bytes | None, headers: dict[str, str], method: str | None = None
    ) -> bytes:
        request = urllib.request.Request(
            self._url + path, data=data, headers=headers, method=method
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

    def workflows(self) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = json.loads(self._call("/api/workflows/?page_size=1000"))[
            "results"
        ]
        return results

    def add_workflow(self, workflow: dict[str, Any]) -> None:
        self._call("/api/workflows/", workflow)

    def documents_of(self, owner: int) -> list[int]:
        content = self._call(f"/api/documents/?owner__id={owner}&fields=id&page_size=1000")
        return [document["id"] for document in json.loads(content)["results"]]

    def new_token(self) -> str:
        """Return a new API token for the user of this client."""
        return str(json.loads(self._call("/api/profile/generate_auth_token/", {})))

    def add_object(self, kind: str, name: str, **fields: Any) -> int:
        """Make a named object, such as a tag or a mail rule. `kind` is its API name."""
        return int(json.loads(self._call(f"/api/{kind}/", {"name": name} | fields))["id"])

    def add_share_link(self, document: int) -> int:
        return int(json.loads(self._call("/api/share_links/", {"document": document}))["id"])

    def add_share_link_bundle(self, documents: list[int]) -> int:
        body = {"document_ids": documents}
        return int(json.loads(self._call("/api/share_link_bundles/", body))["id"])

    def objects(self, kind: str) -> list[dict[str, Any]]:
        content = self._call(f"/api/{kind}/?page_size=1000")
        results: list[dict[str, Any]] = json.loads(content)["results"]
        return results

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

    def upload(self, filename: str, title: str, content: bytes) -> None:
        """Upload a file as the web interface does. Paperless imports it later."""
        boundary = secrets.token_hex(16)
        head = (
            f'--{boundary}\r\nContent-Disposition: form-data; name="title"\r\n\r\n{title}\r\n'
            f'--{boundary}\r\nContent-Disposition: form-data; name="document"; '
            f'filename="{filename}"\r\nContent-Type: application/pdf\r\n\r\n'
        )
        data = head.encode() + content + f"\r\n--{boundary}--\r\n".encode()
        content_type = f"multipart/form-data; boundary={boundary}"
        headers = self._headers | {"Content-Type": content_type}
        self._send("/api/documents/post_document/", data, headers)

    def add_version(self, document: int, filename: str, content: bytes) -> None:
        """Upload a new version of a document. Paperless adds it later."""
        boundary = secrets.token_hex(16)
        head = (
            f'--{boundary}\r\nContent-Disposition: form-data; name="document"; '
            f'filename="{filename}"\r\nContent-Type: application/pdf\r\n\r\n'
        )
        data = head.encode() + content + f"\r\n--{boundary}--\r\n".encode()
        content_type = f"multipart/form-data; boundary={boundary}"
        headers = self._headers | {"Content-Type": content_type}
        self._send(f"/api/documents/{document}/update_version/", data, headers)

    def add_note(self, document: int, text: str) -> list[dict[str, Any]]:
        """Add a note, and return all notes of the document."""
        content = self._call(f"/api/documents/{document}/notes/", {"note": text})
        notes: list[dict[str, Any]] = json.loads(content)
        return notes

    def trash(self) -> list[int]:
        """Return the ID of each document in the trash that the user can see."""
        results = json.loads(self._call("/api/trash/?page_size=1000"))["results"]
        return [document["id"] for document in results]

    def empty_trash(self, documents: list[int]) -> None:
        self._call("/api/trash/", {"action": "empty", "documents": documents})

    def download_original(self, document: int) -> bytes:
        return self._call(f"/api/documents/{document}/download/?original=true")
