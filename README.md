# msnow-paperless
Paperless-ngx scripts and images for my family setup

## Pre-consume scripts

Paperless runs `pre-consume.sh` before it imports a file. The scripts are in [pre-consume/](pre-consume/).

| Script | Function |
|---|---|
| `pre-consume.sh` | Runs the two scripts below |
| `removepassword.py` | Decrypts a PDF with a known password, and copies its PDF attachments to `consume` |
| `remove-blank-pages.sh` | Removes pages that have little ink. Does not change a PDF whose pages are all blank |

`remove-blank-pages.sh` is based on [a Paperless-ngx discussion](https://github.com/paperless-ngx/paperless-ngx/discussions/668).

To use the scripts:

- Mount them in the Paperless container at `/usr/src/paperless/scripts`. The scripts contain this path.
- Put the PDF passwords in `passwords.txt` in that folder, one on each line. Do not commit this file.
- Set `PAPERLESS_PRE_CONSUME_SCRIPT` to the path of `pre-consume.sh`.

## Development

Read [CONTRIBUTING.md](CONTRIBUTING.md) first. The checks need `make` and [uv](https://docs.astral.sh/uv/). Run `make check` to run all static checks. Run `make hooks` once in each clone to install the pre-commit hooks.

### Standards

The standards come from a Copier template in [msnow-claude](https://github.com/misnow1/msnow-claude). To get template changes, run this command in a clean working tree:

```sh
uvx copier update --defaults --vcs-ref HEAD
```

Keep `--vcs-ref HEAD` until the template has a tag newer than `v0.1.0`. Without it, the update fails.

### Python

The template has no Python checks here yet. The length check also covers no files. The first Python code is an unchanged copy, so that later fixes are readable as diffs. Add the Python checks in the pull request that adds its tests:

1. Add `pyproject.toml` and `uv.lock`, with `ruff`, `mypy`, `pytest` and `pytest-cov` in the dev group.
2. Run `uvx copier update --defaults --vcs-ref HEAD --data 'languages=[python]'`.
3. After the merge, run `scripts/github-settings` again, so the ruleset requires the Python checks. A change to GitHub settings needs the user.
