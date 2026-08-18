"""Post-generation validation.

Two independent checks:

1. `openpyxl.load_workbook` must succeed (a proxy for "Excel opens it without a
   repair warning").
2. The .xlsx is opened as a zip and its drawing XML parsed directly, so we can
   assert that every picture is (a) really embedded in the package, (b) anchored
   to the intended row and column, and (c) not an external link.
"""
from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree as ET

from openpyxl import load_workbook

from .config import IMAGE_COLUMNS, SCHEMA_COLUMNS
from .model import PaperResult

NS = {
    "xdr": "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "pr": "http://schemas.openxmlformats.org/package/2006/relationships",
    "main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
}


@dataclass
class ValidationResult:
    ok: bool = True
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    images_embedded: dict[str, int] = field(default_factory=dict)
    rows: int = 0

    def fail(self, msg: str) -> None:
        self.ok = False
        if msg not in self.errors:
            self.errors.append(msg)

    def warn(self, msg: str) -> None:
        if msg not in self.warnings:
            self.warnings.append(msg)


def _norm_part(target: str) -> str:
    """Normalise an OPC relationship target to a zip member name."""
    t = target.replace("\\", "/")
    if t.startswith("/"):
        return t.lstrip("/")
    if t.startswith("../"):
        return "xl/" + t[3:]
    if t.startswith("xl/"):
        return t
    return "xl/" + t


def _anchor_details(path: Path) -> tuple[list[dict], list[str]]:
    """Anchors with geometry: col, row, offsets and extent (all in pixels)."""
    details: list[dict] = []
    problems: list[str] = []
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        rels_name = "xl/worksheets/_rels/sheet1.xml.rels"
        if rels_name not in names:
            return details, problems
        rels = ET.fromstring(z.read(rels_name))
        drawing_target = None
        for rel in rels.findall("pr:Relationship", NS):
            if rel.get("Type", "").endswith("/drawing"):
                drawing_target = _norm_part(rel.get("Target", ""))
        if not drawing_target or drawing_target not in names:
            return details, problems
        drawing = ET.fromstring(z.read(drawing_target))
        for anchor in list(drawing):
            frm = anchor.find("xdr:from", NS)
            ext = anchor.find("xdr:ext", NS)
            if frm is None:
                continue
            def _num(tag: str, default: int = 0) -> int:
                el = frm.find(f"xdr:{tag}", NS)
                return int(el.text) if el is not None and el.text else default
            details.append({
                "col": _num("col"), "row": _num("row"),
                "col_off_px": _num("colOff") / 9525.0, "row_off_px": _num("rowOff") / 9525.0,
                "w_px": (int(ext.get("cx")) / 9525.0) if ext is not None else 0.0,
                "h_px": (int(ext.get("cy")) / 9525.0) if ext is not None else 0.0,
            })
    return details, problems


def _anchored_images(path: Path) -> tuple[list[tuple[int, int]], list[str]]:
    """Return [(col, row)] anchors for sheet1 plus a list of problems."""
    problems: list[str] = []
    anchors: list[tuple[int, int]] = []
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        rels_name = "xl/worksheets/_rels/sheet1.xml.rels"
        if rels_name not in names:
            return anchors, problems
        rels = ET.fromstring(z.read(rels_name))
        drawing_target = None
        for rel in rels.findall("pr:Relationship", NS):
            if rel.get("Type", "").endswith("/drawing"):
                drawing_target = _norm_part(rel.get("Target", ""))
        if not drawing_target:
            return anchors, problems
        if drawing_target not in names:
            problems.append(f"drawing part missing: {drawing_target}")
            return anchors, problems
        drawing = ET.fromstring(z.read(drawing_target))
        d_rels_name = drawing_target.replace("drawings/", "drawings/_rels/") + ".rels"
        media_for_rid: dict[str, str] = {}
        if d_rels_name in names:
            d_rels = ET.fromstring(z.read(d_rels_name))
            for rel in d_rels.findall("pr:Relationship", NS):
                target = rel.get("Target", "")
                if rel.get("TargetMode") == "External" or target.startswith(("http", "file:")):
                    problems.append(f"external image link: {target}")
                media_for_rid[rel.get("Id")] = _norm_part(target)
        for anchor in list(drawing):
            frm = anchor.find("xdr:from", NS)
            if frm is None:
                continue
            col = int(frm.find("xdr:col", NS).text)
            row = int(frm.find("xdr:row", NS).text)
            anchors.append((col, row))
            blip = anchor.find(".//a:blip", NS)
            if blip is None:
                problems.append(f"anchor at ({col},{row}) has no picture data")
                continue
            rid = blip.get(f"{{{NS['r']}}}embed")
            if not rid:
                problems.append(f"anchor at ({col},{row}) uses a linked, not embedded, image")
                continue
            media = media_for_rid.get(rid)
            if not media or media not in names:
                problems.append(f"anchor at ({col},{row}) references missing media {media}")
    return anchors, problems


