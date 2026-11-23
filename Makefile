PYTHON ?= python3
BASE_URL ?= http://127.0.0.1:18080
REPEATS ?= 1
RUBRIC ?= eval/datasets/dev-synthetic.yaml

ifeq ($(DATASET),dev-real)
RUBRIC_ARG = --real-suite "$(SUITE)"
else
RUBRIC_ARG = --rubric "$(RUBRIC)"
endif

.PHONY: check check-dimension lint-synthetic test eval-worksheet eval-lint eval-dev eval-finalize compare

check: check-dimension lint-synthetic test

check-dimension:
	"$(PYTHON)" -m app.pilot_config

lint-synthetic:
	"$(PYTHON)" -m eval.datasets lint fixtures/synthetic/judge.yaml eval/datasets/dev-synthetic.yaml

test:
	"$(PYTHON)" -m unittest discover -s tests

eval-worksheet:
	@"$(PYTHON)" -m eval.datasets worksheet --output "$(OUTPUT)" $(IDS)

eval-lint:
	@"$(PYTHON)" -m eval.datasets lint $(if $(filter dev-real,$(DATASET)),--real-suite "$(SUITE)","$(RUBRIC)")

eval-dev:
	@"$(PYTHON)" -m scripts.evaluate collect $(RUBRIC_ARG) --base-url "$(BASE_URL)" --output "$(RUN_DIR)" --repeat "$(REPEATS)" --provenance "$(PROVENANCE)"

eval-finalize:
	@"$(PYTHON)" -m scripts.evaluate finalize $(RUBRIC_ARG) --output "$(RUN_DIR)"

compare:
	@"$(PYTHON)" -m eval.compare --baseline "$(BASELINE)" --current "$(CURRENT)"
