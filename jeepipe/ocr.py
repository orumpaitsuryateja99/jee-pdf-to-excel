"""Local OCR via the Tesseract CLI (Apache-2.0). No network, no API keys."""
from __future__ import annotations

import functools
import hashlib
import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

from .config import CONFIG

log = logging.getLogger(__name__)
_STATS = {"calls": 0, "cache_hits": 0, "subprocesses": 0}


def ocr_stats() -> dict[str, int]:
    return dict(_STATS)


def reset_ocr_stats() -> None:
    for key in _STATS:
        _STATS[key] = 0


@functools.lru_cache(maxsize=1)
def tesseract_available() -> bool:
    if not CONFIG.ocr_enabled:
        return False
    exe = shutil.which(CONFIG.tesseract_cmd)
    if not exe:
        log.warning("tesseract not found on PATH; OCR disabled")
        return False
    return True


def _run(png: bytes, args: list[str]) -> str:
    _STATS["calls"] += 1
    digest = hashlib.sha256()
    digest.update(png)
    digest.update("\0".join([CONFIG.tesseract_cmd, CONFIG.tesseract_lang, *args]).encode())
    cache_dir = CONFIG.state_dir / "ocr_cache"
    cache_path = cache_dir / f"{digest.hexdigest()}.txt"
    if cache_path.exists():
        _STATS["cache_hits"] += 1
        try:
            return cache_path.read_text(encoding="utf-8")
        except OSError:
            pass
    with tempfile.TemporaryDirectory() as td:
        img = Path(td) / "in.png"
        img.write_bytes(png)
        cmd = [CONFIG.tesseract_cmd, str(img), "stdout", "-l", CONFIG.tesseract_lang, *args]
        try:
            _STATS["subprocesses"] += 1
            res = subprocess.run(cmd, capture_output=True, timeout=120, check=False)
        except (subprocess.TimeoutExpired, OSError) as exc:
            log.warning("tesseract failed: %s", exc)
            return ""
        output = res.stdout.decode("utf-8", "replace")
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
            tmp = cache_path.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_text(output, encoding="utf-8")
            tmp.replace(cache_path)
        except OSError:
            pass
        return output


def ocr_png(png: bytes, psm: Optional[int] = None) -> tuple[str, float]:
    """OCR a PNG. Returns (text, mean word confidence 0-100; -1 when unknown)."""
    if not png or not tesseract_available():
        return "", -1.0
    psm = CONFIG.tesseract_psm if psm is None else psm
    tsv = _run(png, ["--psm", str(psm), "tsv"])
    if not tsv:
        return "", -1.0
    words: list[tuple[int, int, int, str, float]] = []
    for row in tsv.splitlines()[1:]:
        parts = row.split("\t")
        if len(parts) < 12:
            continue
        try:
            conf = float(parts[10])
        except ValueError:
            continue
        text = parts[11]
        if not text.strip() or conf < 0:
            continue
        words.append((int(parts[2]), int(parts[3]), int(parts[4]), text, conf))
    if not words:
        return "", -1.0
    lines: dict[tuple[int, int, int], list[tuple[str, float]]] = {}
    for par, line_no, _wn, text, conf in words:
        lines.setdefault((par, line_no, 0), []).append((text, conf))
    out_lines = []
    confs = []
    for key in sorted(lines):
        toks = lines[key]
        out_lines.append(" ".join(t for t, _ in toks))
        confs.extend(c for _, c in toks)
    mean_conf = sum(confs) / len(confs) if confs else -1.0
    return "\n".join(out_lines).strip(), mean_conf


def ocr_word_boxes(png: bytes, psm: Optional[int] = None) -> list[dict]:
    """OCR a PNG and return per-word boxes in *image pixels*."""
    if not png or not tesseract_available():
        return []
    psm = CONFIG.tesseract_psm if psm is None else psm
    tsv = _run(png, ["--psm", str(psm), "tsv"])
    words = []
    for row in tsv.splitlines()[1:]:
        p = row.split("\t")
        if len(p) < 12:
            continue
        try:
            conf = float(p[10])
            left, top, w, h = int(p[6]), int(p[7]), int(p[8]), int(p[9])
        except ValueError:
            continue
        text = p[11]
        if not text.strip() or conf < 0:
            continue
        words.append({"block": int(p[2]), "par": int(p[3]), "line": int(p[4]),
                      "x0": left, "y0": top, "x1": left + w, "y1": top + h,
                      "text": text, "conf": conf})
    return words


ENGLISH_MARKERS = (
    " the ", " of ", " is ", " and ", " to ", " in ", " if ", " then ", " which ",
    " value ", " number ", " equal ", " let ", " are ", " for ", " with ", " at ",
    " find ", " given ", " respectively ", " following ", " correct ", " what ",
    " when ", " where ", " an ", " on ", " by ", " from ", " as ", " that ",
)


def prose_score(text: str) -> float:
    """How much this OCR text reads like ordinary English wording.

    Used to tell two OCR'd columns apart: the genuine content column scores
    high, a same-page translation into a script Tesseract's English model
    cannot read (Hindi, printed alongside the English on many JEE papers)
    comes back as low-confidence Latin-letter noise and scores near zero.
    """
    if not text:
        return 0.0
    low = f" {text.lower()} "
    hits = sum(1 for w in ENGLISH_MARKERS if w in low)
    letters = sum(1 for c in text if c.isalpha())
    ratio = letters / max(1, len(text))
    return 12.0 * hits + 25.0 * ratio


