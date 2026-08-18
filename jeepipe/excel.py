"""Workbook generation: one .xlsx per question-paper PDF, with images embedded
inside the very cell whose content they belong to.

Excel cannot store a picture *as* a cell value, so we do the only faithful
thing: the text stays the editable cell value, and the picture is anchored to
the same cell with a vertical offset that clears the text.  Row height and
column width are then grown so both are visible.  All image bytes are stored
inside the .xlsx (openpyxl embeds the stream), so the file stays self-contained
when copied to another machine.
"""
from __future__ import annotations

import io
import logging
from pathlib import Path
from typing import Optional

from openpyxl import Workbook
from openpyxl.drawing.image import Image as XLImage
from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, OneCellAnchor
from openpyxl.drawing.xdr import XDRPositiveSize2D
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.utils.units import pixels_to_EMU
from PIL import Image as PILImage

from .config import CONFIG, IMAGE_COLUMNS, SCHEMA_COLUMNS
from .model import Field, PaperResult, Question, Region

log = logging.getLogger(__name__)

PX_PER_CHAR = 7.0
PT_PER_PX = 0.75
TEXT_LINE_PT = 12.0


def col_width_px(col: str) -> int:
    return int(CONFIG.col_widths.get(col, 20) * PX_PER_CHAR) + 5


def _render_field_png(doc, field: Field, target_px: int) -> Optional[tuple[bytes, int, int]]:
    """Render every region of a field and stack them vertically into one PNG."""
    tiles: list[PILImage.Image] = []
    for region in field.regions:
        png = doc.render_region(region)
        if not png:
            continue
        try:
            img = PILImage.open(io.BytesIO(png)).convert("RGB")
        except Exception:  # noqa: BLE001
            continue
        if img.width < CONFIG.min_meaningful_img_px or img.height < CONFIG.min_meaningful_img_px:
            continue
        tiles.append(img)
    if not tiles:
        return None
    width = max(t.width for t in tiles)
    total_h = sum(t.height for t in tiles) + 4 * (len(tiles) - 1)
    canvas = PILImage.new("RGB", (width, total_h), "white")
    y = 0
    for t in tiles:
        canvas.paste(t, (0, y))
        y += t.height + 4

    # scale to fit the cell, preserving aspect ratio
    scale = min(target_px / canvas.width, 1.0)
    max_h = CONFIG.max_img_height_px
    if canvas.height * scale > max_h:
        scale = max_h / canvas.height
    new_w = max(1, int(canvas.width * scale))
    new_h = max(1, int(canvas.height * scale))
    if scale < 1.0:
        canvas = canvas.resize((new_w, new_h), PILImage.LANCZOS)
    buf = io.BytesIO()
    canvas.save(buf, format="PNG", optimize=True)
    return buf.getvalue(), new_w, new_h


