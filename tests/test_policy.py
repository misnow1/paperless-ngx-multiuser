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
        b'members = ["alice"]\nother = []\n',
        b'members = ["alice"]\nsuperusers = "admin"\n',
        b'members = ["alice"]\npaperless_gpt_members = [1]\n',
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

UI_SETTINGS = "/api/ui_settings/"
QUERY = "?full_perms=true&page_size=100000&page=1"
OBJECT_LISTS = tuple(
    f"/api/{name}/{QUERY}" for name in ("tags", "correspondents", "document_types")
)

UNOWNED = "/api/documents/?owner__isnull=true&fields=id,title,owner&page_size=100000&page=1"
TRASH = "/api/trash/?page_size=100000&page=1"
WORKFLOW_LIST = "/api/workflows/?page_size=100000&page=1"


@dataclass
class Server:
    """A loopback server that stands in for Paperless. `replies` maps a path to its reply."""

    url: str = ""
    replies: dict[str, Reply] = field(default_factory=dict)
    paths: list[str] = field(default_factory=list)
    tokens: list[str | None] = field(default_factory=list)
    methods: list[str] = field(default_factory=list)
    bodies: list[object] = field(default_factory=list)
    # Replies that a path gives one time each, before its reply in `replies`.
    queued: dict[str, list[Reply]] = field(default_factory=dict)


@contextmanager
def serve() -> Iterator[Server]:
    server = Server()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            server.methods.append(self.command)
            server.paths.append(self.path)
            server.tokens.append(self.headers.get("Authorization"))
            if length := int(self.headers.get("Content-Length") or 0):
                server.bodies.append(json.loads(self.rfile.read(length)))
            queued = server.queued.get(self.path)
            reply = queued.pop(0) if queued else server.replies.get(self.path)
            status, headers, body = reply or (404, {}, b"not found")
            self.send_response(status)
            for name, value in ({"Content-Length": str(len(body))} | headers).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        # Record a write too, so a test can show that a script only reads.
        do_POST = do_PUT = do_PATCH = do_DELETE = do_GET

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


def ui_settings_reply(superuser: bool = True) -> Reply:
    """Return the reply that says who the token belongs to."""
    body = {"user": {"id": 1, "username": "admin", "is_superuser": superuser}}
    return 200, {"Content-Type": "application/json"}, json.dumps(body).encode()


def serve_lists(server: Server) -> None:
    """Make the server answer as a Paperless with a superuser token and empty lists."""
    server.replies[UI_SETTINGS] = ui_settings_reply()
    access = (UNOWNED, TRASH, WORKFLOW_LIST)
    for path in ("/api/groups/?page=1", "/api/users/?page=1", *access, *OBJECT_LISTS):
        server.replies[path] = page()


@pytest.mark.parametrize(
    "reply",
    [ui_settings_reply(superuser=False), (403, {}, b'{"detail": "no permission"}')],
)
def test_a_token_that_is_not_from_a_superuser_is_refused(tmp_path: Path, reply: Reply) -> None:
    with serve() as server:
        serve_lists(server)
        server.replies[UI_SETTINGS] = reply

        result = run(write_local(tmp_path), server.url)

    assert_cannot_run(result, "the token must be from a superuser")
    assert server.paths == [UI_SETTINGS]


def test_a_refusal_shows_what_the_server_said(tmp_path: Path) -> None:
    # A proxy in front of Paperless can also answer 403, with a good token.
    with serve() as server:
        server.replies[UI_SETTINGS] = (403, {}, b"blocked by the gateway")

        result = run(write_local(tmp_path), server.url)

    assert_cannot_run(result, "blocked by the gateway")


FAMILY = {"id": 7, "name": "Family", "permissions": []}


def user(identity: int, name: str, superuser: bool = False) -> dict[str, object]:
    return {"id": identity, "username": name, "groups": [], "is_superuser": superuser}


def tag(identity: int, name: str, viewers: list[int], **fields: object) -> dict[str, object]:
    """Return a tag that the superuser 1 owns, as a list of objects gives it."""
    permissions = {
        "view": {"users": [], "groups": viewers},
        "change": {"users": [], "groups": []},
    }
    base = {"id": identity, "name": name, "owner": 1, "is_inbox_tag": False, "parent": None}
    return base | {"permissions": permissions} | fields


def serve_objects(server: Server) -> None:
    """Make the server answer with `Family` and the superuser 1, and no object."""
    serve_lists(server)
    server.replies["/api/groups/?page=1"] = page(FAMILY)
    server.replies["/api/users/?page=1"] = page(user(1, "admin", superuser=True))


