#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.14,<3.15"
# dependencies = []
# ///
"""Compare a running Paperless with the access policy, and apply what it can.

The tool only adds access, with one exception: it replaces the triggers and actions of a
workflow of the policy that differs. It never removes a grant or changes an owner.
It shares, view only, the tags, correspondents and document types that a superuser owns,
except inbox tags, with `Family` and with `paperless-gpt`.

It reads the URL and the token from PAPERLESS_URL and PAPERLESS_TOKEN. The token must be from a
superuser.
"""

import argparse
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from paperless_api import (
    ONE_PAGE,
    Client,
    ToolError,
    guard,
    has_fields,
    read_token,
    read_url,
    require_superuser,
)
from workflows import (
    GPT_GROUP,
    GPT_WORKFLOW,
    WORKFLOWS,
    changed_fields,
    is_workflow,
    resolve,
)


@dataclass(frozen=True)
class Kind:
    """A kind of object that a member can add, and whose objects the policy shares."""

    codename: str  # In a permission, such as `view_documenttype`.
    api: str  # In a path and in `object_type` of the bulk endpoint.
    label: str  # In a message.


# The policy. `unshared` and `share` say which objects the group gets.
# Each codename is `<action>_<kind>`, as the Paperless API names a permission.
GROUP = "Family"
# The kinds that a member edits and that the policy shares. `check` reads their objects.
EDITED = (
    Kind("tag", "tags", "tag"),
    Kind("correspondent", "correspondents", "correspondent"),
    Kind("documenttype", "document_types", "document type"),
)
# The kinds that a member manages and that the policy does not share. Paperless gives a member
# only their own objects, those with a grant and those with no owner. A note has no change
# permission.
OWNED = {
    "document": ("view", "add", "change", "delete"),
    "note": ("view", "add", "delete"),
    "savedview": ("view", "add", "change", "delete"),
    # A share link has no grant, and nothing on it to change. A link of several documents
    # stays out, because it still works after someone deletes the documents.
    "sharelink": ("view", "add", "delete"),
}
# The web interface needs the users and groups to give one of them access to an object.
VIEWED = ("customfield", "storagepath", "user", "group")
PERMISSIONS = frozenset(
    [f"{action}_{kind.codename}" for kind in EDITED for action in ("view", "add", "change")]
    + [f"{action}_{codename}" for codename, actions in OWNED.items() for action in actions]
    + [f"view_{codename}" for codename in VIEWED]
    # A member needs these three to save their own settings in the web interface.
    + [f"{action}_uisettings" for action in ("view", "add", "change")]
)

# The group that each share fix gives the objects to.
SHARED_WITH = {"share": GROUP, "gpt-share": GPT_GROUP}

EXIT_CLEAN = 0
# Why `apply` must not add access to the group.
EXTRA_MEMBER = "the group has an extra member"
EXIT_DIFFERENCES = 1
# The trash has the full text of each document, so its reply can be large and slow.
TRASH_TIMEOUT = 600
OBJECTS_QUERY = f"full_perms=true&{ONE_PAGE}"


@dataclass(frozen=True)
class Local:
    """The user names of the local file."""

    members: list[str]
    # The superusers that the policy expects, and the service accounts of `paperless-gpt`.
    superusers: list[str]
    paperless_gpt_members: list[str]


def load_local(path: Path) -> Local:
    """Return the lists of the local file."""
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise ToolError(f"cannot read the local file {path}: {error.strerror}") from None
    except UnicodeDecodeError:
        raise ToolError(f"the local file {path} is not UTF-8") from None
    except tomllib.TOMLDecodeError as error:
        raise ToolError(f"the local file {path} is not TOML: {error}") from None
    keys = ("members", "superusers", "paperless_gpt_members")
    if "members" not in data or not set(data) <= set(keys):
        raise ToolError(f"the local file {path} must have a `members` list, and only {keys}")
    return Local(*(read_names(path, key, data.get(key, [])) for key in keys))


def read_names(path: Path, key: str, names: object) -> list[str]:
    # A string in place of a list would else match a part of a user name.
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        raise ToolError(f"`{key}` in the local file {path} must be a list of user names in quotes")
    return list(dict.fromkeys(names))


