"""Scanned / corrupt-text-layer papers: OCR the page, then reuse the generic
marker segmentation over the OCR line stream (OCR boxes are mapped back to PDF
points, so crops are still taken from the original vector/raster page at full
resolution - never from the OCR bitmap).
"""
from __future__ import annotations

from ..config import CONFIG
from ..model import PaperMeta, Question
from ..ocr import ocr_page_lines, tesseract_available
from ..assign import assign_figures, fill_empty_fields_with_crops
from ..figures import bitmap_figures, px_box_to_pdf
from .text_families import best_spec, find_answer_key_text, parse_answer_key_block


def extract(doc, meta: PaperMeta) -> tuple[list[Question], list[str]]:
    warnings: list[str] = []
    if not tesseract_available():
        return [], ["OCR required but tesseract is unavailable"]

    lines = []
    confs = []
    figures: dict[int, list[tuple[float, float, float, float]]] = {}
    for i in range(len(doc)):
        page_lines, conf, png, words = ocr_page_lines(doc, i, with_artifacts=True)
        lines.extend(page_lines)
        if png and words:
            boxes, _kept = bitmap_figures(png, words)
            figures[i] = [px_box_to_pdf(b, (0.0, 0.0), CONFIG.ocr_dpi) for b in boxes]
        if conf >= 0:
            confs.append(conf)
    mean_conf = sum(confs) / len(confs) if confs else -1.0
    warnings.append(f"OCR used (mean word confidence {mean_conf:.1f})")
    if mean_conf >= 0 and mean_conf < CONFIG.ocr_min_conf:
        warnings.append("low OCR confidence - all questions flagged for review")

    name, questions = best_spec(lines, ["generic_text", "memory_based", "mathongo"],
                                meta.subject_scope)
    warnings.append(f"OCR segmentation used the '{name}' layout spec")
    for q in questions:
        q.question.from_ocr = True
        q.flag("ocr_extracted")
        if mean_conf >= 0 and mean_conf < CONFIG.ocr_min_conf:
            q.flag("low_ocr_confidence")
        for f in q.options.values():
            f.from_ocr = True
        q.explanation.from_ocr = True

    assigned, unassigned = assign_figures(questions, figures)
    if assigned or unassigned:
        warnings.append(f"scanned artwork: {assigned} attached, {unassigned} unattributed")

    # OCR cannot read stacked fractions or nested radicals at all, so any cell
    # left empty gets a crop of the space the paper printed it in.
    page_h = 792.0
    try:
        page_h = doc.page(0).rect.height
    except Exception:  # noqa: BLE001
        pass
    filled = fill_empty_fields_with_crops(questions, page_height=page_h)
    if filled:
        warnings.append(f"{filled} cells OCR could not read were embedded as crops")
    # Never paste an inseparable options block into the question cell.  That
    # destroys field ownership. Missing options remain empty + reviewable until
    # their own text/image boundary can be recovered confidently.

    key = parse_answer_key_block(find_answer_key_text(doc, last_n=3))
    if key:
        hits = 0
        for q in questions:
            if not q.answer and q.number in key:
                q.answer = key[q.number]
                q.answer_source = "answer key page (OCR, same PDF)"
                q.flag("answer_from_ocr_key")
                hits += 1
        warnings.append(f"OCR answer key matched {hits} questions")
    return questions, warnings
