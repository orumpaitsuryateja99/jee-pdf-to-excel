"""Figure detection: find the *artwork* inside a page or a rendered crop.

The pipeline must never turn a whole question into a picture.  Text belongs in
the cell as editable text; only the diagram / graph / circuit / structure that
the question refers to becomes an embedded image.  Two detectors are needed:

* `page_figures` - for PDFs with a real content stream: raster XObjects plus
  clusters of vector paths, with fraction bars, rules and underlines rejected.
* `bitmap_figures` - for NTA-style pages where the whole question is one raster
  image: the crop is analysed pixel-wise and the bands of ink that the OCR did
  not explain as words are taken to be the artwork.
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass
from typing import Iterable, Optional

from PIL import Image

from .config import CONFIG

Box = tuple[float, float, float, float]


# --------------------------------------------------------------------------
# vector / raster figures from the PDF itself
# --------------------------------------------------------------------------
def _merge_boxes(boxes: list[Box], gap: float = 8.0) -> list[Box]:
    """Merge overlapping / nearly touching boxes."""
    out: list[Box] = []
    for b in sorted(boxes, key=lambda b: (b[1], b[0])):
        merged = False
        for i, o in enumerate(out):
            if (b[0] <= o[2] + gap and o[0] <= b[2] + gap and
                    b[1] <= o[3] + gap and o[1] <= b[3] + gap):
                out[i] = (min(o[0], b[0]), min(o[1], b[1]),
                          max(o[2], b[2]), max(o[3], b[3]))
                merged = True
                break
        if not merged:
            out.append(b)
    if len(out) != len(boxes):
        return _merge_boxes(out, gap) if len(out) > 1 else out
    return out


@dataclass
class PageFigures:
    boxes: list[Box]
    from_raster: list[Box]


_cache: dict[tuple[int, int], PageFigures] = {}


def page_figures(doc, page_index: int, column_split: float | None = None) -> list[Box]:
    """Artwork rectangles on a page, in PDF points."""
    key = (id(doc), page_index, round(column_split or 0, 1))
    hit = _cache.get(key)
    if hit is not None:
        return hit.boxes
    raster: list[Box] = []
    vector: list[Box] = []
    furniture = furniture_boxes(doc)
    try:
        page = doc.page(page_index)
        height = page.rect.height
        width = page.rect.width
    except Exception:  # noqa: BLE001
        return []

    try:
        for im in page.get_image_info():
            x0, y0, x1, y1 = im["bbox"]
            w, h = x1 - x0, y1 - y0
            cy = (y0 + y1) / 2
            if w < 14 or h < 14:
                continue                        # inline glyph-sized bitmap
            if cy < 0.07 * height or cy > 0.93 * height:
                continue                        # running head / footer logo
            if w > 0.8 * width and h < 60:
                continue                        # masthead banner
            if w > 0.95 * width and h > 0.9 * height:
                continue                        # full-page scan, not a figure
            if any(_iou((x0, y0, x1, y1), f) > 0.7 for f in furniture):
                continue                        # watermark / logo / footer band
            raster.append((x0, y0, x1, y1))
    except Exception:  # noqa: BLE001
        pass

    try:
        paths = page.get_drawings()
    except Exception:  # noqa: BLE001
        paths = []
    page_area = width * height
    candidates: list[Box] = []
    for p in paths:
        r = p.get("rect")
        if r is None:
            continue
        w, h = r.width, r.height
        if w < 3 and h < 3:
            continue
        if h <= 2.2 and w > 6:
            continue                            # fraction bar / rule / underline
        if w <= 2.2 and h > 6:
            continue                            # vertical rule, table border
        if w > 0.92 * width or h > 0.92 * height:
            continue                            # page frame
        if w * h > 0.12 * page_area:
            continue                            # watermark or background art
        if _is_pale_fill(p):
            continue                            # watermark / highlight tint
        if y_out_of_body(r.y0, r.y1, height):
            continue
        candidates.append((r.x0, r.y0, r.x1, r.y1))

    if column_split:
        left = [c for c in candidates if (c[0] + c[2]) / 2 < column_split]
        right = [c for c in candidates if (c[0] + c[2]) / 2 >= column_split]
        clusters = (_merge_boxes(left, gap=9.0) + _merge_boxes(right, gap=9.0))
    else:
        clusters = _merge_boxes(candidates, gap=9.0)

    for cluster in clusters:
        w = cluster[2] - cluster[0]
        h = cluster[3] - cluster[1]
        cy = (cluster[1] + cluster[3]) / 2
        if cy < 0.06 * height or cy > 0.94 * height:
            continue                            # running head / footer rule
        if w > 0.85 * width and h < 60:
            continue                            # a horizontal banner, not a figure
        members = sum(1 for c in candidates
                      if c[0] >= cluster[0] - 1 and c[2] <= cluster[2] + 1
                      and c[1] >= cluster[1] - 1 and c[3] <= cluster[3] + 1)
        if h < 18 or w < 25:
            continue                            # too small to be a diagram
        if members < 3 and (w * h) < 3000:
            continue                            # a stray box, not artwork
        if w > 0.8 * width and h > 0.4 * height:
            continue                            # a whole column, not a figure
        vector.append(cluster)

    if column_split:
        # vector clusters can run away (hatching, watermark outlines), so they are
        # capped to a column; a raster XObject is a single trustworthy object and
        # is kept even when it overhangs the gutter slightly.
        col_w = max(column_split, width - column_split)
        vector = [b for b in vector if (b[2] - b[0]) <= 0.95 * col_w]
        allb = raster + vector
        left = [b for b in allb if (b[0] + b[2]) / 2 < column_split]
        right = [b for b in allb if (b[0] + b[2]) / 2 >= column_split]
        boxes = _merge_boxes(left, gap=6.0) + _merge_boxes(right, gap=6.0)
    else:
        boxes = _merge_boxes(raster + vector, gap=6.0)
    _cache[key] = PageFigures(boxes=boxes, from_raster=raster)
    return boxes


_furniture: dict[int, list[Box]] = {}


def _iou(a: Box, b: Box) -> float:
    ix0, iy0 = max(a[0], b[0]), max(a[1], b[1])
    ix1, iy1 = min(a[2], b[2]), min(a[3], b[3])
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    area_a = (a[2] - a[0]) * (a[3] - a[1])
    area_b = (b[2] - b[0]) * (b[3] - b[1])
    return inter / max(1e-6, area_a + area_b - inter)


def furniture_boxes(doc, max_pages: int = 24) -> list[Box]:
    """Artwork that repeats page after page: watermarks, logos, footer bands.

    Anything drawn at the same place on most pages cannot belong to a question,
    so it is excluded from every figure crop.
    """
    key = id(doc)
    hit = _furniture.get(key)
    if hit is not None:
        return hit
    n = len(doc)
    sample = list(range(min(n, max_pages)))
    seen: list[list[Box]] = []
    for i in sample:
        try:
            page = doc.page(i)
            boxes = [tuple(im["bbox"]) for im in page.get_image_info()]
        except Exception:  # noqa: BLE001
            boxes = []
        seen.append(boxes)
    counts: list[tuple[Box, int]] = []
    for boxes in seen:
        for b in boxes:
            for idx, (ref, c) in enumerate(counts):
                if _iou(ref, b) > 0.7:
                    counts[idx] = (ref, c + 1)
                    break
            else:
                counts.append((b, 1))
    threshold = max(2, int(0.4 * len(sample)))
    result = [b for b, c in counts if c >= threshold]
    _furniture[key] = result
    return result


def _pale(colour) -> bool:
    try:
        return colour is not None and all(c > 0.70 for c in colour[:3])
    except TypeError:
        return False


def _is_pale_fill(path: dict) -> bool:
    """Watermarks and tints are drawn in pale ink - never part of a diagram."""
    fill, stroke = path.get("fill"), path.get("color")
    if fill is None and stroke is None:
        return False
    if stroke is not None and not _pale(stroke):
        return False
    if fill is not None and not _pale(fill):
        return False
    return True


def y_out_of_body(y0: float, y1: float, page_height: float) -> bool:
    return y1 < 28 or y0 > page_height - 24


def clear_cache() -> None:
    _cache.clear()
    _furniture.clear()


def boxes_in_span(boxes: Iterable[Box], y0: float, y1: float,
                  x0: Optional[float] = None, x1: Optional[float] = None) -> list[Box]:
    """Figures whose vertical centre lies inside [y0, y1]."""
    out = []
    for b in boxes:
        cy = (b[1] + b[3]) / 2
        if y0 <= cy <= y1:
            if x0 is not None and x1 is not None:
                cx = (b[0] + b[2]) / 2
                if not (x0 - 12 <= cx <= x1 + 12):
                    continue
            out.append(b)
    return out


def inside_any(box: Box, boxes: Iterable[Box], pad: float = 2.0) -> bool:
    """True when `box` is (mostly) contained in one of `boxes`."""
    bx0, by0, bx1, by1 = box
    for f in boxes:
        if bx0 >= f[0] - pad and bx1 <= f[2] + pad and by0 >= f[1] - pad and by1 <= f[3] + pad:
            return True
    return False


# --------------------------------------------------------------------------
# figures inside a rendered bitmap (NTA-style image-only questions)
# --------------------------------------------------------------------------
def bitmap_figures(png: bytes, word_boxes: list[dict],
                   min_height_px: int = 26) -> tuple[list[Box], list[dict]]:
    """Split a rendered crop into (figure boxes, words that are NOT in a figure).

    Rows of the bitmap are classified by how much of their ink the OCR managed
    to explain as words.  A band of ink that OCR could not account for is a
    drawing; a band fully covered by word boxes is ordinary text.
    Boxes are returned in *image pixel* coordinates.
    """
    try:
        img = Image.open(io.BytesIO(png)).convert("L")
    except Exception:  # noqa: BLE001
        return [], word_boxes
    w, h = img.size
    if w < 8 or h < 8:
        return [], word_boxes

    import numpy as np

    arr = np.asarray(img)
    ink = arr < 170
    ink_rows = ink.sum(axis=1)
    word_rows = np.zeros(h, dtype=float)
    for wb in word_boxes:
        y0 = max(0, int(wb["y0"]) - 1)
        y1 = min(h, int(wb["y1"]) + 2)
        word_rows[y0:y1] += max(0.0, wb["x1"] - wb["x0"])

    # A row is "graphic" when it carries ink the OCR words do not explain, or
    # when it contains a long drawn run (a circuit wire, an axis, a box edge);
    # printed text never produces runs that long.
    min_run = max(60, int(0.12 * w))
    long_run = _has_long_run(ink, min_run)
    graphic = list(((ink_rows > 3) & (word_rows < 0.55 * ink_rows)) | long_run)

    bands: list[tuple[int, int]] = []
    start = None
    gap = 0
    for y in range(h):
        if graphic[y]:
            if start is None:
                start = y
            gap = 0
        elif start is not None:
            gap += 1
            if gap > 6:
                bands.append((start, y - gap))
                start = None
                gap = 0
    if start is not None:
        bands.append((start, h - 1))

    figures: list[Box] = []
    for y0, y1 in bands:
        if y1 - y0 < min_height_px:
            continue
        cols = ink[y0:min(h, y1 + 1), :].any(axis=0)
        xs = [int(i) for i, v in enumerate(cols) if v]
        if not xs:
            continue
        fx0, fx1 = max(0, min(xs) - 6), min(w, max(xs) + 8)
        if fx1 - fx0 < 30:
            continue
        # A fraction bar, radical or underlined equation is typography, not an
        # attached picture.  Require two-dimensional drawn structure: both a
        # substantial horizontal and vertical stroke, or a genuinely large
        # sparse region.  This is intentionally conservative—missing artwork is
        # reviewable, while turning maths into a picture violates the schema.
        sub = ink[max(0, y0):min(h, y1 + 1), fx0:fx1]
        bh, bw = sub.shape
        row_peak = int(sub.sum(axis=1).max()) if bh else 0
        col_peak = int(sub.sum(axis=0).max()) if bw else 0
        density = float(sub.mean()) if bh and bw else 1.0
        wide_dark_banner = bw >= 4 * max(1, bh) and density > 0.32
        has_2d_paths = row_peak >= max(20, int(0.22 * bw)) and \
            col_peak >= max(16, int(0.30 * bh))
        large_sparse_art = bh >= 90 and bw >= 120 and density < 0.24
        band_words = [wb for wb in word_boxes
                      if y0 - 3 <= (wb["y0"] + wb["y1"]) / 2 <= y1 + 4]
        band_text = " ".join(str(wb.get("text", "")) for wb in band_words)
        option_markers = len(re.findall(
            r"(?:^|\s)(?:\(?[A-D1-4]\)?[).:]?)(?=\s|$)", band_text,
            flags=re.I,
        ))
        heading_band = bool(re.search(r"\b(?:PART|SECTION|MATHEMATICS|PHYSICS|CHEMISTRY)\b",
                                      band_text, re.I))
        # A complete OCR-visible option row or section banner is document text,
        # even when fraction bars/background rectangles leave residual ink.
        if option_markers >= 2 or heading_band or wide_dark_banner:
            continue
        if not (has_2d_paths or large_sparse_art):
            continue
        figures.append((float(fx0), float(y0 - 3), float(fx1), float(y1 + 4)))

    kept_words = []
    for wb in word_boxes:
        cy = (wb["y0"] + wb["y1"]) / 2
        if any(f[1] <= cy <= f[3] for f in figures):
            continue                              # a label drawn inside the figure
        kept_words.append(wb)
    return figures, kept_words


def _has_long_run(ink, min_run: int):
    """Per-row flag: does the row contain `min_run` consecutive dark pixels?"""
    import numpy as np

    h, w = ink.shape
    if w < min_run:
        return np.zeros(h, dtype=bool)
    # cumulative trick: a run of length n exists if any window of n is all ink
    cs = np.cumsum(np.concatenate([np.zeros((h, 1), dtype=int), ink.astype(int)], axis=1),
                   axis=1)
    windows = cs[:, min_run:] - cs[:, :-min_run]
    return (windows >= min_run).any(axis=1)


def px_box_to_pdf(box: Box, clip_origin: tuple[float, float], dpi: int) -> Box:
    """Convert an image-pixel box inside a rendered clip back to PDF points."""
    scale = 72.0 / dpi
    ox, oy = clip_origin
    return (ox + box[0] * scale, oy + box[1] * scale,
            ox + box[2] * scale, oy + box[3] * scale)
