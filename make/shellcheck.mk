# Shellcheck for the shell scripts. The binary comes from the shellcheck-py wheel, so `make check`
# needs only make and uv. Change the version by hand, because Dependabot does not read this file.
SHELLCHECK_VERSION := 0.11.0.1
SHELLCHECK := uvx --python 3.13 --exclude-newer 2026-11-21T00:00:00Z \
	--from shellcheck-py==$(SHELLCHECK_VERSION) shellcheck

.PHONY: shellcheck
CHECK_TARGETS += shellcheck

shellcheck:
	$(SHELLCHECK) scripts/* $(wildcard pre-consume/*.sh)
