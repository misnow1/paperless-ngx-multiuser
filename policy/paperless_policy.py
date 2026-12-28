#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.14,<3.15"
# dependencies = []
# ///
"""Compare a running Paperless with the access policy, and add what is missing.

The tool only adds access. It never deletes an object, removes a grant or changes an owner.

It reads the URL and the token from PAPERLESS_URL and PAPERLESS_TOKEN.
"""

import argparse
import http.client
import json
import os
import sys
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

# The policy. Each codename is `<action>_<kind>`, as the Paperless API names a permission.
GROUP = "Family"
EDITED = ("tag", "correspondent", "documenttype")
VIEWED = ("document", "note", "savedview", "customfield", "storagepath", "group")
PERMISSIONS = frozenset(
    [f"{action}_{kind}" for kind in EDITED for action in ("view", "add", "change")]
    + [f"view_{kind}" for kind in VIEWED]
    # A member needs these three to save their own settings in the web interface.
    + [f"{action}_uisettings" for action in ("view", "add", "change")]
)

EXIT_CLEAN = 0
EXIT_DIFFERENCES = 1
EXIT_CANNOT_RUN = 2
TIMEOUT = 60
# The most characters of an error reply that a message shows.
BODY_LIMIT = 2000


class ToolError(Exception):
    """The tool cannot run. The message has no secret."""


def load_members(path: Path) -> list[str]:
    """Return the user names of the local file."""
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise ToolError(f"cannot read the local file {path}: {error.strerror}") from None
    except UnicodeDecodeError:
        raise ToolError(f"the local file {path} is not UTF-8") from None
    except tomllib.TOMLDecodeError as error:
        raise ToolError(f"the local file {path} is not TOML: {error}") from None
    members = data.get("members")
    if set(data) != {"members"} or not isinstance(members, list):
        raise ToolError(f"the local file {path} must have only a `members` list")
    if not all(isinstance(name, str) for name in members):
        raise ToolError(f"each member in the local file {path} must be a user name in quotes")
    return list(dict.fromkeys(members))


def read_url() -> str:
    url = os.environ.get("PAPERLESS_URL", "")
    if not url:
        raise ToolError("set PAPERLESS_URL to the address of Paperless")
    # No message shows the value, because a URL can have a password. http.client puts such a URL
    # in its error, so refuse a login here.
    try:
        parts = urllib.parse.urlsplit(url)
        _ = parts.port  # A port that is not a number raises ValueError.
        valid = (
            parts.scheme in ("http", "https") and bool(parts.hostname) and "@" not in parts.netloc
        )
    except ValueError:
        valid = False
    # urlsplit drops a line end, but the request would still have it.
    if not valid or " " in url or not url.isprintable():
        raise ToolError("PAPERLESS_URL must be an http or https URL, with no login and no space")
    return url.rstrip("/")


