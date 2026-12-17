# PDF books for the OpenHands documentation site.
#
#   make pdf            One PDF per docs.json tab, then the combined book
#   make pdf-separate   One PDF per docs.json tab
#   make pdf-combined   One book holding every tab as a part
#   make markdown       Markdown sources only, no PDF engine needed
#   make check          Verify docs.json and every page converts
#   make test           Run the pytest suite
#   make bundle         Pack every book into openhands-docs-pdfs.zip
#   make serve          Serve the books over HTTP for download
#   make clean          Remove generated output
#
# Override the toolchain with variables, e.g.:
#   make pdf PANDOC=/opt/pandoc/bin/pandoc PDF_ENGINE=tectonic OUTPUT_DIR=/tmp/books

PYTHON ?= python3
PANDOC ?= pandoc
PDF_ENGINE ?= tectonic
OUTPUT_DIR ?= build/pdf
PORT ?= 8000

BUILD = $(PYTHON) scripts/build-pdf.py \
        --pandoc $(PANDOC) \
        --pdf-engine $(PDF_ENGINE) \
        --output-dir $(OUTPUT_DIR)

ZIP = $(OUTPUT_DIR)/openhands-docs-pdfs.zip

.PHONY: help pdf pdf-separate pdf-combined markdown check test bundle serve clean

help:
	@sed -n '2,14p' $(firstword $(MAKEFILE_LIST)) | sed 's/^# \{0,1\}//'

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

bundle: pdf
	$(PYTHON) -c "import pathlib, zipfile; \
	d = pathlib.Path('$(OUTPUT_DIR)'); \
	z = zipfile.ZipFile('$(ZIP)', 'w', zipfile.ZIP_STORED); \
	[z.write(p, p.name) for p in sorted(d.glob('*.pdf'))]; \
	z.close(); print('wrote $(ZIP)')"

serve:
	@echo "Serving $(OUTPUT_DIR) on http://localhost:$(PORT)"
	@$(PYTHON) -m http.server $(PORT) --directory $(OUTPUT_DIR)

clean:
	rm -rf $(OUTPUT_DIR)
