# JEE paper → Excel extraction pipeline

Converts a ZIP archive of JEE question papers (2010–2025) into one Excel
workbook per question-paper PDF, with the question/option/solution **images
embedded in the matching cells**.

Everything runs locally. No API keys, no cloud services, no paid libraries.

---

## 1. Install

```bash
# macOS
brew install tesseract                 # local OCR engine (Apache-2.0)
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# Debian / Ubuntu
sudo apt install tesseract-ocr tesseract-ocr-eng python3-venv
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt

# Windows (PowerShell)
winget install UB-Mannheim.TesseractOCR      # then add it to PATH
py -m venv .venv; .\.venv\Scripts\pip install -r requirements.txt
```

If `tesseract` is not on `PATH`, set `TESSERACT_CMD=/full/path/to/tesseract`.
After install the pipeline never touches the network.

Optional complex-formula OCR remains local: set `MATH_OCR_CMD` to a pix2tex,
Texify, or compatible command that accepts an image path and prints LaTeX.
Without it, the built-in geometry reconstructor handles simple fractions and
retains harder OCR as reviewable text; formulas are never mislabeled as images.

## 2. Run

```bash
# expand the archive (folder structure preserved, JEE.zip left untouched)
.venv/bin/python -m jeepipe unzip --zip JEE.zip

# what is in the corpus (writes state/inventory.csv)
.venv/bin/python -m jeepipe inventory

# process everything - every invocation reprocesses all papers into a fresh run
.venv/bin/python -m jeepipe run

# process one PDF
.venv/bin/python -m jeepipe one "work/JEE/JEE_2024/JEE Main 2024  feb 1 Shift 1.pdf"

# useful switches
--only "JEE_2025/*"      # glob filter on the relative path
--force                  # ignore the checkpoint and redo finished papers
--include-barch          # also process B.Arch / B.Plan papers (off by default)
--no-ocr                 # text layer only (much faster, loses scanned papers)
```

Every `run` invocation creates `output/run_YYYYMMDD_HHMMSS_microseconds/` and
processes every in-scope paper with the currently installed code. Older runs
are preserved and are never used to skip work. A run-specific checkpoint is
still written for auditing, but it does not suppress work in a later run.
PDF metadata and OCR results are cached independently under `state/`. This does
not reuse an old workbook: each run executes current segmentation, assignment,
Excel generation, and validation code, while avoiding unchanged Tesseract work.
Use `--rebuild-inventory` to force metadata inspection of every PDF.

## 3. Outputs

```
output/
  JEE_2010/IIT JEE 2010 Paper 1 Unsolved__<sha8>.xlsx     # mirrors the source tree
  ...
  _report/processing_report.xlsx     # per-paper report + summary sheet
  _report/processing_report.csv
  _report/manual_review.csv          # every question needing a human look
state/
  inventory.csv                      # what each PDF is (type, year, exam, OCR, …)
  paper_solution_pairs.json          # proposed paper ↔ solution/key pairings
  checkpoint.jsonl                   # resumable machine-readable log
logs/pipeline.log
```

Each workbook has three sheets:

| sheet | contents |
|---|---|
| `questions` | the 12-column schema, one row per question, images anchored in cells |
| `paper_metadata` | exam, year, paper, date, shift, code, family, OCR, image counts |
| `manual_review` | the questions in this paper that need checking, with reasons |

Schema (exact order): `question_id, year, exam, subject, topic, question,
option_a, option_b, option_c, option_d, answer, explanation`.

## 4. How it works

```
inventory  →  repair  →  family router  →  segmentation  →  region crops
   ↓                                            ↓               ↓
metadata &                             answers / solutions   OCR (fallback)
 pairing                                       ↓               ↓
                                        topic classifier  →  xlsx writer
                                                              ↓
                                            reopen + verify anchors → report
```

* **inventory.py** – identifies every PDF: exam, year, paper, date, shift, code,
  role (paper / key / solution), layout family, whether OCR is needed. Content
  evidence beats the filename, and disagreements are recorded as notes.
