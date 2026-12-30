"""What each policy script needs to reach Paperless and to report a failure.

A script reads the URL and the token from PAPERLESS_URL and PAPERLESS_TOKEN. The token must be
from a superuser.
"""

import http.client
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

EXIT_CANNOT_RUN = 2
TIMEOUT = 60
# One request for all objects of a list. The order of pages is not stable for equal names.
ONE_PAGE = "page_size=100000&"
# The most characters of an error reply that a message shows.
BODY_LIMIT = 2000


class ToolError(Exception):
    """The tool cannot run. The message has no secret."""


class HttpError(ToolError):
    """Paperless refused a request. `status` is the HTTP status."""

    def __init__(self, message: str, status: int) -> None:
        super().__init__(message)
        self.status = status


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

    def call(
        self, method: str, path: str, body: dict[str, Any] | None = None, timeout: int = TIMEOUT
    ) -> Any:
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
            with self._opener.open(request, timeout=timeout) as response:
                content = response.read()
        except urllib.error.HTTPError as error:
            message = f"{where} failed: HTTP {error.code} {self._reply(error)}"
            raise HttpError(message, error.code) from None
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

    def get_all(
        self, path: str, fields: dict[str, type], query: str = "", timeout: int = TIMEOUT
    ) -> list[dict[str, Any]]:
        """Return the objects of every page, each with `fields`.

        It builds each page address itself, because a proxy can make the `next` address wrong.
        """
        results: list[dict[str, Any]] = []
        page = 1
        while True:
            reply = self.call("GET", f"{path}?{query}page={page}", timeout=timeout)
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


def require_superuser(client: Client) -> None:
    """Stop unless the token is from a superuser.

    Paperless shows any other user only some objects, so a result could be incomplete with no error.
    """
    message = "the token must be from a superuser"
    try:
        reply = client.call("GET", "/api/ui_settings/")
    except HttpError as error:
        # A user without view_uisettings cannot even ask.
        if error.status == 403:
            raise ToolError(f"{message}: {error}") from None
        raise
    if not has_fields(reply, {"user": dict}):
        raise ToolError("unexpected reply from GET /api/ui_settings/")
    if reply["user"].get("is_superuser") is not True:
        raise ToolError(message)


def guard(action: Callable[[], int]) -> int:
    """Run a script, and print why it cannot run."""
    try:
        return action()
    except ToolError as error:
        print(f"error: {error}", file=sys.stderr)
    except Exception as error:
        # The message of an unexpected exception can hold a secret, so show only its type.
        print(f"error: unexpected {type(error).__name__}", file=sys.stderr)
    return EXIT_CANNOT_RUN
