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

Read [CONTRIBUTING.md](CONTRIBUTING.md) first. The checks need `make` and [uv](https://docs.astral.sh/uv/). The tests and the secret scan also need Docker.

| Command | Function |
|---|---|
| `make check` | Runs all static checks, which include shellcheck |
| `make python-test` | Runs the tests of the scripts inside the Paperless image |
| `make python-audit` | Looks for known vulnerabilities in the locked Python packages |
| `make gitleaks` | Scans the git history for secrets |
| `make hooks` | Installs the pre-commit hooks. Run it once in each clone |

### Tests

The tests run `pre-consume.sh` in a throwaway container from [Dockerfile.test](Dockerfile.test). The container uses the Paperless image that production runs, so the scripts meet the same Ghostscript, qpdf and pikepdf. The first run downloads about 1 GB. The tests make their own PDFs and passwords. The coverage report covers only the test code, because the scripts run as separate processes. They do not touch a Paperless stack that runs on the same host.

To change the Paperless version, change the tag and the digest in `Dockerfile.test`. Do it together with the production upgrade. Dependabot does not change them.

Dependabot also does not update the shellcheck and gitleaks versions. Change them in [make/](make/).

### Standards

The standards come from a Copier template in [msnow-claude](https://github.com/misnow1/msnow-claude). To get template changes, run this command in a clean working tree:

```sh
uvx copier update --defaults --vcs-ref HEAD
```

Keep `--vcs-ref HEAD` until the template has a tag newer than `v0.1.0`. Without it, the update fails.