* **families/** – one segmentation strategy per layout family:
  * `nta_cbt` – official NTA CBT dumps. The text layer holds *only* metadata;
    the question and every option are raster images. Segmented geometrically
    from the `Question Number / Options :` markers, options anchored on their
    artwork. Each question is printed twice (English + Hindi) — the English
    rendering is chosen by scoring the OCR of both.
  * `text_families` – MathonGo, Career Point, FIITJEE, Aakash and generic
    IIT-JEE / JEE Advanced papers: marker-driven segmentation over a
    geometrically rebuilt line stream (two-column aware, stacked-fraction
    aware).
  * `scanned` – no text layer, or a text layer of undecodable glyphs
    (IIT-JEE 2014): pages are OCR'd, OCR boxes are mapped back to PDF
    coordinates, and the same segmentation runs on them. Crops still come from
    the original page at full resolution.
* **figures.py / assign.py** – find the *artwork* and nothing else. For digital
  PDFs that means raster XObjects plus clusters of vector paths, with fraction
  bars, rules, watermarks and repeating page furniture rejected; for NTA bitmaps
  it means the bands of ink that OCR could not explain as words. Each figure is
  then attached to the field (question / option / explanation) whose text
  brackets it, in its own column.
* **excel.py** – the text is the cell value; a picture is added **only** when
  real artwork was attached to that cell, so a text answer is never duplicated
  as an image and a diagram is never flattened into text. Row height and column
  width grow to fit, aspect ratio is preserved.
* **validate.py** – reopens each workbook and parses its drawing XML directly:
  every picture must be embedded (never linked), anchored to the intended row,
  and in one of the six content columns.

## 5. Text vs image policy

| what is in the PDF | what lands in the cell |
|---|---|
| plain wording, cleanly extracted | text only, no picture |
| wording + a diagram / graph / circuit / structure | wording as text **and** the diagram alone as an image below it |
| an option that is just "10 kΩ" | text only |
| an option that is a graph or a chemical structure | image only |
| maths that cannot be represented faithfully as text | the maths *band* as a tightly cropped image, the surrounding wording still text |

Superscripts and subscripts are rebuilt from span geometry (`10⁻³ kg m⁻¹`,
`R₅`, `y²`), symbol-font private-use code points are mapped back to real
Unicode (`θ ≥ π √ ∫ ∑ →`), and MathType bracket pieces are reassembled instead
of becoming replacement characters. Text is normalised with NFC, never NFKC, so
the reconstructed scripts survive.

## 6. Accuracy policy

The pipeline never invents content.

* `answer` is filled only from a printed answer, key page, or matched solution.
  NTA's own question-paper PDFs contain no key, so those cells stay blank and
  are listed in `manual_review.csv`. (`Possible Answers : 1` in those files is
  the index of the answer slot, not the answer — verified against a worked
  question.)
* `explanation` is only ever extracted, never generated.
* `topic` is assigned from a JEE syllabus taxonomy with weighted evidence and a
  margin requirement; below threshold it becomes `Unclassified (needs review)`.
* Where a formula cannot be represented faithfully as text, the text cell is
  left empty (or the noisy OCR is discarded and flagged) and the high-resolution
  crop carries the content.
* Question numbers are never silently renumbered. When a paper restarts
  numbering per subject, ids are prefixed (`PHY-Q1`, `CHE-Q1`) and flagged.

Common review flags: `topic_needs_review`, `no_authoritative_answer`,
`low_ocr_confidence`, `image_only_cell`, `garbled_text`,
`subject_inferred_by_block`, `language_selection_uncertain`,
`numbering_assigned_by_order_paper_prints_none`.

## 7. Tests

```bash
.venv/bin/python -m pytest tests -q
```

Covers question segmentation (including numbered lines inside solutions,
per-section numbering restarts, instruction blocks), option mapping (inline
grids and stacked fractions), answer normalisation and answer-key matching,
topic classification, and workbook generation — schema, embedded media, anchor
columns, row heights, and the validator's failure path.

## 8. Configuration

All tunables live in `jeepipe/config.py`: crop DPI, OCR DPI, image size caps,
column widths, garble threshold, OCR confidence floor, topic thresholds, scope
switches. No values are hard-coded elsewhere.

## 9. Known limitations

* Tesseract has no maths model. In the NTA papers (2023-2025) the whole question
  is a bitmap, so an equation-only question yields no trustworthy text: the cell
  is left empty and the crop carries the content, flagged `image_only_cell`.
  Chemistry subscripts also OCR imperfectly (`K₂O` → `K,0`), and those cells are
  flagged `low_ocr_confidence`. A local formula model (`pix2tex`) or the
  `tessdata_best` English model would improve this and both remain fully
  offline - say the word and I will wire one in.
* B.Arch / B.Plan drawing papers are skipped by default (`--include-barch`
  processes them, mostly as image-only rows).
* Matrix-match and paragraph-linked JEE Advanced questions are extracted as
  single rows with their full text and crops; their sub-part structure is not
  modelled.
* Hindi renderings are dropped by design; if the English rendering is ever
  ambiguous the question is flagged `language_selection_uncertain`.