@dataclass(frozen=True)
class State:
    """What Paperless has now."""

    group: dict[str, Any] | None
    groups: list[dict[str, Any]]
    users: list[dict[str, Any]]
    # The objects of each edited kind, by its API name.
    objects: dict[str, list[dict[str, Any]]]
    workflows: list[dict[str, Any]]


def report_unowned(client: Client) -> list[Difference]:
    """Report each document with no owner, live or in the trash. Only a person can give one.

    No fix depends on them, so `run` reads them once.
    """
    fields = {"id": int, "title": str}
    documents = "/api/documents/"
    # The trash has no stable order, so small pages could skip a document.
    live = client.get_all(documents, fields, f"owner__isnull=true&fields=id,title,owner&{ONE_PAGE}")
    trash = client.get_all("/api/trash/", fields, ONE_PAGE, TRASH_TIMEOUT)
    if not all("owner" in item for item in live + trash):
        raise ToolError(f"unexpected reply from GET {documents} or the trash")
    if not all("root_document" in item for item in trash):
        raise ToolError("unexpected reply from GET /api/trash/")
    # An old version in the trash has its own owner, but Paperless uses that of its root.
    trash = [item for item in trash if item["root_document"] is None]
    return [
        Difference(f"document {item['id']} {item['title']!r}{where} has no owner")
        for items, where in ((live, ""), (trash, " in the trash"))
        for item in items
        if item["owner"] is None
    ]


def read_state(client: Client) -> State:
    groups = client.get_all("/api/groups/", {"id": int, "name": str, "permissions": list})
    fields = {"id": int, "username": str, "groups": list, "is_superuser": bool}
    users = client.get_all("/api/users/", fields)
    group = next((g for g in groups if g["name"] == GROUP), None)
    objects = {kind.api: read_objects(client, kind) for kind in EDITED}
    return State(group, groups, users, objects, read_workflows(client))


def read_workflows(client: Client) -> list[dict[str, Any]]:
    path = "/api/workflows/"
    workflows = client.get_all(path, {"id": int, "name": str}, ONE_PAGE)
    if not all(is_workflow(item) for item in workflows):
        raise ToolError(f"unexpected reply from GET {path}")
    return workflows


def read_objects(client: Client, kind: Kind) -> list[dict[str, Any]]:
    path = f"/api/{kind.api}/"
    objects = client.get_all(path, {"id": int, "name": str, "permissions": dict}, OBJECTS_QUERY)
    if not all(is_complete(item, kind) for item in objects):
        raise ToolError(f"unexpected reply from GET {path}")
    return objects


def is_complete(item: dict[str, Any], kind: Kind) -> bool:
    """Say whether an object has each value that the policy decides on."""
    grants = item["permissions"]
    return (
        all(has_fields(grants.get(action), {"groups": list}) for action in ("view", "change"))
        # No owner is null. A reply without the key is not the same, so look for the key.
        and "owner" in item
        and isinstance(item["owner"], int | None)
        and (kind.codename != "tag" or is_complete_tag(item))
    )


def is_complete_tag(item: dict[str, Any]) -> bool:
    return (
        isinstance(item.get("is_inbox_tag"), bool)
        # As for the owner, no parent is null.
        and "parent" in item
        and isinstance(item["parent"], int | None)
    )


def superusers(state: State) -> set[int]:
    return {user["id"] for user in state.users if user["is_superuser"]}


def find_group(state: State, name: str) -> dict[str, Any] | None:
    return next((g for g in state.groups if g["name"] == name), None)


def group_can(group: dict[str, Any] | None, item: dict[str, Any], action: str) -> bool:
    """Say whether the group has a grant on the object."""
    return group is not None and group["id"] in item["permissions"][action]["groups"]


