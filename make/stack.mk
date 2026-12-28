# The throwaway Paperless stack. It needs Docker, so it is not part of `check`. CI runs it.
.PHONY: stack-test stack-clean

stack-test:
	$(PYTHON_RUN) pytest stack

# Remove a stack that a killed test run left behind. NAME comes from the environment of the shell,
# so a value with quotes is never shell text.
stack-clean:
	@$(PYTHON_RUN) stack.compose "$$NAME"
