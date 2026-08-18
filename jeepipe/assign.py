"""Decide which detected figure belongs to which cell.

A figure belongs to the field whose text it sits inside or immediately after,
within the vertical span of its own question and its own column.  Figures that
cannot be attributed with confidence are reported rather than attached to a
neighbouring question.
"""
from __future__ import annotations

import re

from .figures import Box
from .model import Question, Region

FIELD_ORDER = ["question", "option_a", "option_b", "option_c", "option_d", "explanation"]


def _slots(questions: list[Question]) -> list[dict]:
    """Ordered (question, field) slots with their page/column/y extent."""
    slots: list[dict] = []
    for qi, q in enumerate(questions):
        for name in FIELD_ORDER:
            geo = q.geometry.get(name) or []
            if not geo:
                continue
            by_key: dict[tuple[int, int], list[tuple[float, float, float, float]]] = {}
            for entry in geo:
                page, column, y0, y1 = entry[0], entry[1], entry[2], entry[3]
                x0 = entry[4] if len(entry) > 4 else None
                x1 = entry[5] if len(entry) > 5 else None
                by_key.setdefault((page, column), []).append((y0, y1, x0, x1))
            for (page, column), spans in by_key.items():
                xs0 = [s[2] for s in spans if s[2] is not None]
                xs1 = [s[3] for s in spans if s[3] is not None]
                slots.append({
                    "q_index": qi, "question": q, "field": name,
                    "page": page, "column": column,
                    "y0": min(s[0] for s in spans), "y1": max(s[1] for s in spans),
                    "x0": min(xs0) if xs0 else None,
                    "x1": max(xs1) if xs1 else None,
                })
    slots.sort(key=lambda s: (s["page"], s["column"], s["y0"]))
    return slots


def assign_figures(questions: list[Question], figures: dict[int, list[Box]],
                   column_split: float | None = None) -> tuple[int, int]:
    """Attach figures to fields. Returns (assigned, unassigned)."""
    slots = _slots(questions)
    if not slots:
        return 0, sum(len(v) for v in figures.values())
    assigned = unassigned = 0

    for page, boxes in figures.items():
        page_slots = [s for s in slots if s["page"] == page]
        for box in boxes:
            cx = (box[0] + box[2]) / 2
            cy = (box[1] + box[3]) / 2
            column = 0
            if column_split:
                column = 0 if cx < column_split else 1
            candidates = [s for s in page_slots if s["column"] == column] or page_slots
            if not candidates:
                unassigned += 1
                continue

            # Score ownership in both dimensions.  The previous first-match
            # vertical rule attached four same-row option diagrams to whichever
            # option happened to appear first.  X overlap/proximity now separates
            # horizontal and 2x2 option grids while Y distance keeps questions
            # on the same page from stealing one another's artwork.
            scored = []
            bw = max(1.0, box[2] - box[0])
            bh = max(1.0, box[3] - box[1])
            for s in candidates:
                sx0 = s["x0"] if s["x0"] is not None else box[0]
                sx1 = s["x1"] if s["x1"] is not None else box[2]
                x_overlap = max(0.0, min(box[2], sx1 + 12) - max(box[0], sx0 - 12)) / bw
                y_overlap = max(0.0, min(box[3], s["y1"] + 8) -
                                max(box[1], s["y0"] - 8)) / bh
                sx = (sx0 + sx1) / 2
                sy = (s["y0"] + s["y1"]) / 2
                x_dist = abs(cx - sx) / max(30.0, bw + (sx1 - sx0))
                y_dist = abs(cy - sy) / max(24.0, bh + (s["y1"] - s["y0"]))
                # Strongly prefer containment/overlap, then nearest 2D slot.
                score = 3.0 * x_overlap + 4.0 * y_overlap - x_dist - 1.5 * y_dist
                if cy >= s["y1"]:
                    score += max(0.0, 0.8 - (cy - s["y1"]) / 75.0)
                scored.append((score, s))
            scored.sort(key=lambda pair: pair[0], reverse=True)
            target = scored[0][1] if scored and scored[0][0] > -1.4 else None
            ambiguous = (len(scored) > 1 and target is not None and
                         scored[0][0] - scored[1][0] < 0.18)

            if target is None:
                unassigned += 1
                continue

            q: Question = target["question"]
            if ambiguous:
                q.flag(f"image_assignment_uncertain:{target['field']}")
            region = Region(page, box[0], box[1], box[2], box[3])
            field = q.question if target["field"] == "question" else (
                q.explanation if target["field"] == "explanation"
                else q.options.get(target["field"].split("_")[-1].upper()))
            if field is None:
                unassigned += 1
                continue
            if region not in field.regions:
                field.regions.append(region)
            assigned += 1
    return assigned, unassigned