def unshared(state: State, kind: Kind, group: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Return each object that the policy shares and that one group cannot view.

    An inbox tag goes on each new document of a user who can view it, so it stays private.
    """
    owners = superusers(state)
    return [
        item
        for item in state.objects[kind.api]
        if is_shared_by_policy(item, owners) and not group_can(group, item, "view")
    ]


def is_shared_by_policy(item: dict[str, Any], owners: set[int]) -> bool:
    """Say whether a group gets this object. `owners` has the ID of each superuser."""
    return item["owner"] in owners and not item.get("is_inbox_tag")


@dataclass(frozen=True)
class Difference:
    """One way that Paperless differs from the policy, and what `apply` can do about it."""

    text: str
    # "group" creates the group, "permissions" adds to it and "member" adds a user to it.
    # "share" gives the group the objects of one kind, and "gpt-share" gives them to
    # `paperless-gpt`. "workflow" creates or corrects a workflow.
    # None means that only a person can fix it.
    fix: Literal["group", "permissions", "member", "share", "gpt-share", "workflow"] | None = None
    # The user name for "member", the API name of the kind for a share and the workflow name.
    target: str | None = None
    # Why `apply` must not do the fix now.
    blocked: str | None = None


def compare(state: State, local: Local) -> list[Difference]:
    """Return each difference between the state and the policy. It changes nothing."""
    members = local.members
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
        *compare_objects(state, members, extra_members),
        *compare_gpt_objects(state, local, extra_members),
        *compare_workflows(state, local),
        *map(Difference, report_access(state, local)),
    ]


def compare_workflows(state: State, local: Local) -> list[Difference]:
    """Return each workflow of the policy that is missing or differs."""
    groups = {group["id"]: group["name"] for group in state.groups}
    tags = {tag["id"]: tag["name"] for tag in state.objects["tags"]}
    names = {"filter_has_tags": tags, "assign_view_groups": groups, "assign_change_groups": groups}
    differences = []
    for expected in WORKFLOWS:
        name = expected["name"]
        found = find_workflow(state, name)
        changed = changed_fields(expected, found, names) if found else []
        if found and not changed:
            continue
        text = f"differs in: {', '.join(changed)}" if found else "is missing"
        blocked = block_workflow(state, local, expected)
        differences.append(Difference(f"workflow {name!r} {text}", "workflow", name, blocked))
    return differences


def find_workflow(state: State, name: str) -> dict[str, Any] | None:
    return next((w for w in state.workflows if w["name"] == name), None)


def resolve_workflow(
    state: State, expected: dict[str, Any]
) -> tuple[dict[str, Any] | None, str | None]:
    """Return the request body of a workflow, or why it cannot be made."""
    live = find_workflow(state, expected["name"])
    return resolve(expected, live, state.groups, state.objects["tags"], superusers(state))


def block_workflow(state: State, local: Local, expected: dict[str, Any]) -> str | None:
    """Return why `apply` must not create or correct this workflow now."""
    name = expected["name"]
    # MariaDB refuses a second name that differs only in case.
    for other in (w["name"] for w in state.workflows):
        if other != name and other.casefold() == name.casefold():
            return f"Paperless has {other!r}, so rename it"
    # The workflow gives each new document to the group, and no run can undo that.
    if name == GPT_WORKFLOW:
        if unexpected_gpt_users(state, local):
            return f"{GPT_GROUP} has an unexpected user"
        # A wrong spelling of a name would hide a member in the group.
        if set(local.members) - {user["username"] for user in state.users}:
            return "a listed member is not in Paperless"
    return resolve_workflow(state, expected)[1]


def save_workflow(client: Client, state: State, name: str | None) -> str:
    """Create a workflow, or replace its content."""
    expected = next(w for w in WORKFLOWS if w["name"] == name)
    body = resolve_workflow(state, expected)[0]
    assert body is not None
    found = find_workflow(state, expected["name"])
    if found is None:
        client.call("POST", "/api/workflows/", body)
        return f"created workflow {name!r}"
    client.call("PATCH", f"/api/workflows/{found['id']}/", body)
    return f"corrected workflow {name!r}"


def report_access(state: State, local: Local) -> list[str]:
    """Return the access that only a person can correct: superusers, users of `paperless-gpt`
    and groups.

    A member is never an expected superuser or service account, also when a list names them.
    """
    superusers_expected = set(local.superusers) - set(local.members)
    found = [
        f"user {name} is a superuser that the policy does not expect"
        for name in (user["username"] for user in state.users if user["is_superuser"])
        if name not in superusers_expected
    ]
    found += [
        f"user {name} is in {GPT_GROUP}, and the policy does not expect it"
        for name in unexpected_gpt_users(state, local)
    ]
    known = (GROUP, GPT_GROUP)
    found += [
        f"group {group['name']!r} is not in the policy"
        for group in state.groups
        if group["name"] not in known
    ]
    return found


def unexpected_gpt_users(state: State, local: Local) -> list[str]:
    """Return each user in `paperless-gpt` who is not a listed service account, or is a member."""
    group = find_group(state, GPT_GROUP)
    identity = group["id"] if group else None
    service_accounts = set(local.paperless_gpt_members) - set(local.members)
    inside = [user["username"] for user in state.users if identity in user["groups"]]
    return [name for name in inside if name not in service_accounts]


def compare_objects(state: State, members: list[str], extra_members: list[str]) -> list[Difference]:
    blocked = block_sharing(state, members, extra_members)
    owners = superusers(state)
    differences: list[Difference] = []
    for kind in EDITED:
        differences += (
            Difference(
                f"{describe(kind, item)} is not shared with {GROUP}", "share", kind.api, blocked
            )
            for item in unshared(state, kind, state.group)
        )
        for item in state.objects[kind.api]:
            differences += map(Difference, report_object(state, kind, item, owners))
    return [*differences, *map(Difference, report_parents(state))]


def compare_gpt_objects(state: State, local: Local, extra_members: list[str]) -> list[Difference]:
    """Return each shared object that `paperless-gpt` cannot view.

    The service account finds documents by their tags. With no group, the workflow check reports it.
    """
    group = find_group(state, GPT_GROUP)
    if group is None:
        return []
    # The grants wait for the same things as those to `Family`, so that one reviewed list of members
    # decides when the tool shares.
    blocked = block_sharing(state, local.members, extra_members)
    if blocked == EXTRA_MEMBER:
        # Each line names `paperless-gpt`, so name the group that has the extra member.
        blocked = f"{GROUP} has an extra member"
    if unexpected_gpt_users(state, local):
        blocked = f"{GPT_GROUP} has an unexpected user"
    return [
        Difference(
            f"{describe(kind, item)} is not shared with {GPT_GROUP}", "gpt-share", kind.api, blocked
        )
        for kind in EDITED
        for item in unshared(state, kind, group)
    ]


def block_sharing(state: State, members: list[str], extra_members: list[str]) -> str | None:
    """Return why `apply` must not share an object now."""
    # A grant to the group also reaches a member that the policy does not list.
    if extra_members:
        return EXTRA_MEMBER
    # A superuser among the members is a daily account that was not yet changed. `apply` would
    # share all that it owns, and no run can undo that.
    listed = [u for u in state.users if u["username"] in members]
    if any(u["is_superuser"] for u in listed):
        return "a listed member is a superuser"
    # A wrong spelling of a name would hide such an account.
    if len(listed) < len(members):
        return "a listed member is not in Paperless"
    return None


def report_object(state: State, kind: Kind, item: dict[str, Any], owners: set[int]) -> list[str]:
    """Return each problem of one object that only a person can correct."""
    found = []
    # Each member can change an object with no owner.
    if item["owner"] is None:
        found.append(f"{describe(kind, item)} has no owner")
    elif item["owner"] in owners and group_can(state.group, item, "change"):
        found.append(f"{GROUP} can change {describe(kind, item)}")
    # An inbox tag goes on each new document of a user who can view it.
    if item.get("is_inbox_tag") and group_can(state.group, item, "view"):
        found.append(f"{GROUP} can view the inbox {describe(kind, item)}")
    return found


def report_parents(state: State) -> list[str]:
    """Report each shared tag that is below a tag that the policy does not share.

    Paperless puts each parent of a tag on a document, also a parent that the user cannot view.
    The owner of a parent can also move it, and that changes each document that has the tag.
    """
    kind = next(k for k in EDITED if k.codename == "tag")
    tags = {item["id"]: item for item in state.objects[kind.api]}
    owners = superusers(state)
    found = []
    for item in tags.values():
        if not is_shared_by_policy(item, owners):
            continue
        for parent in ancestors(item, tags):
            if not is_shared_by_policy(parent, owners):
                text = f"{describe(kind, item)} is below {describe(kind, parent)}"
                found.append(f"{text}, which the policy does not share")
    return found


def ancestors(item: dict[str, Any], tags: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    while item["parent"] in tags and tags[item["parent"]] not in found:
        item = tags[item["parent"]]
        found.append(item)
    return found


def describe(kind: Kind, item: dict[str, Any]) -> str:
    # A user chooses the name. repr keeps it on one line, with no control character.
    return f"{kind.label} {item['id']} {item['name']!r}"


def compare_group(
    group: dict[str, Any] | None, permissions: set[str], extra_members: list[str]
) -> list[Difference]:
    if group is None:
        return [Difference(f"group {GROUP} is missing", "group")]
    missing = sorted(PERMISSIONS - permissions)
    if not missing:
        return []
    # A new permission of the group also reaches a member that the policy does not list.
    blocked = EXTRA_MEMBER if extra_members else None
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
    """Do the fix of one difference, and say what it did.

    A PATCH replaces a whole list, so it sends the current list with the new entries. The bulk
    endpoint with `merge` only adds grants, and with no `owner` it keeps each owner. One "share"
    or "gpt-share" fix shares each unshared object of its kind with one group.
    """
    if difference.fix in SHARED_WITH:
        return share(client, state, SHARED_WITH[difference.fix], difference.target)
    if difference.fix == "group":
        body = {"name": GROUP, "permissions": sorted(PERMISSIONS)}
        client.call("POST", "/api/groups/", body)
        return f"created group {GROUP}"
    if difference.fix == "workflow":
        return save_workflow(client, state, difference.target)
    assert state.group is not None
    if difference.fix == "permissions":
        permissions = sorted(PERMISSIONS | set(state.group["permissions"]))
        client.call("PATCH", f"/api/groups/{state.group['id']}/", {"permissions": permissions})
        return f"added the missing permissions to group {GROUP}"
    user = next(u for u in state.users if u["username"] == difference.target)
    groups = [*user["groups"], state.group["id"]]
    client.call("PATCH", f"/api/users/{user['id']}/", {"groups": groups})
    return f"added user {difference.target} to {GROUP}"


def share(client: Client, state: State, name: str, api: str | None) -> str:
    """Give a group view on each object of one kind that the policy shares."""
    group = find_group(state, name)
    assert group is not None
    kind = next(k for k in EDITED if k.api == api)
    ids = [item["id"] for item in unshared(state, kind, group)]
    body = {
        "object_type": kind.api,
        "objects": ids,
        "operation": "set_permissions",
        "merge": True,
        "permissions": {"view": {"groups": [group["id"]]}},
    }
    client.call("POST", "/api/bulk_edit_objects/", body)
    return f"shared {len(ids)} {kind.label}(s) with {name}"


def apply(client: Client, local: Local) -> list[Difference]:
    """Do each fix that is not blocked, and return the differences that are left.

    It reads the state again before each fix, so the lists and the blocks are current.
    """
    tried: set[tuple[str, str | None]] = set()
    while True:
        state = read_state(client)
        differences = compare(state, local)
        ready = [
            d for d in differences if d.fix and not d.blocked and (d.fix, d.target) not in tried
        ]
        if not ready:
            return differences
        first = ready[0]
        assert first.fix is not None
        tried.add((first.fix, first.target))
        print(f"done: {apply_fix(client, state, first)}", flush=True)


def report(differences: list[Difference]) -> int:
    for difference in differences:
        blocked = f" (blocked: {difference.blocked})" if difference.blocked else ""
        print(f"{difference.text}{blocked}")
    return EXIT_DIFFERENCES if differences else EXIT_CLEAN


def run(command: str, local: Path) -> int:
    policy_local = load_local(local)
    client = Client(read_url(), read_token())
    require_superuser(client)
    if command == "apply":
        differences = apply(client, policy_local)
    else:
        differences = compare(read_state(client), policy_local)
    # Print these first, so a failed read of the documents does not hide them.
    status = report(differences)
    unowned = report_unowned(client)
    if not differences and not unowned:
        print("no differences")
    return max(status, report(unowned))


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Check or apply the access policy of Paperless.")
    parser.add_argument(
        "command",
        nargs="?",
        default="check",
        choices=("check", "apply"),
        help="check (the default) changes nothing, apply fixes what it can",
    )
    parser.add_argument(
        "--local",
        type=Path,
        default=Path(__file__).resolve().parent / "local.toml",
        help="the file that names the users (default: local.toml beside this script)",
    )
    args = parser.parse_args(argv)
    return guard(lambda: run(args.command, args.local))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