def validate_workbook(path: Path, result: PaperResult, stats: dict) -> ValidationResult:
    vr = ValidationResult()
    if not path.exists():
        vr.fail("workbook not written")
        return vr

    try:
        wb = load_workbook(path)
    except Exception as exc:  # noqa: BLE001
        vr.fail(f"workbook does not reopen cleanly: {exc}")
        return vr

    ws = wb["questions"]
    header = [c.value for c in ws[1]]
    if header != SCHEMA_COLUMNS:
        vr.fail(f"header mismatch: {header}")
    vr.rows = ws.max_row - 1
    if vr.rows != len(result.questions):
        vr.fail(f"row count {vr.rows} != extracted questions {len(result.questions)}")

    seen_ids: dict[str, int] = {}
    fragmented = 0
    missing_options = 0
    leakage_rows = 0
    for r in range(2, ws.max_row + 1):
        qid = ws.cell(row=r, column=1).value
        qtext = ws.cell(row=r, column=SCHEMA_COLUMNS.index("question") + 1).value
        if not qid:
            vr.fail(f"row {r}: missing question_id")
        elif qid in seen_ids:
            vr.fail(f"duplicate question_id {qid} (rows {seen_ids[qid]} and {r})")
        else:
            seen_ids[qid] = r
        if not qtext:
            q = result.questions[r - 2] if r - 2 < len(result.questions) else None
            if q is not None and q.question.regions:
                vr.warn(f"row {r}: question text empty (image-only cell)")
            else:
                vr.fail(f"row {r}: empty question cell")
        q = result.questions[r - 2] if r - 2 < len(result.questions) else None
        if q is not None and q.qtype == "MCQ":
            empty = [label for label in "ABCD"
                     if label not in q.options or not q.options[label].has_content()]
            if empty:
                missing_options += 1
                vr.warn(f"row {r}: missing option content {','.join(empty)}")
        for col in ("question", "explanation"):
            value = ws.cell(row=r, column=SCHEMA_COLUMNS.index(col) + 1).value or ""
            if len(value) < 180 and value.count("\n") >= 8:
                fragmented += 1
                break
        explanation = str(ws.cell(
            row=r, column=SCHEMA_COLUMNS.index("explanation") + 1).value or "")
        # These strings are document/next-question boundaries, never part of a
        # worked solution.  Their presence proves that segmentation leaked.
        if re.search(r"paragraph\s+for\s+questions?|JEE\s*\(?ADVANCED\)?.*PCM-?\s*\d+",
                     explanation, re.I):
            leakage_rows += 1
            vr.fail(f"row {r}: explanation contains a question/header boundary")

    anchors, problems = _anchored_images(path)
    for p in problems:
        vr.fail(p)

    by_col: dict[int, int] = {}
    for col, row in anchors:
        by_col[col] = by_col.get(col, 0) + 1
        if row < 1 or row > ws.max_row - 1:
            vr.fail(f"image anchored outside the data rows (row index {row})")
        name = SCHEMA_COLUMNS[col] if 0 <= col < len(SCHEMA_COLUMNS) else f"col{col}"
        if name not in IMAGE_COLUMNS:
            vr.fail(f"image anchored to non-content column '{name}'")

    for name in IMAGE_COLUMNS:
        idx = SCHEMA_COLUMNS.index(name)
        embedded = by_col.get(idx, 0)
        vr.images_embedded[name] = embedded
        expected = stats.get(f"embedded_{name}", 0)
        if embedded != expected:
            vr.fail(f"{name}: {expected} images written but {embedded} anchored in the file")
        detected = stats.get(f"detected_{name}", 0)
        if detected and embedded == 0:
            vr.fail(f"{name}: {detected} content regions detected but none embedded")

    # row heights / column widths must actually show the images
    short_rows = 0
    overflow = 0
    details, _p = _anchor_details(path)
    for d in details:
        dim = ws.row_dimensions.get(d["row"] + 1)
        height_pt = (dim.height if dim is not None and dim.height else 0)
        if height_pt < 30:
            short_rows += 1
        col_letter = ws.cell(row=1, column=d["col"] + 1).column_letter
        cd = ws.column_dimensions.get(col_letter)
        width_px = ((cd.width if cd is not None and cd.width else 8) * 7.0) + 5
        if (d["col_off_px"] + d["w_px"]) > width_px + 2 or \
           (d["row_off_px"] + d["h_px"]) > (height_pt / 0.75) + 2:
            overflow += 1
    if short_rows:
        vr.warn(f"{short_rows} image rows are shorter than 30pt")
    if overflow:
        vr.warn(f"{overflow} images extend past their cell box")
    if missing_options >= 3 and vr.rows >= 10 and missing_options / vr.rows >= 0.10:
        vr.fail(f"{missing_options}/{vr.rows} MCQ rows have missing options")
    if fragmented >= 3 and vr.rows >= 10 and fragmented / vr.rows >= 0.15:
        # Dense mathematics legitimately uses many short visual lines.  Keep
        # this visible for review, but only hard-fail on objective evidence such
        # as boundary leakage, duplicate IDs, or missing embedded media.
        vr.warn(f"{fragmented}/{vr.rows} rows contain highly fragmented text")

    # Scanned papers can look superficially plausible while OCR has missed many
    # complete questions.  Do not certify those workbooks as PASS.
    if result.meta.family == "scanned":
        for warning in result.warnings:
            m = re.search(r"gaps in question numbering:\s*\[([^]]+)\]", warning)
            if m:
                gaps = [x for x in m.group(1).split(",") if x.strip()]
                if len(gaps) >= 5:
                    vr.fail(f"scanned OCR missed at least {len(gaps)} question numbers")
                break

    if stats.get("image_failures"):
        vr.warn(f"{len(stats['image_failures'])} image regions failed to render")
    if missing_options:
        vr.warn(f"{missing_options} MCQ rows have one or more empty options")
    if fragmented:
        vr.warn(f"{fragmented} rows contain highly fragmented question/explanation text")
    return vr