def test_check_lists_the_unshared_objects_of_every_page(tmp_path: Path) -> None:
    tags = "/api/tags/?full_perms=true&page_size=100000&page="
    with serve() as server:
        serve_objects(server)
        server.replies[f"{tags}1"] = page(tag(1, "shared", [7]), following="more")
        server.replies[f"{tags}2"] = page(tag(2, "private", []))

        result = run(write_local(tmp_path), server.url)

    assert result.returncode == 1, result.stderr
    assert "tag 2 'private' is not shared with Family" in result.stdout
    assert "'shared'" not in result.stdout


def test_a_name_cannot_add_a_line_to_the_output(tmp_path: Path) -> None:
    with serve() as server:
        serve_objects(server)
        server.replies[OBJECT_LISTS[1]] = page(tag(3, "a\u2028no differences", []))

        result = run(write_local(tmp_path), server.url)

    assert "correspondent 3 'a\\u2028no differences' is not shared" in result.stdout
    assert "no differences" not in result.stdout.splitlines()


def without(item: dict[str, object], key: str) -> dict[str, object]:
    return {k: v for k, v in item.items() if k != key}


@pytest.mark.parametrize(
    "bad",
    [
        *(
            without(tag(1, "x", []), key)
            for key in ("permissions", "owner", "is_inbox_tag", "parent")
        ),
        tag(1, "x", [], owner="admin"),
        tag(1, "x", [], is_inbox_tag="no"),
        tag(1, "x", [], parent="2"),
        tag(1, "x", [], permissions={}),
        tag(1, "x", [], permissions={"view": {"groups": []}}),
        tag(1, "x", [], permissions={"view": {"groups": []}, "change": {}}),
    ],
)
def test_a_bad_object_stops_the_tool(tmp_path: Path, bad: dict[str, object]) -> None:
    with serve() as server:
        serve_objects(server)
        server.replies[OBJECT_LISTS[0]] = page(bad)

        result = run(write_local(tmp_path), server.url)

    assert_cannot_run(result, "unexpected reply")


@pytest.mark.parametrize(
    "bad",
    [
        without(user(1, "admin"), "is_superuser"),
        user(1, "admin") | {"is_superuser": "yes"},
    ],
)
def test_a_bad_user_stops_the_tool(tmp_path: Path, bad: dict[str, object]) -> None:
    with serve() as server:
        serve_objects(server)
        server.replies["/api/users/?page=1"] = page(bad)

        result = run(write_local(tmp_path), server.url)

    assert_cannot_run(result, "unexpected reply")


def test_it_does_not_follow_a_redirect(tmp_path: Path) -> None:
    with serve() as server, serve() as other:
        target = f"{other.url}/api/groups/?page=1"
        serve_lists(server)
        server.replies["/api/groups/?page=1"] = (302, {"Location": target}, b"")

        result = run(write_local(tmp_path), server.url)

    assert_cannot_run(result, "HTTP 302")
    assert other.paths == []


def test_it_reads_every_page_without_the_next_address(tmp_path: Path) -> None:
    alice = user(3, "alice")
    with serve() as server:
        serve_lists(server)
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
        serve_lists(server)
        server.replies["/api/groups/?page=1"] = reply

        result = run(write_local(tmp_path), server.url)

    assert_cannot_run(result, message)


def in_group(identity: int, name: str, group: int, superuser: bool = False) -> dict[str, object]:
    return user(identity, name, superuser) | {"groups": [group]}


GPT = {"id": 8, "name": "paperless-gpt", "permissions": []}


def test_check_reports_each_user_and_group_that_the_policy_does_not_expect(
    tmp_path: Path,
) -> None:
    local = write_local(
        tmp_path,
        b'members = ["alice"]\nsuperusers = ["admin", "alice"]\n'
        b'paperless_gpt_members = ["robot", "alice"]\n',
    )
    with serve() as server:
        serve_lists(server)
        server.replies["/api/groups/?page=1"] = page(
            FAMILY, GPT, {"id": 9, "name": "old\nstaff", "permissions": []}
        )
        server.replies["/api/users/?page=1"] = page(
            user(1, "admin", superuser=True),
            user(2, "root", superuser=True),
            in_group(3, "alice", 8, superuser=True),
            in_group(4, "robot", 8),
            in_group(5, "guest", 8),
        )

        result = run(local, server.url)

    lines = result.stdout.splitlines()
    assert result.returncode == 1, result.stderr
    assert [x for x in lines if "superuser that" in x] == [
        "user root is a superuser that the policy does not expect",
        "user alice is a superuser that the policy does not expect",
    ]
    assert [x for x in lines if "in paperless-gpt" in x] == [
        "user alice is in paperless-gpt, and the policy does not expect it",
        "user guest is in paperless-gpt, and the policy does not expect it",
    ]
    assert [x for x in lines if "not in the policy" in x] == [
        "group 'old\\nstaff' is not in the policy"
    ]