def _word_column_split(words: list[dict], width: int) -> Optional[float]:
    """Gutter x (pixels) between two columns of OCR words, or None."""
    body = [w for w in words if len(w["text"].strip()) > 1]
    if len(body) < 20:
        return None
    # Test gutters against complete OCR line rectangles, not individual words.
    # On a normal single-column sentence no word crosses the page centre, but
    # the line as a whole does; word-level testing therefore used to discard the
    # right half of scanned English pages as a supposed Hindi translation.
    grouped: dict[tuple[int, int, int], list[dict]] = {}
    for word in body:
        grouped.setdefault((word["block"], word["par"], word["line"]), []).append(word)
    line_boxes = [{"x0": min(w["x0"] for w in ws), "x1": max(w["x1"] for w in ws)}
                  for ws in grouped.values()]
    if len(line_boxes) < 8:
        return None
    best = None
    for frac in [0.42 + 0.01 * i for i in range(17)]:      # 0.42 .. 0.58
        x = width * frac
        crossing = sum(1 for b in line_boxes if b["x0"] < x - 2 and b["x1"] > x + 2)
        left = sum(1 for b in line_boxes if b["x1"] <= x)
        right = sum(1 for b in line_boxes if b["x0"] >= x)
        if crossing > 0.08 * len(line_boxes):
            continue
        if left < 0.20 * len(line_boxes) or right < 0.20 * len(line_boxes):
            continue
        score = (crossing, -min(left, right))
        if best is None or score < best[0]:
            best = (score, x)
    return best[1] if best else None


def _words_to_lines(words: list[dict], page_index: int, scale: float):
    from .textstream import Line   # local import: avoids a cycle

    if not words:
        return [], -1.0
    grouped: dict[tuple[int, int, int], list[dict]] = {}
    for w in words:
        grouped.setdefault((w["block"], w["par"], w["line"]), []).append(w)
    lines = []
    confs = []
    for key in sorted(grouped, key=lambda k: (min(w["y0"] for w in grouped[k]),
                                              min(w["x0"] for w in grouped[k]))):
        ws = sorted(grouped[key], key=lambda w: w["x0"])
        text = " ".join(w["text"] for w in ws)
        confs.extend(w["conf"] for w in ws)
        spans = [{"x0": w["x0"] * scale, "y0": w["y0"] * scale,
                  "x1": w["x1"] * scale, "y1": w["y1"] * scale,
                  "text": w["text"] + " ", "size": 10.0, "font": "ocr"} for w in ws]
        lines.append(Line(
            page=page_index,
            x0=min(s["x0"] for s in spans), y0=min(s["y0"] for s in spans),
            x1=max(s["x1"] for s in spans), y1=max(s["y1"] for s in spans),
            text=text, spans=spans,
        ))
    lines.sort(key=lambda l: (round(l.y0, 1), l.x0))
    mean_conf = sum(confs) / len(confs) if confs else -1.0
    return lines, mean_conf


def ocr_page_lines(doc, page_index: int, dpi: Optional[int] = None,
                   with_artifacts: bool = False):
    """OCR one page and return `textstream.Line` objects in PDF point coordinates.

    Many JEE papers print English and a regional-language translation side by
    side on the same printed line.  Tesseract's English model reads the second
    language as low-confidence Latin-letter noise and, worse, both halves get
    merged into one OCR "line" because they share a y-coordinate - producing
    text like "5. When a rubber-band is stretched|5. Wag UH SH Sort Hx Gl".
    This splits the page at its column gutter (if one exists), OCRs each half
    independently, and keeps only the column that actually reads as English.
    When both columns score as prose (a genuine two-column English page, not a
    translation), both are kept, left column first, matching the digital-PDF
    reading order convention.
    """
    dpi = dpi or CONFIG.ocr_dpi
    png = doc.render_page(page_index, dpi=dpi)
    if not png:
        return ([], -1.0, None, []) if with_artifacts else ([], -1.0)
    words = ocr_word_boxes(png)
    if not words:
        return ([], -1.0, png, []) if with_artifacts else ([], -1.0)
    scale = 72.0 / dpi

    from PIL import Image
    import io as _io
    width = Image.open(_io.BytesIO(png)).width

    split = _word_column_split(words, width)
    if split is None:
        lines, conf = _words_to_lines(words, page_index, scale)
        return (lines, conf, png, words) if with_artifacts else (lines, conf)

    left_words = [w for w in words if (w["x0"] + w["x1"]) / 2 < split]
    right_words = [w for w in words if (w["x0"] + w["x1"]) / 2 >= split]
    left_text = " ".join(w["text"] for w in left_words)
    right_text = " ".join(w["text"] for w in right_words)
    left_score, right_score = prose_score(left_text), prose_score(right_text)

    lo = min(left_score, right_score)
    hi = max(left_score, right_score)
    if hi > 20 and lo < 0.4 * hi:
        # one side is not prose at all (a translation OCR could not read) - drop it
        keep_words = left_words if left_score >= right_score else right_words
        lines, conf = _words_to_lines(keep_words, page_index, scale)
        for l in lines:
            l.column = 0
        return (lines, conf, png, keep_words) if with_artifacts else (lines, conf)

    left_lines, lc = _words_to_lines(left_words, page_index, scale)
    right_lines, rc = _words_to_lines(right_words, page_index, scale)
    for l in left_lines:
        l.column = 0
    for l in right_lines:
        l.column = 1
    lines = left_lines + right_lines
    confs = [c for c in (lc, rc) if c >= 0]
    conf = sum(confs) / len(confs) if confs else -1.0
    return (lines, conf, png, left_words + right_words) if with_artifacts else (lines, conf)
