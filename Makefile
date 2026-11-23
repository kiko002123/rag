PYTHON ?= python3

.PHONY: check test eval-worksheet eval-lint

check: test

test:
	"$(PYTHON)" -m unittest discover -s tests

eval-worksheet:
	@"$(PYTHON)" -m eval.datasets worksheet --output "$(OUTPUT)" $(IDS)

eval-lint:
	@"$(PYTHON)" -m eval.datasets lint "$(RUBRIC)"
