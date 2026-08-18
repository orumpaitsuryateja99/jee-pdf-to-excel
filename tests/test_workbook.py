"""Workbook generation: schema, embedded images, anchors and validation."""
from __future__ import annotations

import zipfile
from pathlib import Path

import pymupdf
import pytest
from openpyxl import load_workbook

from jeepipe.config import SCHEMA_COLUMNS
from jeepipe.excel import write_workbook
from jeepipe.model import Field, PaperMeta, PaperResult, Question, Region
from jeepipe.pdfio import PdfDoc
from jeepipe.validate import validate_workbook


@pytest.fixture()
def sample_pdf(tmp_path: Path) -> Path:
    """A tiny two-page PDF with drawn 'figures' so crops have real content."""
    path = tmp_path / "sample.pdf"
    doc = pymupdf.open()
    for page_no in range(2):
        page = doc.new_page(width=595, height=842)
        page.insert_text((60, 80), f"1. Question text on page {page_no + 1}", fontsize=12)
        page.draw_rect(pymupdf.Rect(60, 100, 300, 220), color=(0, 0, 0), width=1.5)
        page.insert_text((70, 160), "figure", fontsize=14)
        for i, y in enumerate((260, 320, 380, 440)):
            page.insert_text((60, y), f"({i + 1}) option {i + 1}", fontsize=11)
            page.draw_circle(pymupdf.Point(200, y - 5), 12, color=(0, 0, 0), width=1.2)
    doc.save(path)
    doc.close()
    return path


def build_result(meta: PaperMeta) -> PaperResult:
    q = Question(number="1", question_id="Q1", subject="Physics", topic="Kinematics")
    q.question = Field(text="Question text on page 1",
                       regions=[Region(0, 55, 70, 320, 225)])
    for i, label in enumerate("ABCD"):
        y = (260, 320, 380, 440)[i]
        q.options[label] = Field(text=f"option {i + 1}",
                                 regions=[Region(0, 55, y - 20, 320, y + 8)])
    q.answer = "B"
    q.explanation = Field(text="because ...", regions=[Region(1, 55, 70, 320, 225)])

    q2 = Question(number="2", question_id="Q2", subject="Chemistry", topic="Equilibrium")
    q2.question = Field(text="A text-only question with no artwork")
    q2.answer = "12"
    return PaperResult(meta=meta, questions=[q, q2])


def test_workbook_schema_and_embedded_images(sample_pdf: Path, tmp_path: Path):
    meta = PaperMeta(path=str(sample_pdf), rel_path="JEE_2024/sample.pdf",
                     year=2024, exam="JEE Main", family="generic_text", pages=2,
                     sha1="deadbeef")
    result = build_result(meta)
    out = tmp_path / "out.xlsx"
    with PdfDoc(sample_pdf) as doc:
        stats = write_workbook(result, doc, out, crop_policy="always")

    wb = load_workbook(out)
    ws = wb["questions"]
    assert [c.value for c in ws[1]] == SCHEMA_COLUMNS
    assert ws.max_row == 3                         # header + 2 questions
    assert ws.cell(row=2, column=1).value == "Q1"
    assert ws.cell(row=2, column=SCHEMA_COLUMNS.index("answer") + 1).value == "B"
    assert ws.cell(row=2, column=SCHEMA_COLUMNS.index("option_b") + 1).value == "option 2"
    assert "paper_metadata" in wb.sheetnames and "manual_review" in wb.sheetnames

    # every declared image really is inside the package
    with zipfile.ZipFile(out) as z:
        media = [n for n in z.namelist() if n.startswith("xl/media/")]
    assert len(media) == 6                          # question + 4 options + explanation
    assert stats["embedded_question"] == 1
    assert stats["embedded_option_c"] == 1
    assert stats["embedded_explanation"] == 1


def test_images_are_anchored_to_their_own_column(sample_pdf: Path, tmp_path: Path):
    meta = PaperMeta(path=str(sample_pdf), rel_path="JEE_2024/sample.pdf",
                     year=2024, exam="JEE Main", family="generic_text", pages=2,
                     sha1="deadbeef")
    result = build_result(meta)
    out = tmp_path / "out.xlsx"
    with PdfDoc(sample_pdf) as doc:
        stats = write_workbook(result, doc, out, crop_policy="always")

    from jeepipe.validate import _anchored_images
    anchors, problems = _anchored_images(out)
    assert problems == []
    cols = sorted(c for c, _r in anchors)
    expected = sorted(SCHEMA_COLUMNS.index(n) for n in
                      ["question", "option_a", "option_b", "option_c", "option_d",
                       "explanation"])
    assert cols == expected
    assert all(row == 1 for _c, row in anchors)     # all belong to question 1 (row index 1)

    vr = validate_workbook(out, result, stats)
    assert vr.ok, vr.errors
    assert vr.images_embedded["option_a"] == 1


def test_validation_fails_when_a_detected_image_is_missing(sample_pdf: Path, tmp_path: Path):
    meta = PaperMeta(path=str(sample_pdf), rel_path="x.pdf", year=2024,
                     exam="JEE Main", family="generic_text", pages=2, sha1="d")
    result = build_result(meta)
    out = tmp_path / "out.xlsx"
    with PdfDoc(sample_pdf) as doc:
        stats = write_workbook(result, doc, out, crop_policy="always")
    stats["detected_option_a"] = 5                  # pretend more artwork was found
    stats["embedded_option_a"] = 5
    vr = validate_workbook(out, result, stats)
    assert not vr.ok
    assert any("option_a" in e for e in vr.errors)


def test_row_heights_grow_for_image_rows(sample_pdf: Path, tmp_path: Path):
    meta = PaperMeta(path=str(sample_pdf), rel_path="x.pdf", year=2024,
                     exam="JEE Main", family="generic_text", pages=2, sha1="d")
    result = build_result(meta)
    out = tmp_path / "out.xlsx"
    with PdfDoc(sample_pdf) as doc:
        write_workbook(result, doc, out, crop_policy="always")
    ws = load_workbook(out)["questions"]
    assert ws.row_dimensions[2].height > 60
