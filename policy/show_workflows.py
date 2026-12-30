#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.14,<3.15"
# dependencies = []
# ///
"""Print the workflows of a running Paperless, with a name beside each ID.

The script only reads. It reads the URL and the token from PAPERLESS_URL and PAPERLESS_TOKEN. The
token must be from a superuser.
"""

import argparse
import sys

from paperless_api import ONE_PAGE, Client, guard, read_token, read_url, require_superuser
from workflow_text import KINDS, Names, workflow_lines

HELP = """Print each workflow of Paperless, with a name beside each ID. It only reads.

It does not show a webhook URL, header, parameter or body, an email recipient, subject or body,
or a password. It shows only the name of a field that it does not know.

An empty field is left out: one that is null, empty, false or 0. These always show: name, order,
enabled, type, sources, is_insensitive, include_document, use_params and as_json.

Set PAPERLESS_URL to the address of Paperless, and PAPERLESS_TOKEN to the API token of a
superuser. The output can hold private names. Do not commit it or paste it in an issue.
"""


def read_names(client: Client) -> Names:
    names: Names = {}
    for kind, key in KINDS.items():
        items = client.get_all(f"/api/{kind}/", {"id": int, key: str}, ONE_PAGE)
        names[kind] = {item["id"]: item[key] for item in items}
    return names


def run() -> int:
    client = Client(read_url(), read_token())
    require_superuser(client)
    workflows = client.get_all("/api/workflows/", {"id": int, "name": str}, ONE_PAGE)
    names = read_names(client)
    # Make each line before the first print, so a failure prints no part of a workflow.
    lines = [line for workflow in workflows for line in workflow_lines(workflow, names)]
    print("\n".join(lines) if lines else "no workflows")
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        description=HELP, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.parse_args(argv)
    return guard(run)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
