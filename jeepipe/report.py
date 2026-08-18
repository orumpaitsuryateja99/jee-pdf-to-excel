"""Processing + validation report (CSV and XLSX) and the manual-review list."""
from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from .config import CONFIG, IMAGE_COLUMNS

REPORT_FIELDS = [
    "source_pdf", "output_workbook", "exam", "year", "paper", "date", "shift",
    "paper_code", "layout_family", "pdf_pages", "questions_extracted",
    "questions_with_images", "option_images_detected", "option_images_embedded",
    "answers_extracted", "explanations_extracted", "ocr_used",
    "validation_status", "warnings", "questions_needing_review", "failure_reason",
    "extract_seconds", "write_seconds", "validate_seconds", "total_seconds",
    "ocr_calls", "ocr_cache_hits", "ocr_subprocesses",
] + [f"images_detected_{c}" for c in IMAGE_COLUMNS] \
  + [f"images_embedded_{c}" for c in IMAGE_COLUMNS]


def write_csv(rows: list[dict[str, Any]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=REPORT_FIELDS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)


def write_xlsx(rows: list[dict[str, Any]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws.title = "processing_report"
    ws.append(REPORT_FIELDS)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFFFF")
        c.fill = PatternFill("solid", fgColor=CONFIG.header_fill)
        c.alignment = Alignment(wrap_text=True, vertical="center")
    for r in rows:
        ws.append([r.get(k, "") for k in REPORT_FIELDS])
    widths = {"source_pdf": 52, "output_workbook": 46, "warnings": 60,
              "questions_needing_review": 40, "failure_reason": 50}
    for i, name in enumerate(REPORT_FIELDS, start=1):
        ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = widths.get(name, 16)
    ws.freeze_panes = "C2"

    summary = wb.create_sheet("summary")
    ok = sum(1 for r in rows if r.get("validation_status") == "PASS")
    warn = sum(1 for r in rows if r.get("validation_status") == "PASS_WITH_WARNINGS")
    fail = sum(1 for r in rows if str(r.get("validation_status", "")).startswith("FAIL"))
    skipped = sum(1 for r in rows if r.get("validation_status") == "SKIPPED")
    stats = [
        ("papers processed", len(rows)),
        ("validated PASS", ok),
        ("PASS with warnings", warn),
        ("FAILED", fail),
        ("skipped (out of scope)", skipped),
        ("total questions", sum(int(r.get("questions_extracted") or 0) for r in rows)),
        ("total answers", sum(int(r.get("answers_extracted") or 0) for r in rows)),
        ("total explanations", sum(int(r.get("explanations_extracted") or 0) for r in rows)),
        ("papers needing OCR", sum(1 for r in rows if r.get("ocr_used") == "yes")),
    ]
    for k, v in stats:
        summary.append([k, v])
    summary.column_dimensions["A"].width = 30
    wb.save(path)


REVIEW_FIELDS = ["source_pdf", "question_id", "pdf_pages", "reason"]


def write_review(rows: list[dict[str, Any]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=REVIEW_FIELDS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)
