# G2F_WORK, when set, also holds the temporary files of the tests.
PYTEST = uv run pytest $(if $(G2F_WORK),--basetemp=$(G2F_WORK)/pytest)

.PHONY: test test-unit test-all e2e vectors
test-unit:
	$(PYTEST) -m "not pg and not slow"
test:
	$(PYTEST) -m "not slow"
test-all:
	$(PYTEST)
vectors:
	tools/vectors/gen.sh
e2e:
	uv run python -m e2e.run
