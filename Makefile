# Front door for building and serving the crate-brain catalogue.
#
#   make setup      create .venv and install the dependencies
#   make check      report what an update would download, and the free disk space
#   make catalog    build the catalogue from the public dumps alone (hours, ~200 GB)
#   make serve      serve the catalogue that was built
#
# Variables (set them on the command line, e.g. `make catalog DATA=/big/disk`):
#   DATA     directory for dumps, snapshots and the catalogue (default: data)
#   LIBRARY  off (default), auto or required: how to use a Crate library, which only
#            marks priority and adds local tracks. Never needed to build a catalogue.
#   PORT     port of `make serve` (default: 8077)
#   PYTHON   interpreter used by `make setup` (default: python3)

PYTHON ?= python3
VENV   ?= .venv
PY     := $(VENV)/bin/python
DATA   ?= data
LIBRARY ?= off
PORT   ?= 8077
CATALOG := $(DATA)/processed/catalog/catalog.sqlite
IMAGE  ?= crate-brain:local

.PHONY: help setup check catalog catalog-publish serve test image

help:
	@printf '%s\n' \
	  'setup            create $(VENV) and install the dependencies' \
	  'check            report what an update would download and the free disk space' \
	  'catalog          build the catalogue from the public dumps, without publishing' \
	  'catalog-publish  build it and send it to CRATE_BRAIN_PUSH_TARGET, if set' \
	  'serve            serve the catalogue built in $(DATA) on port $(PORT)' \
	  'test             run the test suite' \
	  'image            build the Docker image as $(IMAGE)'

setup:
	$(PYTHON) -m venv $(VENV)
	$(VENV)/bin/pip install -r requirements.txt

# Reads nothing but the dump servers' indexes: it downloads no dump.
check:
	$(PY) -m src.update.run --data $(DATA) --check

# One resumable command: download the dumps, extract each source, merge them, build the
# catalogue. A failed run continues with `$(PY) -m src.update.run --resume YYYY-MM-DD`.
catalog:
	$(PY) -m src.update.run --data $(DATA) --library $(LIBRARY) --no-publish

catalog-publish:
	$(PY) -m src.update.run --data $(DATA) --library $(LIBRARY)

serve:
	$(PY) -m src.service.app --catalog $(CATALOG) --port $(PORT)

test:
	$(PY) -m pytest -q

image:
	docker build -t $(IMAGE) .
