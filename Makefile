PYTHON ?= python3.12
DEMO_DIR ?= demo-output/cli-$(shell date +%Y%m%d-%H%M%S)
PYTHONPATH := $(CURDIR)/src

.PHONY: test demo clean help release-check

help:
	@echo "Targets: test (offline unit + integration tests), demo (offline self-checking demo), release-check, clean"

test:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m unittest discover -s tests -v

release-check: test
	$(PYTHON) -I scripts/release_check.py

demo:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m envcert demo --out-dir "$(DEMO_DIR)"

clean:
	rm -rf build src/*.egg-info
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
