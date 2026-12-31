# Everything you can do on this computer. Nothing here publishes anything.
PYTHON := .venv/bin/python
READY := .venv/ready

.PHONY: help check test demo preview drive

help:
	@echo "make check                    Test everything: unit tests, then every agent on made-up content"
	@echo "make demo                     See the site with made-up content"
	@echo "make preview FOLDER=~/Mosaic  See the site with your own folder"
	@echo "make drive                    See the site with your real Google Drive folder"
	@echo "Add LIVE=1 to preview or drive to apply the real waiting times."

$(READY): requirements.txt requirements-dev.txt
	python3 -m venv .venv
	$(PYTHON) -m pip install --quiet --disable-pip-version-check -r requirements-dev.txt
	@touch $(READY)

test: $(READY)
	$(PYTHON) -m pytest -q

check: test
	$(PYTHON) -m mosaic.local --demo --check

demo: $(READY)
	$(PYTHON) -m mosaic.local --demo

preview: $(READY)
	@test -n "$(FOLDER)" || { echo 'Say which folder: make preview FOLDER=~/Mosaic'; exit 1; }
	$(PYTHON) -m mosaic.local --folder "$(FOLDER)" $(if $(LIVE),--as-live)

drive: $(READY)
	$(PYTHON) -m mosaic.local --drive $(if $(LIVE),--as-live)