def verify_existing(path: Path) -> ValidationResult:
    """Re-validate a workbook on disk without regenerating it.

    Used by `python -m jeepipe verify` for an independent check of every
    delivered file: it re-opens the workbook, re-reads the drawing XML, and
    re-derives the expected image counts from the workbook itself.
    """
    vr = ValidationResult()
    try:
        wb = load_workbook(path)
    except Exception as exc:  # noqa: BLE001
        vr.fail(f"does not reopen cleanly: {exc}")
        return vr
    if "questions" not in wb.sheetnames:
        vr.fail("no 'questions' sheet")
        return vr
    ws = wb["questions"]
    if [c.value for c in ws[1]] != SCHEMA_COLUMNS:
        vr.fail("header does not match the required schema")
    vr.rows = max(0, ws.max_row - 1)

    seen: set = set()
    for r in range(2, ws.max_row + 1):
        qid = ws.cell(row=r, column=1).value
        if not qid:
            vr.fail(f"row {r}: missing question_id")
        elif qid in seen:
            vr.fail(f"row {r}: duplicate question_id {qid}")
        seen.add(qid)

    anchors, problems = _anchored_images(path)
    for p in problems:
        vr.fail(p)
    for col, row in anchors:
        name = SCHEMA_COLUMNS[col] if 0 <= col < len(SCHEMA_COLUMNS) else f"col{col}"
        if name not in IMAGE_COLUMNS:
            vr.fail(f"image anchored to non-content column '{name}'")
        if not (1 <= row <= max(1, ws.max_row - 1)):
            vr.fail(f"image anchored outside the data rows (row index {row})")
        vr.images_embedded[name] = vr.images_embedded.get(name, 0) + 1

    meta = wb["paper_metadata"] if "paper_metadata" in wb.sheetnames else None
    if meta is not None:
        declared = {}
        for r in range(1, meta.max_row + 1):
            k = meta.cell(row=r, column=1).value
            v = meta.cell(row=r, column=2).value
            if isinstance(k, str) and k.startswith("images_embedded_"):
                declared[k[len("images_embedded_"):]] = int(v or 0)
        for name, count in declared.items():
            if vr.images_embedded.get(name, 0) != count:
                vr.fail(f"{name}: metadata claims {count} embedded images, "
                        f"file contains {vr.images_embedded.get(name, 0)}")
    return vr