def _text_height_pt(text: str, col: str) -> float:
    if not text:
        return 0.0
    width_chars = max(8, CONFIG.col_widths.get(col, 20))
    lines = 0
    for para in text.split("\n"):
        lines += max(1, (len(para) // width_chars) + 1)
    return min(lines, 24) * TEXT_LINE_PT


def _should_embed(field: Field, policy: str) -> bool:
    """Embed exactly what the extractor attached as artwork.

    `Field.regions` holds figures only (diagrams, graphs, structures), or - when
    the text could not be recovered at all - the crop that stands in for it.  A
    cell whose text was extracted cleanly and that has no artwork gets no image,
    so text is never duplicated as a picture.
    """
    return bool(field.regions)


def write_workbook(result: PaperResult, doc, out_path: Path,
                   crop_policy: str = "always") -> dict:
    """Write one workbook. Returns per-paper image statistics."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws.title = "questions"

    header_font = Font(bold=True, color="FFFFFFFF")
    fill = PatternFill("solid", fgColor=CONFIG.header_fill)
    for i, name in enumerate(SCHEMA_COLUMNS, start=1):
        c = ws.cell(row=1, column=i, value=name)
        c.font = header_font
        c.fill = fill
        c.alignment = Alignment(horizontal="center", vertical="center")
        ws.column_dimensions[get_column_letter(i)].width = CONFIG.col_widths.get(name, 20)
    ws.row_dimensions[1].height = 20
    ws.freeze_panes = CONFIG.freeze_panes

    stats = {f"detected_{c}": 0 for c in IMAGE_COLUMNS}
    stats.update({f"embedded_{c}": 0 for c in IMAGE_COLUMNS})
    stats["image_failures"] = []

    meta = result.meta
    row = 2
    for q in result.questions:
        values = {
            "question_id": q.question_id,
            "year": meta.year,
            "exam": meta.exam,
            "subject": q.subject,
            "topic": q.topic,
            "question": q.question.text,
            "option_a": q.options.get("A", Field()).text,
            "option_b": q.options.get("B", Field()).text,
            "option_c": q.options.get("C", Field()).text,
            "option_d": q.options.get("D", Field()).text,
            "answer": q.answer,
            "explanation": q.explanation.text,
        }
        fields = {
            "question": q.question,
            "option_a": q.options.get("A"),
            "option_b": q.options.get("B"),
            "option_c": q.options.get("C"),
            "option_d": q.options.get("D"),
            "explanation": q.explanation,
        }
        for i, name in enumerate(SCHEMA_COLUMNS, start=1):
            cell = ws.cell(row=row, column=i, value=values.get(name))
            cell.alignment = Alignment(wrap_text=True, vertical="top")

        row_h = 18.0
        for col_name, field in fields.items():
            if field is None or not field.has_content():
                continue
            col_idx = SCHEMA_COLUMNS.index(col_name)
            text_h = _text_height_pt(values.get(col_name) or "", col_name)
            img_h_pt = 0.0
            if field.regions:
                stats[f"detected_{col_name}"] += 1
            if _should_embed(field, crop_policy):
                rendered = _render_field_png(doc, field, col_width_px(col_name) - 8)
                if rendered:
                    png, w_px, h_px = rendered
                    xl = XLImage(io.BytesIO(png))
                    xl.width, xl.height = w_px, h_px
                    marker = AnchorMarker(col=col_idx, colOff=pixels_to_EMU(3),
                                          row=row - 1,
                                          rowOff=pixels_to_EMU(int(text_h / PT_PER_PX) + 3))
                    xl.anchor = OneCellAnchor(
                        _from=marker,
                        ext=XDRPositiveSize2D(pixels_to_EMU(w_px), pixels_to_EMU(h_px)))
                    ws.add_image(xl)
                    stats[f"embedded_{col_name}"] += 1
                    img_h_pt = h_px * PT_PER_PX + 6
                else:
                    stats["image_failures"].append(f"{q.question_id}:{col_name}")
                    q.flag(f"image_render_failed:{col_name}")
            row_h = max(row_h, text_h + img_h_pt + 8)
        ws.row_dimensions[row].height = min(row_h, CONFIG.max_row_height_pt)
        row += 1

    _write_meta_sheet(wb, result, stats)
    _write_review_sheet(wb, result)
    wb.save(out_path)
    return stats


def _write_meta_sheet(wb: Workbook, result: PaperResult, stats: dict) -> None:
    ws = wb.create_sheet("paper_metadata")
    m = result.meta
    rows = [
        ("source_pdf", m.rel_path), ("sha1", m.sha1), ("exam", m.exam),
        ("year", m.year), ("folder_year", m.folder_year), ("paper", m.paper),
        ("subject_scope", m.subject_scope), ("session", m.session),
        ("date", m.date), ("shift", m.shift), ("paper_code", m.paper_code),
        ("language", m.language), ("layout_family", m.family), ("role", m.role),
        ("pdf_pages", m.pages), ("ocr_used", "yes" if result.ocr_used else "no"),
        ("pdf_repaired", "yes" if m.repaired else "no"),
        ("questions_extracted", len(result.questions)),
        ("answers_extracted", sum(1 for q in result.questions if q.answer)),
        ("explanations_extracted", sum(1 for q in result.questions if q.explanation.text or q.explanation.regions)),
        ("notes", "; ".join(m.notes)),
        ("warnings", "; ".join(result.warnings)),
    ]
    for k in IMAGE_COLUMNS:
        rows.append((f"images_detected_{k}", stats.get(f"detected_{k}", 0)))
        rows.append((f"images_embedded_{k}", stats.get(f"embedded_{k}", 0)))
    for i, (k, v) in enumerate(rows, start=1):
        ws.cell(row=i, column=1, value=k).font = Font(bold=True)
        ws.cell(row=i, column=2, value=v)
    ws.column_dimensions["A"].width = 28
    ws.column_dimensions["B"].width = 90


def _write_review_sheet(wb: Workbook, result: PaperResult) -> None:
    ws = wb.create_sheet("manual_review")
    ws.append(["question_id", "pages", "flags", "reason"])
    for c in ws[1]:
        c.font = Font(bold=True)
    for q in result.questions:
        reasons = list(q.flags)
        for name, f in [("question", q.question), ("explanation", q.explanation),
                        *[(f"option_{k.lower()}", v) for k, v in q.options.items()]]:
            for fl in f.flags:
                reasons.append(f"{name}:{fl}")
        if not q.question.text.strip() and not q.question.regions:
            reasons.append("empty_question")
        if q.qtype == "MCQ" and len(q.options) < 4:
            reasons.append(f"only_{len(q.options)}_options")
        if not q.answer:
            reasons.append("no_authoritative_answer")
        if reasons:
            ws.append([q.question_id,
                       ",".join(str(p + 1) for p in q.pages),
                       ";".join(sorted(set(q.flags))),
                       "; ".join(sorted(set(reasons)))])
    for col, width in (("A", 12), ("B", 14), ("C", 40), ("D", 90)):
        ws.column_dimensions[col].width = width
