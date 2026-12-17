# PDF books for the OpenHands documentation site.
#
#   make pdf            One PDF per docs.json tab, then the combined book
#   make pdf-separate   One PDF per docs.json tab
#   make pdf-combined   One book holding every tab as a part
#   make markdown       Markdown sources only, no PDF engine needed
#   make check          Verify docs.json and every page converts
#   make test           Run the pytest suite
#   make clean          Remove generated output
#
# Override the toolchain with variables, e.g.:
#   make pdf PANDOC=/opt/pandoc/bin/pandoc PDF_ENGINE=tectonic OUTPUT_DIR=/tmp/books

PYTHON ?= python3
PANDOC ?= pandoc
PDF_ENGINE ?= tectonic
OUTPUT_DIR ?= build/pdf

BUILD = $(PYTHON) scripts/build-pdf.py \
	--pandoc $(PANDOC) \
	--pdf-engine $(PDF_ENGINE) \
	--output-dir $(OUTPUT_DIR)

.PHONY: help pdf pdf-separate pdf-combined markdown check test clean

help:
	@sed -n '2,12p' $(firstword $(MAKEFILE_LIST)) | sed 's/^# \{0,1\}//'

pdf: pdf-separate pdf-combined

pdf-separate:
	$(BUILD)

pdf-combined:
	$(BUILD) --combined

markdown:
	$(BUILD) --markdown-only --keep-markdown

check:
	$(PYTHON) scripts/build-pdf.py --check

test:
	uv run --with pytest --with requests --with pyyaml pytest -q tests/

clean:
	rm -rf $(OUTPUT_DIR)
