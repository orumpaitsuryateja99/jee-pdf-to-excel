"""Turn a PDF page into an ordered stream of positioned text lines.

Several JEE producers emit maths as separate text objects that are *appended
after* the body text in content-stream order (MathType/EqEdit exports).  Reading
`page.get_text()` therefore scrambles equations to the bottom of the page.  We
rebuild reading order geometrically: group spans into visual lines by baseline,
detect a two-column layout when present, then sort column -> y -> x.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import pymupdf

from .config import CONFIG
from .textutil import clean_text, garble_ratio, subscript, superscript


@dataclass
class Line:
    page: int
    x0: float
    y0: float
    x1: float
    y1: float
    text: str
    column: int = 0
    spans: list[dict] = field(default_factory=list)

    @property
    def mid_y(self) -> float:
        return (self.y0 + self.y1) / 2


def _page_spans(page: pymupdf.Page) -> list[dict]:
    try:
        data = page.get_text("dict")
    except Exception:  # noqa: BLE001
        return []
    spans: list[dict] = []
    for block in data.get("blocks", []):
        if block.get("type") != 0:
            continue
        for ln in block.get("lines", []):
            for sp in ln.get("spans", []):
                txt = sp.get("text", "")
                if not txt.strip():
                    continue
                x0, y0, x1, y1 = sp["bbox"]
                spans.append({"x0": x0, "y0": y0, "x1": x1, "y1": y1,
                              "text": txt, "size": sp.get("size", 10.0),
                              "font": sp.get("font", "")})
    return spans


def column_split_x(spans: list[dict], page_width: float) -> float | None:
    """Find a vertical gutter, or None for a single-column page.

    This must run BEFORE spans are merged into lines: two-column papers place
    left- and right-column text at the same baseline, so merging first would
    weld a formula from one column onto a question from the other.
    """
    body = [s for s in spans if len(s["text"].strip()) > 1]
    if len(body) < 25:
        return None
    best = None
    for frac in [0.44 + 0.01 * i for i in range(13)]:      # 0.44 .. 0.56
        x = page_width * frac
        crossing = sum(1 for s in body if s["x0"] < x - 2 and s["x1"] > x + 2)
        left = sum(1 for s in body if s["x1"] <= x)
        right = sum(1 for s in body if s["x0"] >= x)
        if crossing > 0.02 * len(body):
            continue
        if left < 0.25 * len(body) or right < 0.25 * len(body):
            continue
        score = (crossing, -min(left, right))
        if best is None or score < best[0]:
            best = (score, x)
    return best[1] if best else None


def _span_lines(page: pymupdf.Page, detect_columns: bool = True) -> list[Line]:
    """Collect spans and merge them into visual lines, column by column."""
    spans = _page_spans(page)
    if not spans:
        return []
    split = column_split_x(spans, page.rect.width) if detect_columns else None
    if split is not None:
        left = [s for s in spans if (s["x0"] + s["x1"]) / 2 < split]
        right = [s for s in spans if (s["x0"] + s["x1"]) / 2 >= split]
        out = _merge_lines(page, left, column=0) + _merge_lines(page, right, column=1)
        return out
    return _merge_lines(page, spans, column=0)


def compose_line_text(spans: list[dict]) -> str:
    """Join spans into one line, restoring superscripts and subscripts.

    PDF generators typeset exponents and indices as smaller spans shifted off
    the baseline; plain concatenation turns `10-1` into a wrong `10-1` where the
    source meant `10⁻¹`, and `R5` where it meant `R₅`.  Each small span is
    compared with the span it attaches to (never with the whole line, which on a
    maths-heavy line is a mixture of sizes), so ordinary equation text is left
    alone.
    """
    if not spans:
        return ""
    pieces: list[str] = []
    prev_x1 = None
    prev: dict | None = None
    for sp in spans:
        raw = sp["text"]
        stripped = raw.strip()
        piece = raw
        if prev is not None and stripped and len(stripped) <= 4:
            base_size = prev.get("size", 10.0)
            size = sp.get("size", 10.0)
            attached = sp["x0"] - prev["x1"] < 2.0
            if attached and size <= 0.80 * base_size:
                shift_up = prev["y1"] - sp["y1"]
                shift_down = sp["y0"] - prev["y0"]
                thresh = 0.15 * base_size
                if shift_up > thresh and shift_up >= shift_down:
                    conv = superscript(stripped)
                    if conv:
                        piece = raw.replace(stripped, conv)
                elif shift_down > thresh:
                    conv = subscript(stripped)
                    if conv:
                        piece = raw.replace(stripped, conv)
        if prev_x1 is not None and sp["x0"] - prev_x1 > 1.2:
            pieces.append(" ")
        pieces.append(piece)
        prev_x1 = sp["x1"]
        prev = sp
    return "".join(pieces)


def _merge_lines(page: pymupdf.Page, spans: list[dict], column: int) -> list[Line]:
    if not spans:
        return []
    spans = sorted(spans, key=lambda s: (round(s["y0"], 1), s["x0"]))
    tol = CONFIG.line_merge_tol_pt
    buckets: list[list[dict]] = []
    for sp in spans:
        placed = False
        for b in buckets:
            ref = b[0]
            # same visual line when vertical centres are close
            if abs(((sp["y0"] + sp["y1"]) / 2) - ((ref["y0"] + ref["y1"]) / 2)) <= tol + 1.5:
                b.append(sp)
                placed = True
                break
        if not placed:
            buckets.append([sp])

    lines: list[Line] = []
    pno = page.number
    for b in buckets:
        b.sort(key=lambda s: s["x0"])
        text = compose_line_text(b)
        lines.append(Line(
            page=pno,
            x0=min(s["x0"] for s in b), y0=min(s["y0"] for s in b),
            x1=max(s["x1"] for s in b), y1=max(s["y1"] for s in b),
            text=text, spans=b, column=column,
        ))
    lines.sort(key=lambda l: (round(l.y0, 1), l.x0))
    return lines


def page_lines(page: pymupdf.Page, detect_columns: bool = True) -> list[Line]:
    lines = _span_lines(page, detect_columns=detect_columns)
    if not lines:
        return []
    lines.sort(key=lambda l: (l.column, round(l.y0, 1), l.x0))
    return lines


def document_column_split(doc, max_pages: int = 24) -> float | None:
    """The modal gutter of the document, or None for single-column papers."""
    found = []
    for i in range(min(len(doc), max_pages)):
        try:
            page = doc.page(i)
            x = column_split_x(_page_spans(page), page.rect.width)
        except Exception:  # noqa: BLE001
            continue
        if x is not None:
            found.append(x)
    if not found or len(found) < max(2, 0.4 * min(len(doc), max_pages)):
        return None
    found.sort()
    return found[len(found) // 2]


def doc_lines(doc, pages: range | list[int] | None = None,
              detect_columns: bool = True) -> list[Line]:
    """Lines for a whole document, with a document-wide column decision.

    A two-column paper usually has a handful of pages where one wide figure or
    table crosses the gutter and per-page detection gives up.  Those pages would
    then be read straight across and weld two questions together, so the modal
    gutter of the document is applied to them instead.
    """
    idx = list(range(len(doc))) if pages is None else list(pages)
    cached: dict[int, tuple[list[dict], float | None, float]] = {}
    for i in idx:
        try:
            page = doc.page(i)
            spans = _page_spans(page)
            split = column_split_x(spans, page.rect.width) if detect_columns else None
            cached[i] = (spans, split, page.rect.width)
        except Exception:  # noqa: BLE001
            continue

    doc_split = None
    if detect_columns:
        found = [s for _sp, s, _w in cached.values() if s is not None]
        if found and len(found) >= max(2, 0.4 * len(cached)):
            found.sort()
            doc_split = found[len(found) // 2]

    out: list[Line] = []
    for i in idx:
        if i not in cached:
            continue
        spans, split, width = cached[i]
        if split is None and doc_split is not None and spans:
            body = [s for s in spans if len(s["text"].strip()) > 1]
            crossing = sum(1 for s in body
                           if s["x0"] < doc_split - 2 and s["x1"] > doc_split + 2)
            if body and crossing <= 0.10 * len(body):
                split = doc_split
        try:
            page = doc.page(i)
        except Exception:  # noqa: BLE001
            continue
        if split is not None:
            left = [s for s in spans if (s["x0"] + s["x1"]) / 2 < split]
            right = [s for s in spans if (s["x0"] + s["x1"]) / 2 >= split]
            lines = _merge_lines(page, left, column=0) + _merge_lines(page, right, column=1)
        else:
            lines = _merge_lines(page, spans, column=0)
        lines.sort(key=lambda l: (l.column, round(l.y0, 1), l.x0))
        out.extend(lines)
    return out


def lines_to_text(lines: list[Line]) -> str:
    return clean_text("\n".join(l.text for l in lines))


def lines_garble(lines: list[Line]) -> float:
    return garble_ratio("".join(l.text for l in lines))