def read_token() -> str:
    token = os.environ.get("PAPERLESS_TOKEN", "")
    # http.client puts a bad header value in its error, so refuse it here and do not show it.
    if not token or not all("!" <= character <= "~" for character in token):
        raise ToolError(
            "set PAPERLESS_TOKEN to an API token, with no space, line end or other character"
        )
    return token


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib sends the token on to the new address, and turns a POST into a GET."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class Client:
    def __init__(self, url: str, token: str) -> None:
        self._url = url
        self._token = token
        self._opener = urllib.request.build_opener(NoRedirect)

    def call(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        """Send one request and return the decoded reply."""
        request = urllib.request.Request(
            self._url + path,
            data=None if body is None else json.dumps(body).encode(),
            method=method,
            headers={
                "Authorization": f"Token {self._token}",
                "Accept": "application/json; version=10",
                "Content-Type": "application/json",
            },
        )
        where = f"{method} {path}"
        try:
            with self._opener.open(request, timeout=TIMEOUT) as response:
                content = response.read()
        except urllib.error.HTTPError as error:
            raise ToolError(f"{where} failed: HTTP {error.code} {self._reply(error)}") from None
        except (OSError, http.client.HTTPException) as error:
            reason = error.reason if isinstance(error, urllib.error.URLError) else error
            raise ToolError(f"cannot reach Paperless: {where}: {reason}") from None
        try:
            return json.loads(content)
        except ValueError:
            raise ToolError(f"{where} did not return JSON") from None

    def _reply(self, error: urllib.error.HTTPError) -> str:
        """Return the body of an error reply, without the token."""
        try:
            body = error.read().decode(errors="replace")
        except OSError, http.client.HTTPException:
            return ""
        return body.replace(self._token, "***")[:BODY_LIMIT]

    def get_all(self, path: str, fields: dict[str, type]) -> list[dict[str, Any]]:
        """Return the objects of every page, each with `fields`.

        It builds each page address itself, because a proxy can make the `next` address wrong.
        """
        results: list[dict[str, Any]] = []
        page = 1
        while True:
            reply = self.call("GET", f"{path}?page={page}")
            if not has_fields(reply, {"results": list}) or "next" not in reply:
                raise ToolError(f"unexpected reply from GET {path}")
            if not all(has_fields(item, fields) for item in reply["results"]):
                raise ToolError(f"unexpected reply from GET {path}")
            results += reply["results"]
            if reply["next"] is None:
                return results
            page += 1


def has_fields(item: object, fields: dict[str, type]) -> bool:
    return isinstance(item, dict) and all(isinstance(item.get(k), t) for k, t in fields.items())


@dataclass(frozen=True)
class State:
    """What Paperless has now."""

    group: dict[str, Any] | None
    users: list[dict[str, Any]]


def read_state(client: Client) -> State:
    groups = client.get_all("/api/groups/", {"id": int, "name": str, "permissions": list})
    users = client.get_all("/api/users/", {"id": int, "username": str, "groups": list})
    return State(next((g for g in groups if g["name"] == GROUP), None), users)


@dataclass(frozen=True)
class Difference:
    """One way that Paperless differs from the policy, and what `apply` can do about it."""

    text: str
    # "group" creates the group, "permissions" adds to it and "member" adds `user` to it.
    # None means that only a person can change this.
    fix: Literal["group", "permissions", "member"] | None = None
    user: str | None = None
    # Why `apply` must not do the fix now.
    blocked: str | None = None


def compare(state: State, members: list[str]) -> list[Difference]:
    """Return each difference between the state and the policy. It changes nothing."""
    by_name = {user["username"]: user for user in state.users}
    group = state.group
    inside = [u["username"] for u in state.users if group and group["id"] in u["groups"]]
    permissions = set(group["permissions"]) if group else set()
    extra_permissions = sorted(permissions - PERMISSIONS)
    extra_members = sorted(set(inside) - set(members))
    return [
        *compare_group(group, permissions, extra_members),
        *compare_members(members, by_name, inside, extra_permissions),
        *(Difference(f"group {GROUP} has the extra permission {p}") for p in extra_permissions),
        *(Difference(f"group {GROUP} has the extra member {m}") for m in extra_members),
    ]


def compare_group(
    group: dict[str, Any] | None, permissions: set[str], extra_members: list[str]
) -> list[Difference]:
    if group is None:
        return [Difference(f"group {GROUP} is missing", "group")]
    missing = sorted(PERMISSIONS - permissions)
    if not missing:
        return []
    # A new permission of the group also reaches a member that the policy does not list.
    blocked = "the group has an extra member" if extra_members else None
    text = f"group {GROUP} lacks {', '.join(missing)}"
    return [Difference(text, "permissions", blocked=blocked)]


def compare_members(
    members: list[str],
    by_name: dict[str, dict[str, Any]],
    inside: list[str],
    extra_permissions: list[str],
) -> list[Difference]:
    # A new member also gets each permission that the policy does not list.
    blocked = "the group has an extra permission" if extra_permissions else None
    differences = []
    for name in members:
        if name not in by_name:
            differences.append(Difference(f"user {name} is listed but not in Paperless"))
        elif name not in inside:
            text = f"user {name} is not in {GROUP}"
            differences.append(Difference(text, "member", name, blocked))
    return differences


def apply_fix(client: Client, state: State, difference: Difference) -> str:
    """Add what one difference lacks, and say what it did.

    A PATCH replaces a whole list, so it sends the current list with the new entries.
    """
    if difference.fix == "group":
        body = {"name": GROUP, "permissions": sorted(PERMISSIONS)}
        client.call("POST", "/api/groups/", body)
        return f"created group {GROUP}"
    assert state.group is not None
    if difference.fix == "permissions":
        permissions = sorted(PERMISSIONS | set(state.group["permissions"]))
        client.call("PATCH", f"/api/groups/{state.group['id']}/", {"permissions": permissions})
        return f"added the missing permissions to group {GROUP}"
    user = next(u for u in state.users if u["username"] == difference.user)
    groups = [*user["groups"], state.group["id"]]
    client.call("PATCH", f"/api/users/{user['id']}/", {"groups": groups})
    return f"added user {difference.user} to {GROUP}"


def apply(client: Client, members: list[str]) -> list[Difference]:
    """Do each fix that is not blocked, and return the differences that are left.

    It reads the state again before each fix, so the lists and the blocks are current.
    """
    tried: set[tuple[str, str | None]] = set()
    while True:
        state = read_state(client)
        differences = compare(state, members)
        ready = [d for d in differences if d.fix and not d.blocked and (d.fix, d.user) not in tried]
        if not ready:
            return differences
        first = ready[0]
        assert first.fix is not None
        tried.add((first.fix, first.user))
        print(f"done: {apply_fix(client, state, first)}", flush=True)


def report(differences: list[Difference]) -> int:
    for difference in differences:
        blocked = f" (blocked: {difference.blocked})" if difference.blocked else ""
        print(f"{difference.text}{blocked}")
    return EXIT_DIFFERENCES if differences else EXIT_CLEAN


def run(command: str, local: Path) -> int:
    members = load_members(local)
    client = Client(read_url(), read_token())
    if command == "apply":
        differences = apply(client, members)
    else:
        differences = compare(read_state(client), members)
    if not differences:
        print("no differences")
    return report(differences)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Check or apply the access policy of Paperless.")
    parser.add_argument(
        "command",
        nargs="?",
        default="check",
        choices=("check", "apply"),
        help="check (the default) changes nothing, apply adds what is missing",
    )
    parser.add_argument(
        "--local",
        type=Path,
        default=Path(__file__).resolve().parent / "local.toml",
        help="the file that names the members (default: local.toml beside this script)",
    )
    args = parser.parse_args(argv)
    try:
        return run(args.command, args.local)
    except ToolError as error:
        print(f"error: {error}", file=sys.stderr)
    except Exception as error:
        # The message of an unexpected exception can hold a secret, so show only its type.
        print(f"error: unexpected {type(error).__name__}", file=sys.stderr)
    return EXIT_CANNOT_RUN


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
