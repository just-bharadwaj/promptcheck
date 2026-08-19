.PHONY: help install test validate demo eval baseline drift clean docker

help:
	@echo "install   create .venv and install the package"
	@echo "test      run the unit suite"
	@echo "validate  lint the golden dataset and prompt files"
	@echo "demo      wipe the store and replay the full regression story offline"
	@echo "eval      evaluate the newest prompt against the golden dataset"
	@echo "drift     check the rolling average for slow decay"
	@echo "docker    build the container image"
	@echo "clean     remove generated runs, reports and caches"

install:
	python3 -m venv .venv
	.venv/bin/pip install -q --upgrade pip
	.venv/bin/pip install -e ".[dev]"
	@echo "done — run 'make demo'"

test:
	.venv/bin/pytest -q

validate:
	.venv/bin/mrd validate --strict

# The full story, offline and free: a baseline, an improvement, a pinned
# reference, and a candidate that gets blocked.
demo:
	@rm -rf data/runs data/runs.db out
	@echo "\n=== 1. v1.0.0 — the originally shipped prompt ==="
	@.venv/bin/mrd run --prompt prompts/classifier.v1.yaml  --fail-on none
	@echo "\n=== 2. v1.1.0 — hardened against the edge cases ==="
	@.venv/bin/mrd run --prompt prompts/classifier.v1.1.yaml --fail-on none
	@.venv/bin/mrd baseline set $$(.venv/bin/mrd runs --limit 1 | tail -1 | awk '{print $$1}') \
		--note "v1.1.0 promoted to production"
	@echo "\n=== 3. v2.0.0 — the 'token diet' refactor (this one gets blocked) ==="
	@-.venv/bin/mrd run --prompt prompts/classifier.v2.yaml
	@echo "\nexit code above is 2 — CI would block this merge."
	@echo "open the report in out/ to see the case-by-case diff."

eval:
	.venv/bin/mrd run

baseline:
	.venv/bin/mrd baseline

# Seeds synthetic history so slow-drift detection has something to detect.
drift:
	.venv/bin/python scripts/seed_demo_history.py --reset
	.venv/bin/mrd drift

docker:
	docker build -t model-regression-detector:latest .

clean:
	rm -rf data/runs data/runs.db out .pytest_cache
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
