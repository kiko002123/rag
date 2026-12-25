PYTHON ?= python3
BASE_URL ?= http://127.0.0.1:18080
REPEATS ?= 1
RUBRIC ?= eval/datasets/dev-synthetic.yaml
DEMO_REPORT ?= eval/runs/demo-report.html

ifneq ($(filter baseline-historical dev-real dev-real-v2,$(DATASET)),)
REAL_SUITE = $(if $(filter dev-real-v2,$(DATASET)),dev-real-v2,$(SUITE))
RUBRIC_ARG = --real-suite "$(REAL_SUITE)"
LINT_ARG = $(RUBRIC_ARG)
else
RUBRIC_ARG = --rubric "$(RUBRIC)"
LINT_ARG = "$(RUBRIC)"
endif

.PHONY: check check-dimension lint-synthetic test update-dashboard replay-pilot eval-worksheet eval-lint eval-dev eval-finalize compare scan demo-report try-p2b

check: check-dimension lint-synthetic test
ifeq ($(SCAN),1)
check: scan
endif

check-dimension:
	"$(PYTHON)" -B -m app.pilot_config

lint-synthetic:
	"$(PYTHON)" -B -m eval.datasets lint fixtures/synthetic/judge.yaml eval/datasets/dev-synthetic.yaml

test:
	"$(PYTHON)" -B -m unittest discover -s tests

update-dashboard:
	"$(PYTHON)" -B -m scripts.update_dashboard

replay-pilot:
	"$(PYTHON)" -m unittest discover -s tests -p test_provider_replay.py -v

eval-worksheet:
	@"$(PYTHON)" -m eval.datasets worksheet --output "$(OUTPUT)" $(IDS)

eval-lint:
	@"$(PYTHON)" -m eval.datasets lint $(LINT_ARG)

eval-dev:
	@"$(PYTHON)" -m scripts.evaluate collect $(RUBRIC_ARG) --base-url "$(BASE_URL)" --output "$(RUN_DIR)" --repeat "$(REPEATS)" --provenance "$(PROVENANCE)"

eval-finalize:
	@"$(PYTHON)" -m scripts.evaluate finalize $(RUBRIC_ARG) --output "$(RUN_DIR)"

compare:
	@"$(PYTHON)" -m eval.compare --baseline "$(BASELINE)" --current "$(CURRENT)"

scan:
	@"$(PYTHON)" -m scripts.scan_repository

demo-report:
	@"$(PYTHON)" -B -m scripts.demo_report --output "$(DEMO_REPORT)"

try-p2b:
	@"$(PYTHON)" -m webbrowser -t http://127.0.0.1:18086/

.PHONY: try-llm
TRIAL_PYTHON = $(if $(wildcard tools/diagnose/.runtime/python.exe),tools/diagnose/.runtime/python.exe,$(PYTHON))
try-llm:
	@"$(TRIAL_PYTHON)" -B -X utf8 -m tools.diagnose.run llm

.PHONY: try-deepseek
try-deepseek:
	@"$(TRIAL_PYTHON)" -B -X utf8 -m tools.diagnose.deepseek_trial

.PHONY: try-validation
try-validation:
	@"$(TRIAL_PYTHON)" -B -X utf8 -m tools.diagnose.answer_check

.PHONY: try-dialogue
try-dialogue:
	@"$(TRIAL_PYTHON)" -B -X utf8 -m tools.diagnose.deepseek_trial --dialogue $(if $(filter 1,$(REPLAY)),--replay-only)

.PHONY: try-b
try-b:
	@"$(TRIAL_PYTHON)" -B -c "import pathlib,webbrowser; webbrowser.open(pathlib.Path('prototype/b/index.html').resolve().as_uri())"

.PHONY: try-b12
try-b12:
	@ssh -N -o ExitOnForwardFailure=yes -o StrictHostKeyChecking=yes -L 127.0.0.1:18094:127.0.0.1:18094 -L 127.0.0.1:18095:127.0.0.1:18095 "$(DEEPSEEK_TRIAL_SSH)"

.PHONY: try-b16
try-b16:
	"$(PYTHON)" -m webbrowser http://127.0.0.1:18094/
