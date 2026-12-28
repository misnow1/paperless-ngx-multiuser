"""Run the policy tool as a user runs it. These cases need no Paperless."""

import json
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "policy" / "paperless_policy.py"
# Not a real token. A value that looks random fails the secret scan.
TOKEN = "x" * 40
# Nothing listens here. A test of bad input must not reach a server.
NOWHERE = "http://127.0.0.1:9"


def write_local(folder: Path, content: bytes = b'members = ["alice"]\n') -> Path:
    path = folder / "local.toml"
    path.write_bytes(content)
    return path


def run(
    local: Path, url: str | None = NOWHERE, token: str | None = TOKEN, command: str = "check"
) -> subprocess.CompletedProcess[str]:
    """Run the tool with an environment that has only what the test gives it."""
    env = {}
    if url is not None:
        env["PAPERLESS_URL"] = url
    if token is not None:
        env["PAPERLESS_TOKEN"] = token
    return subprocess.run(
        [sys.executable, str(SCRIPT), command, "--local", str(local)],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def assert_cannot_run(result: subprocess.CompletedProcess[str], message: str) -> None:
    assert result.returncode == 2, result.stderr
    assert message in result.stderr
    assert "Traceback" not in result.stderr
    assert TOKEN not in result.stdout + result.stderr


@pytest.mark.parametrize("variable", ["PAPERLESS_URL", "PAPERLESS_TOKEN"])
def test_a_missing_variable_is_named(tmp_path: Path, variable: str) -> None:
    local = write_local(tmp_path)
    url = None if variable == "PAPERLESS_URL" else NOWHERE
    token = None if variable == "PAPERLESS_TOKEN" else TOKEN

    assert_cannot_run(run(local, url, token), variable)


@pytest.mark.parametrize(
    "url",
    [
        "http://[bad",
        "ftp://example.invalid",
        "paperless:8000",
        "http://127.0.0.1:port",
        f"{NOWHERE}\n",
        "http://127.0.0.1:9/a path",
    ],
)
def test_a_bad_url_is_refused(tmp_path: Path, url: str) -> None:
    assert_cannot_run(run(write_local(tmp_path), url), "PAPERLESS_URL")


@pytest.mark.parametrize(
    "url",
    [
        "https://user:hunter2@example.invalid",
        "http://user:hunter2@127.0.0.1:9",
        "http://hunter2@127.0.0.1:9",
    ],
)
def test_a_url_with_a_login_is_refused_and_not_shown(tmp_path: Path, url: str) -> None:
    result = run(write_local(tmp_path), url)

    assert_cannot_run(result, "PAPERLESS_URL")
    assert "hunter2" not in result.stdout + result.stderr


@pytest.mark.parametrize("token", [f"{TOKEN}\r", f"{TOKEN}\n", f" {TOKEN}", f"{TOKEN}é", ""])
def test_a_malformed_token_is_refused_and_not_shown(tmp_path: Path, token: str) -> None:
    assert_cannot_run(run(write_local(tmp_path), token=token), "PAPERLESS_TOKEN")


@pytest.mark.parametrize(
    "content",
    [
        b"members = [",
        b"",
        b'members = ["alice"]\nsuperusers = []\n',
        b'members = "alice"\n',
        b"members = [1]\n",
        b'members = ["Ren\xe9"]\n',
    ],
)
def test_a_bad_local_file_is_refused(tmp_path: Path, content: bytes) -> None:
    local = write_local(tmp_path, content)

    assert_cannot_run(run(local), str(local))


def test_a_missing_local_file_is_refused(tmp_path: Path) -> None:
    local = tmp_path / "local.toml"

    assert_cannot_run(run(local), str(local))


def test_a_server_that_does_not_answer_is_reported(tmp_path: Path) -> None:
    assert_cannot_run(run(write_local(tmp_path)), "cannot reach Paperless")


Reply = tuple[int, dict[str, str], bytes]


@dataclass
class Server:
    """A loopback server that stands in for Paperless. `replies` maps a path to its reply."""

    url: str = ""
    replies: dict[str, Reply] = field(default_factory=dict)
    paths: list[str] = field(default_factory=list)
    tokens: list[str | None] = field(default_factory=list)


@contextmanager
def serve() -> Iterator[Server]:
    server = Server()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            server.paths.append(self.path)
            server.tokens.append(self.headers.get("Authorization"))
            status, headers, body = server.replies.get(self.path, (404, {}, b"not found"))
            self.send_response(status)
            for name, value in ({"Content-Length": str(len(body))} | headers).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    server.url = f"http://127.0.0.1:{httpd.server_port}"
    try:
        yield server
    finally:
        httpd.shutdown()
        httpd.server_close()


def page(*results: dict[str, object], following: str | None = None) -> Reply:
    """Return one page of a list, in the shape that Paperless gives it."""
    body = {"count": len(results), "next": following, "previous": None, "results": results}
    return 200, {"Content-Type": "application/json"}, json.dumps(body).encode()


def test_it_does_not_follow_a_redirect(tmp_path: Path) -> None:
    with serve() as server, serve() as other:
        target = f"{other.url}/api/groups/?page=1"
        server.replies["/api/groups/?page=1"] = (302, {"Location": target}, b"")

        result = run(write_local(tmp_path), server.url)

    assert_cannot_run(result, "HTTP 302")
    assert other.paths == []


def test_it_reads_every_page_without_the_next_address(tmp_path: Path) -> None:
    alice = {"id": 3, "username": "alice", "groups": []}
    with serve() as server:
        server.replies["/api/groups/?page=1"] = page(following="http://wrong.invalid/?page=2")
        server.replies["/api/groups/?page=2"] = page()
        server.replies["/api/users/?page=1"] = page(following="http://wrong.invalid/?page=2")
        server.replies["/api/users/?page=2"] = page(alice)

        result = run(write_local(tmp_path), server.url)

    assert result.returncode == 1, result.stderr
    assert "user alice is not in Family" in result.stdout
    assert set(server.tokens) == {f"Token {TOKEN}"}


@pytest.mark.parametrize(
    ("reply", "message"),
    [
        ((500, {}, f"broken for {TOKEN}".encode()), "HTTP 500"),
        ((200, {"Content-Type": "text/html"}, b"<html>Sign in</html>"), "did not return JSON"),
        ((200, {"Content-Length": "100"}, b'{"next"'), "cannot reach Paperless"),
        ((200, {}, b'{"detail": "no list"}'), "unexpected reply"),
    ],
)
def test_a_bad_reply_stops_the_tool(tmp_path: Path, reply: Reply, message: str) -> None:
    with serve() as server:
        server.replies["/api/groups/?page=1"] = reply

        result = run(write_local(tmp_path), server.url)

    assert_cannot_run(result, message)