def fill_empty_fields_with_crops(questions: list[Question],
                                 page_height: float = 792.0) -> int:
    """Give a crop to any cell that has geometry but ended up with no content.

    Stacked fractions and nested radicals defeat OCR completely: the option
    marker "(3)" is read, the maths beside and below it is not.  That leaves a
    cell that is empty in the workbook even though the paper clearly printed an
    option there.  The recorded geometry says where the option started, and the
    next field says where it ended, so the space between them is cropped and
    embedded - the reader sees the real option instead of a blank.
    """
    slots = _slots(questions)
    by_key: dict[tuple[int, int], list[dict]] = {}
    for s in slots:
        by_key.setdefault((s["page"], s["column"]), []).append(s)
    for group in by_key.values():
        group.sort(key=lambda s: s["y0"])

    filled = 0
    for group in by_key.values():
        for i, slot in enumerate(group):
            q: Question = slot["question"]
            name = slot["field"]
            field = q.question if name == "question" else (
                q.explanation if name == "explanation"
                else q.options.get(name.split("_")[-1].upper()))
            if field is None or field.text.strip() or field.regions:
                continue
            # end at the next field on this page/column, else the page bottom
            y_end = group[i + 1]["y0"] if i + 1 < len(group) else min(
                slot["y1"] + 90.0, page_height - 30.0)
            y_end = max(y_end, slot["y1"] + 6.0)
            x0, x1 = slot.get("x0"), slot.get("x1")
            if x0 is None or x1 is None:
                continue
            field.regions.append(Region(slot["page"], x0, slot["y0"] - 2.0,
                                        x1, y_end - 1.0))
            field.flags.append("unreadable_text_replaced_with_crop")
            q.flag("option_or_stem_recovered_as_image")
            filled += 1
    return filled


def attach_unreadable_option_blocks(questions: list[Question],
                                    page_height: float = 792.0) -> int:
    """Crop the whole options block when its options could not be separated.

    On scanned papers whose options are stacked fractions, OCR often fails to
    read even the "(1)" labels, so there is no per-option geometry to crop and
    the row would ship with four blank option cells.  The area between the end
    of the stem and the start of the next question is exactly the options
    block, so it is attached to the question cell and flagged - the student
    still sees every option, and the report says the split was not possible.
    """
    slots = _slots(questions)
    by_key: dict[tuple[int, int], list[dict]] = {}
    for s in slots:
        by_key.setdefault((s["page"], s["column"]), []).append(s)
    for group in by_key.values():
        group.sort(key=lambda s: s["y0"])

    attached = 0
    for q in questions:
        readable = [f for f in q.options.values() if f.text.strip() or f.regions]
        if len(q.options) >= 4 and len(readable) == len(q.options):
            continue
        if q.qtype != "MCQ":
            continue
        stem_geo = q.geometry.get("question") or []
        if not stem_geo:
            continue
        page, column = stem_geo[0][0], stem_geo[0][1]
        same = [g for g in stem_geo if g[0] == page and g[1] == column]
        if not same:
            continue
        # start below the last line of real wording; OCR debris from the
        # options (loose fraction digits) must not push the crop past them
        texty = [g for g in same if len(g) > 6 and g[6]]
        stem_bottom = max(g[3] for g in (texty or same))
        group = by_key.get((page, column), [])
        later = [s for s in group
                 if s["y0"] > stem_bottom + 1 and s["question"] is not q]
        y_end = min((s["y0"] for s in later), default=page_height - 30.0)
        own_later = [s for s in group if s["question"] is q and s["y1"] > stem_bottom]
        if own_later:
            y_end = max(y_end, max(s["y1"] for s in own_later))
        y_end = min(y_end, page_height - 24.0)
        if y_end - stem_bottom < 12:
            continue
        xs0 = [g[4] for g in same if len(g) > 4 and g[4] is not None]
        xs1 = [g[5] for g in same if len(g) > 5 and g[5] is not None]
        if not xs0 or not xs1:
            continue
        region = Region(page, min(xs0), stem_bottom + 1.0, max(xs1), y_end - 1.0)
        if region not in q.question.regions:
            q.question.regions.append(region)
        q.flag("options_not_separable_embedded_with_question")
        attached += 1
    return attached


def drop_typography(figures: dict[int, list[Box]], lines) -> dict[int, list[Box]]:
    """Remove 'figures' that are really maths typography.

    Radicals, big brackets and matrix rules are vector paths too.  A box that
    overlaps a line of ordinary prose on the same baseline is typography, not a
    diagram.
    """
    by_page: dict[int, list] = {}
    for ln in lines:
        by_page.setdefault(ln.page, []).append(ln)
    out: dict[int, list[Box]] = {}
    for page, boxes in figures.items():
        keep = []
        for box in boxes:
            bx0, by0, bx1, by1 = box
            box_h = by1 - by0
            prose_overlap = False
            covered_text = []
            for ln in by_page.get(page, []):
                overlap = min(by1, ln.y1) - max(by0, ln.y0)
                x_overlap = min(bx1, ln.x1) - max(bx0, ln.x0)
                if overlap > 0 and x_overlap > 0:
                    covered_text.append(ln.text.strip())
                if len(ln.text.strip()) >= 14 and \
                        overlap > 0.55 * min(box_h, ln.y1 - ln.y0) and \
                        x_overlap > 0.5 * (bx1 - bx0):
                    prose_overlap = True
                    break
            # Short raster/vector bands that have a matching PDF text layer are
            # formula typography or an option row, not an attached picture.
            # Real structures/graphs generally have little or no extractable
            # text in the same rectangle; tables are normally taller and remain.
            meaningful = "".join(c for t in covered_text for c in t if c.isalnum())
            inline_typography = box_h <= 72 and len(meaningful) >= 2
            option_row = box_h <= 90 and sum(
                1 for t in covered_text if re.search(
                    r"(?:\([A-D1-4]\)|\b[A-D]\))", t)) >= 2
            if not prose_overlap and not inline_typography and not option_row:
                keep.append(box)
        out[page] = keep
    return out