def document(identity: int, title: str, **fields: object) -> dict[str, object]:
    base: dict[str, object] = {"id": identity, "title": title, "owner": None}
    return base | {"root_document": None} | fields


def test_check_reports_each_document_with_no_owner(tmp_path: Path) -> None:
    with serve() as server:
        serve_objects(server)
        server.replies[UNOWNED] = page(document(4, "scan"), document(5, "owned", owner=1))
        server.replies[TRASH] = page(
            document(6, "a\nb"),
            document(7, "kept", owner=1),
            document(8, "old version", root_document=4),
        )

        result = run(write_local(tmp_path, b'members = []\nsuperusers = ["admin"]\n'), server.url)

    assert result.returncode == 1, result.stderr
    assert [x for x in result.stdout.splitlines() if x.startswith("document ")] == [
        "document 4 'scan' has no owner",
        "document 6 'a\\nb' in the trash has no owner",
    ]


@pytest.mark.parametrize(
    ("path", "bad"),
    [
        (UNOWNED, without(document(4, "x"), "owner")),
        (TRASH, without(document(4, "x"), "owner")),
        (TRASH, without(document(4, "x"), "root_document")),
        (TRASH, without(document(4, "x"), "title")),
    ],
)
def test_a_bad_document_stops_the_tool(tmp_path: Path, path: str, bad: dict[str, object]) -> None:
    with serve() as server:
        serve_objects(server)
        server.replies[path] = page(bad)

        result = run(write_local(tmp_path), server.url)

    assert_cannot_run(result, "unexpected reply")


def test_a_failed_trash_read_keeps_the_other_differences(tmp_path: Path) -> None:
    with serve() as server:
        serve_objects(server)
        server.replies["/api/users/?page=1"] = page(user(2, "intruder", superuser=True))
        server.replies[TRASH] = (504, {}, b"gateway timeout")

        result = run(write_local(tmp_path), server.url)

    assert_cannot_run(result, "HTTP 504")
    assert "user intruder is a superuser" in result.stdout
    assert "no differences" not in result.stdout


def gpt_lines(result: subprocess.CompletedProcess[str]) -> list[str]:
    """Return each line about a grant to `paperless-gpt`."""
    return [x for x in result.stdout.splitlines() if "shared with paperless-gpt" in x]


def test_check_reports_each_shared_object_that_paperless_gpt_cannot_view(tmp_path: Path) -> None:
    with serve() as server:
        serve_objects(server)
        server.replies["/api/groups/?page=1"] = page(FAMILY, GPT)
        server.replies[OBJECT_LISTS[0]] = page(
            tag(1, "unseen", [7]),
            tag(2, "seen", [7, 8]),
            tag(3, "inbox", [], is_inbox_tag=True),
            tag(4, "of a member", [], owner=2),
        )

        result = run(write_local(tmp_path, b"members = []\n"), server.url)

    assert result.returncode == 1, result.stderr
    assert gpt_lines(result) == ["tag 1 'unseen' is not shared with paperless-gpt"]


def test_check_reports_no_grant_to_paperless_gpt_without_the_group(tmp_path: Path) -> None:
    with serve() as server:
        serve_objects(server)
        server.replies[OBJECT_LISTS[0]] = page(tag(1, "unseen", [7]))

        result = run(write_local(tmp_path, b"members = []\n"), server.url)

    assert gpt_lines(result) == []


@pytest.mark.parametrize(
    ("members", "users", "reason"),
    [
        (b"members = []\n", (in_group(2, "guest", 8),), "paperless-gpt has an unexpected user"),
        (
            b'members = ["alice"]\n',
            (user(2, "alice", superuser=True),),
            "a listed member is a superuser",
        ),
        (b'members = ["alice"]\n', (), "a listed member is not in Paperless"),
        (b"members = []\n", (in_group(2, "bob", 7),), "Family has an extra member"),
    ],
)
def test_a_grant_to_paperless_gpt_is_blocked_as_one_to_family_is(
    tmp_path: Path, members: bytes, users: tuple[dict[str, object], ...], reason: str
) -> None:
    with serve() as server:
        serve_objects(server)
        server.replies["/api/groups/?page=1"] = page(FAMILY, GPT)
        server.replies["/api/users/?page=1"] = page(user(1, "admin", superuser=True), *users)
        server.replies[OBJECT_LISTS[0]] = page(tag(1, "unseen", [7]))

        result = run(write_local(tmp_path, members), server.url)

    text = "tag 1 'unseen' is not shared with paperless-gpt"
    assert gpt_lines(result) == [f"{text} (blocked: {reason})"]
