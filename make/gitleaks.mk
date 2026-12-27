# Scan the whole git history for secrets. It needs Docker, so it is not part of `check`. CI runs it.
# Change the version by hand, because Dependabot does not read this file.
GITLEAKS_IMAGE := ghcr.io/gitleaks/gitleaks:v8.30.1@sha256:c00b6bd0aeb3071cbcb79009cb16a60dd9e0a7c60e2be9ab65d25e6bc8abbb7f

.PHONY: gitleaks

# A git worktree keeps its history outside its folder. Without the second mount, gitleaks then
# scans 0 commits and passes. So mount the git directory at its own path too.
gitleaks:
	@gitdir=$$(git rev-parse --path-format=absolute --git-common-dir) || exit 1; \
	docker run --rm --network none -v "$(CURDIR):/repo:ro" -v "$$gitdir:$$gitdir:ro" \
		$(GITLEAKS_IMAGE) git --redact --verbose /repo
