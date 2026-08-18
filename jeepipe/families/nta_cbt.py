"""NTA computer-based-test dumps (official NTA question-paper PDFs, 2023-2025).

Layout facts established by inspection:

* The text layer contains ONLY metadata:
  `Question Number : 7 Question Id : ... Question Type : MCQ|SA`,
  `Correct Marks : 4 Wrong Marks : 1`, `Options :`, then four option ids
  (`9561772011.` ...).  The question stem and every option body are *raster
  images* on the page.
* Section banners (`Mathematics Section A`, `Physics Section B`, ...) give the
  subject and section for the questions that follow.
* Every question is rendered twice (two consecutive instances with the same
  Question Id); the second copy is a duplicate and must be dropped.
* A question may straddle a page break (stem on page n, options on page n+1).
* These PDFs contain no answer key - `Possible Answers : 1` is the index of the
  answer slot, not the answer itself (verified against a worked question).

So: segment geometrically, crop each region, OCR the crops for best-effort text,
and always keep the crop as the authoritative content.
"""
from __future__ import annotations

import re

from ..model import Field, PaperMeta, Question, Region
from ..mathocr import recognize_formula
from ..figures import bitmap_figures, px_box_to_pdf
from ..ocr import ocr_page_lines, ocr_png, ocr_word_boxes, tesseract_available
from ..textutil import clean_text
from ..config import CONFIG

Q_HEAD = re.compile(r"Question Number\s*:\s*(\d+)\s+Question Id\s*:\s*(\d+)\s+Question Type\s*:\s*(\w+)")
SECTION_BANNER = re.compile(r"(Mathematics|Physics|Chemistry|Aptitude|Drawing|Planning|General Aptitude)\s+Section\s+([AB])", re.I)
OPTION_ID = re.compile(r"^(\d{6,})\s*\.\s*$")
MARKS_LINE = re.compile(r"Correct Marks|Wrong Marks")
OPTIONS_LABEL = re.compile(r"^Options\s*:")
META_LINE = re.compile(
    r"^(Response Type|Evaluation Required|Show Word Count|Answers Type|Text Areas|"
    r"Possible Answers|Sub-Section|Section Id|Section Number|Section type|Mandatory or|"
    r"Number of Questions|Section Marks|Enable Mark|Clear Response|Maximum Instruction|"
    r"Question Shuffling|Is Section Default|Group |Show Attended|Edit Attended|Break time|"
    r"Is this Group|Examiner permission|Show Progress|Question Paper Name|Subject Name|"
    r"Creation Date|Duration|Total Marks|Display Marks|Instruction Time|Question Mandatory)", re.I)

LETTERS = ["A", "B", "C", "D"]


def _blocks(doc, page_index: int):
    try:
        return sorted(doc.page(page_index).get_text("blocks"), key=lambda b: (b[1], b[0]))
    except Exception:  # noqa: BLE001
        return []


def _page_items(doc, page_index: int) -> list[dict]:
    """Flatten a page into ordered marker items with geometry."""
    items = []
    for b in _blocks(doc, page_index):
        x0, y0, x1, y1, text = b[0], b[1], b[2], b[3], b[4]
        for raw_line in text.splitlines():
            s = raw_line.strip()
            if not s:
                continue
            kind = None
            data = {}
            m = Q_HEAD.search(s)
            if m:
                kind = "qhead"
                data = {"number": m.group(1), "qid": m.group(2), "qtype": m.group(3)}
            elif SECTION_BANNER.search(s):
                sm = SECTION_BANNER.search(s)
                kind = "section"
                data = {"subject": sm.group(1).title(), "section": f"Section {sm.group(2).upper()}"}
            elif OPTIONS_LABEL.match(s):
                kind = "options_label"
            elif OPTION_ID.match(s):
                kind = "option_id"
                data = {"oid": OPTION_ID.match(s).group(1)}
            elif MARKS_LINE.search(s):
                kind = "marks"
            elif META_LINE.match(s):
                kind = "meta"
            items.append({"kind": kind, "text": s, "page": page_index,
                          "x0": x0, "y0": y0, "x1": x1, "y1": y1, **data})
    if any(it["kind"] == "qhead" for it in items):
        return items

    # Some official CBT exports are fully rasterized or have an undecodable
    # custom-font layer.  Recover the same marker stream from page OCR so the
    # geometry-based NTA parser can still be used (generic scanned segmentation
    # sees only a handful of questions in these 100+ page files).
    ocr_lines, _conf, _png, words = ocr_page_lines(
        doc, page_index, with_artifacts=True)
    recovered: list[dict] = []
    saw_options = False
    for line in ocr_lines:
        s = line.text.strip()
        if not s:
            continue
        common = {"text": s, "page": page_index, "x0": line.x0,
                  "y0": line.y0, "x1": line.x1, "y1": line.y1}
        qm = Q_HEAD.search(s)
        if qm:
            recovered.append({"kind": "qhead", **common, "number": qm.group(1),
                              "qid": qm.group(2), "qtype": qm.group(3)})
            saw_options = False
            continue
        sm = SECTION_BANNER.search(s)
        if sm:
            recovered.append({"kind": "section", **common,
                              "subject": sm.group(1).title(),
                              "section": f"Section {sm.group(2).upper()}"})
            continue
        if MARKS_LINE.search(s):
            recovered.append({"kind": "marks", **common})
        if OPTIONS_LABEL.search(s):
            recovered.append({"kind": "options_label", **common})
            saw_options = True
        if META_LINE.match(s):
            recovered.append({"kind": "meta", **common})
        if saw_options:
            for word in words:
                cy = (word["y0"] + word["y1"]) * 0.5 * 72.0 / CONFIG.ocr_dpi
                if abs(cy - (line.y0 + line.y1) * 0.5) > 5:
                    continue
                om = re.fullmatch(r"(\d{8,})[.,:]?", word["text"].strip())
                if om:
                    scale = 72.0 / CONFIG.ocr_dpi
                    recovered.append({"kind": "option_id", "text": word["text"],
                                      "oid": om.group(1), "page": page_index,
                                      "x0": word["x0"] * scale, "y0": word["y0"] * scale,
                                      "x1": word["x1"] * scale, "y1": word["y1"] * scale})
    recovered.sort(key=lambda it: (it["y0"], it["x0"],
                                   0 if it["kind"] == "options_label" else 1))
    return recovered


def _collect(doc) -> list[dict]:
    items: list[dict] = []
    for i in range(len(doc)):
        items.extend(_page_items(doc, i))
    return items


def _page_height(doc, page_index: int) -> float:
    try:
        return doc.page(page_index).rect.height
    except Exception:  # noqa: BLE001
        return 842.0


def _page_width(doc, page_index: int) -> float:
    try:
        return doc.page(page_index).rect.width
    except Exception:  # noqa: BLE001
        return 595.0


def _region_between(doc, start: dict, end: dict | None, left: float | None = None) -> list[Region]:
    """Region from the bottom of `start` to the top of `end`, spanning page breaks."""
    regions: list[Region] = []
    p0, y0 = start["page"], start["y1"]
    if end is None:
        p1, y1 = p0, _page_height(doc, p0) - 30
    else:
        p1, y1 = end["page"], end["y0"]
    if p1 < p0:
        return []
    for p in range(p0, p1 + 1):
        top = y0 if p == p0 else 20.0
        bottom = y1 if p == p1 else _page_height(doc, p) - 25.0
        x_left = left if left is not None else 20.0
        x_right = _page_width(doc, p) - 20.0
        if bottom - top > 4:
            regions.append(Region(p, x_left, top, x_right, bottom))
    return regions


def _page_artwork(doc, page_index: int) -> list[tuple[float, float, float, float]]:
    """Raster artwork on a page, minus tiny glyph-sized bitmaps and page furniture."""
    try:
        page = doc.page(page_index)
        infos = page.get_image_info()
        h = page.rect.height
    except Exception:  # noqa: BLE001
        return []
    out = []
    for im in infos:
        x0, y0, x1, y1 = im["bbox"]
        if (x1 - x0) < 6 or (y1 - y0) < 6:
            continue
        if y1 < 25 or y0 > h - 20:          # header / footer band
            continue
        out.append((x0, y0, x1, y1))
    return out


def _option_region_from_artwork(doc, label: dict) -> list[Region]:
    """Region for one option, anchored on the artwork the label sits beside.

    NTA renders option bodies as raster images placed next to the option-id
    label; the label's vertical centre falls inside its own artwork.  Anchoring
    on the artwork (instead of on a midpoint between labels) keeps tall graph
    options intact and stops a neighbouring option bleeding in.
    """
    cy = (label["y0"] + label["y1"]) / 2.0
    hits = [b for b in _page_artwork(doc, label["page"])
            if b[1] - 3 <= cy <= b[3] + 3 and b[2] > label["x0"]]
    if not hits:
        return []
    x0 = min(b[0] for b in hits)
    y0 = min(b[1] for b in hits)
    x1 = max(b[2] for b in hits)
    y1 = max(b[3] for b in hits)
    return [Region(label["page"], x0, y0, x1, y1)]


def _option_bounds(doc, inst: dict, opt_ids: list[dict]) -> list[tuple[dict, dict]]:
    """Compute (start, end) pseudo-items for each option body.

    The option artwork starts slightly ABOVE its printed option-id label, so the
    cut between two options is the midpoint between the previous label's bottom
    and the next label's top - never the label position itself.
    """
    bounds: list[tuple[dict, dict]] = []
    lead = inst["options_label"] or inst["marks"] or inst["head"]
    prev_start = {"page": lead["page"], "y1": lead["y1"], "y0": lead["y0"]}
    for i, oid in enumerate(opt_ids):
        nxt = opt_ids[i + 1] if i + 1 < len(opt_ids) else None
        if nxt is None:
            end_item = inst["end"]
            if end_item is None:
                end_item = None
            else:
                end_item = {"page": end_item["page"], "y0": end_item["y0"], "y1": end_item["y1"]}
        elif nxt["page"] == oid["page"]:
            ymid = (oid["y1"] + nxt["y0"]) / 2.0
            end_item = {"page": oid["page"], "y0": ymid, "y1": ymid}
        else:
            end_item = {"page": oid["page"], "y0": _page_height(doc, oid["page"]) - 25.0,
                        "y1": _page_height(doc, oid["page"]) - 25.0}
        bounds.append((prev_start, end_item))
        if nxt is not None:
            if nxt["page"] == oid["page"]:
                ymid = (oid["y1"] + nxt["y0"]) / 2.0
                prev_start = {"page": oid["page"], "y0": ymid, "y1": ymid}
            else:
                prev_start = {"page": nxt["page"], "y0": max(18.0, nxt["y0"] - 18.0),
                              "y1": max(18.0, nxt["y0"] - 18.0)}
    return bounds


ENGLISH_MARKERS = (
    " the ", " of ", " is ", " and ", " to ", " in ", " if ", " then ", " which ",
    " value ", " number ", " equal ", " let ", " are ", " for ", " with ", " at ",
    " find ", " given ", " respectively ", " following ", " correct ", " option ",
)
OPTION_ID_PREFIX = re.compile(r"^\s*\d{6,}\s*[.,:]?\s*")
JUNK_RE = re.compile(r"[A-Za-z0-9]")


def _english_score(text: str, conf: float | None) -> float:
    """How likely is this OCR output to be the ENGLISH rendering of a question?

    NTA papers print every question twice - once in English, once in Hindi.  The
    Hindi rendering OCRs (with the English model) into low-confidence gibberish
    with essentially no English function words, which is what this measures.
    """
    if not text:
        return -1.0
    low = f" {text.lower()} "
    hits = sum(1 for w in ENGLISH_MARKERS if w in low)
    letters = sum(1 for c in text if c.isalpha())
    ratio = letters / max(1, len(text))
    base = 12.0 * hits + 25.0 * ratio
    if conf is not None and conf >= 0:
        base += conf * 0.5
    return base


def _clean_ocr_text(text: str, strip_option_id: bool = False) -> str:
    txt = clean_text(text)
    if strip_option_id:
        txt = "\n".join(OPTION_ID_PREFIX.sub("", ln) for ln in txt.split("\n"))
        txt = txt.strip()
        # Tesseract commonly returns a simple printed fraction as two centred
        # lines.  Preserve its mathematical relationship as editable text.
        parts = [p.strip() for p in txt.splitlines() if p.strip()]
        atom = r"[-+−]?(?:\d+(?:\.\d+)?|[A-Za-z])"
        if len(parts) == 2 and all(re.fullmatch(atom, p) for p in parts):
            txt = f"{parts[0]}/{parts[1]}"
    return txt


MATH_NOISE = set("|~¢{}[]\\^`_©®°·—–=<>/")


def _looks_like_junk(text: str) -> bool:
    """OCR output that is mostly symbols - an unreadable rendering of maths."""
    t = text.strip()
    if not t:
        return True
    alnum = len(JUNK_RE.findall(t))
    if alnum / max(1, len(t)) < 0.35:
        return True
    noise = sum(1 for ch in t if ch in MATH_NOISE)
    return noise / max(1, len(t)) > 0.22


def _line_is_prose(text: str) -> bool:
    """A line of ordinary wording, as opposed to a broken maths rendering."""
    t = text.strip()
    if len(t) < 12:
        return False
    words = [w for w in re.split(r"\s+", t) if len(w) > 2 and w.isalpha()]
    if len(words) < 3:
        return False
    noise = sum(1 for ch in t if ch in MATH_NOISE)
    if noise / max(1, len(t)) > 0.10:
        return False                        # wording wrapped around broken maths
    letters = sum(1 for ch in t if ch.isalpha())
    if letters / max(1, len(t)) <= 0.45:
        return False
    tokens = [w for w in re.split(r"\s+", t) if w]
    junk = 0
    for w in tokens:
        alnum = sum(1 for ch in w if ch.isalnum())
        if alnum / max(1, len(w)) < 0.7 or re.fullmatch(r"[\d.,;:]+", w):
            junk += 1
    return junk / max(1, len(tokens)) <= 0.2


def _ocr_lines(words: list[dict]) -> list[dict]:
    rows: dict[tuple[int, int, int], list[dict]] = {}
    for w in words:
        rows.setdefault((w["block"], w["par"], w["line"]), []).append(w)
    out = []
    for key, ws in rows.items():
        ws = sorted(ws, key=lambda w: w["x0"])
        out.append({"text": " ".join(w["text"] for w in ws),
                    "x0": min(w["x0"] for w in ws), "y0": min(w["y0"] for w in ws),
                    "x1": max(w["x1"] for w in ws), "y1": max(w["y1"] for w in ws),
                    "conf": sum(w["conf"] for w in ws) / len(ws), "words": ws})
    out.sort(key=lambda l: (l["y0"], l["x0"]))
    return out


def _words_to_text(words: list[dict]) -> str:
    """Rebuild reading order from OCR word boxes."""
    if not words:
        return ""
    rows: dict[tuple[int, int, int], list[dict]] = {}
    for w in words:
        rows.setdefault((w["block"], w["par"], w["line"]), []).append(w)
    lines = []
    for key in sorted(rows, key=lambda k: (min(w["y0"] for w in rows[k]),
                                           min(w["x0"] for w in rows[k]))):
        ws = sorted(rows[key], key=lambda w: w["x0"])
        lines.append(" ".join(w["text"] for w in ws))
    return "\n".join(lines)


def _ocr_regions(doc, regions: list[Region], split_figures: bool = False,
                 retry_sparse: bool = False):
    """OCR a set of regions.

    With `split_figures`, the rendered crop is also analysed for artwork: the
    words that belong to the diagram are held back from the text and the diagram
    itself is returned as its own region, so the cell keeps editable text and the
    picture stays a picture.
    """
    chunks, confs = [], []
    figure_regions: list[Region] = []
    for r in regions:
        figures_before = len(figure_regions)
        png, clip = doc.render_region_clip(r, dpi=CONFIG.ocr_dpi, pad=1.0)
        if not png:
            continue
        words = ocr_word_boxes(png)
        had_words = bool(words)
        if split_figures and words:
            figs, kept = bitmap_figures(png, words)
            for box in figs:
                pdf_box = px_box_to_pdf(box, (clip[0], clip[1]), CONFIG.ocr_dpi)
                figure_regions.append(Region(r.page, *pdf_box))
            # Mathematics is text, not artwork.  Keep every OCR token outside
            # a positively identified diagram; low-confidence formula text is
            # flagged later instead of silently becoming an image.
            words = kept
        txt = _words_to_text(words)
        conf = (sum(w["conf"] for w in words) / len(words)) if words else -1.0
        if retry_sparse and (not txt or _looks_like_junk(txt) or conf < CONFIG.ocr_min_conf):
            # Short options and isolated formulae are often segmented poorly by
            # PSM 6.  PSM 7 recovers many fractions/powers as one editable line.
            alt, alt_conf = ocr_png(png, psm=7)
            if alt and not _looks_like_junk(alt) and alt_conf > conf:
                txt, conf = alt, alt_conf
                # If the alternative confidently reads the whole region, the
                # earlier residual-ink candidate was formula typography.
                del figure_regions[figures_before:]
            else:
                math = recognize_formula(png, words)
                if math.text and math.confidence >= conf:
                    txt, conf = math.text, math.confidence
        if not txt and not had_words:
            # OCR found nothing at all; try the single-line mode before giving up.
            # (When words WERE found and then deliberately moved into an image
            # band, re-OCRing would put the same unreadable maths back.)
            txt, conf = ocr_png(png, psm=7)
        if txt:
            chunks.append(txt)
            if conf >= 0:
                confs.append(conf)
    mean = (sum(confs) / len(confs)) if confs else None
    return "\n".join(chunks), mean, figure_regions


def _regions_are_small(regions: list[Region]) -> bool:
    """True for a short label-sized area (a plain option value like "10k Ω")."""
    return all(r.height <= 34 and r.width <= 150 for r in regions)


def _ocr_field(doc, regions: list[Region], want_text: bool,
               is_option: bool = False, precomputed=None) -> Field:
    """Build a cell from an NTA region: text as text, artwork as its own image.

    The whole region is only kept as a picture when OCR cannot produce usable
    text (a pure-maths option, say) - never as a way of avoiding extraction.
    """
    content = [r for r in regions if r.valid()]
    f = Field()
    if not content:
        return f
    if want_text and tesseract_available():
        # Split genuine residual artwork for both stems and options.  Formula
        # typography remains OCR text even when confidence is low.
        raw, conf, figs = (precomputed if precomputed is not None
                           else _ocr_regions(doc, content, split_figures=True,
                                             retry_sparse=is_option))
        f.text = _clean_ocr_text(raw, strip_option_id=is_option)
        f.from_ocr = True
        f.ocr_conf = conf
        f.regions = list(figs)
        # Trust the text when OCR is confident and the result is not symbol soup;
        # a graph or structure rendered as an option gives short, low-confidence
        # output and is kept as the picture it is.
        if not f.text and figs:
            f.flags.append("artwork_only_cell")
        elif not f.text:
            # Do not mislabel unreadable formula typography as a diagram.
            f.flags.append("ocr_empty_needs_review")
        if f.text and (_looks_like_junk(f.text) or
                       (conf is not None and conf < CONFIG.ocr_min_conf)):
            f.flags.append("low_ocr_confidence")
    else:
        f.regions = content
        f.flags.append("image_only")
    return f


def extract(doc, meta: PaperMeta, want_ocr: bool = True) -> tuple[list[Question], list[str]]:
    warnings: list[str] = []
    items = _collect(doc)
    if not items:
        return [], ["no text markers found in NTA paper"]

    # ---- 1. cut the item stream into question instances -------------------
    instances: list[dict] = []
    subject, section = "", ""
    cur: dict | None = None
    for it in items:
        if it["kind"] == "section":
            subject, section = it["subject"], it["section"]
            if subject.lower().startswith("mathematic"):
                subject = "Mathematics"
            continue
        if it["kind"] == "qhead":
            if cur is not None:
                cur["end"] = it
                instances.append(cur)
            cur = {"head": it, "number": it["number"], "qid": it["qid"],
                   "qtype": it["qtype"], "subject": subject, "section": section,
                   "marks": None, "options_label": None, "option_ids": [],
                   "meta_after": [], "end": None}
            continue
        if cur is None:
            continue
        if it["kind"] == "marks" and cur["marks"] is None:
            cur["marks"] = it
        elif it["kind"] == "options_label" and cur["options_label"] is None:
            cur["options_label"] = it
        elif it["kind"] == "option_id":
            cur["option_ids"].append(it)
        elif it["kind"] == "meta":
            cur["meta_after"].append(it)
    if cur is not None:
        instances.append(cur)

    # ---- 2. de-duplicate: NTA renders every question twice -----------------
    by_qid: dict[str, list[dict]] = {}
    for inst in instances:
        by_qid.setdefault(inst["qid"], []).append(inst)

    def completeness(inst: dict) -> tuple[int, float]:
        n_opts = len(inst["option_ids"])
        head = inst["head"]
        end = inst["end"]
        span = 0.0
        if end is not None:
            span = (end["page"] - head["page"]) * 1000 + (end["y0"] - head["y1"])
        return (n_opts, span)

    def stem_regions_of(inst: dict) -> list[Region]:
        stem_start = inst["marks"] or inst["head"]
        tail_meta = [m for m in inst["meta_after"]
                     if (m["page"], m["y0"]) > (stem_start["page"], stem_start["y1"])]
        stem_end = inst["options_label"] or (tail_meta[0] if tail_meta else inst["end"])
        return _region_between(doc, stem_start, stem_end)

    chosen: list[dict] = []
    multilingual = 0
    for qid, group in by_qid.items():
        group.sort(key=completeness, reverse=True)
        group = [g for g in group if len(g["option_ids"]) == len(group[0]["option_ids"])] or group
        if len(group) == 1 or not (want_ocr and tesseract_available()):
            best = group[0]
            best["_stem_ocr"] = None
        else:
            # every question is printed twice (English + Hindi); pick the English one
            scored = []
            for inst in group[:3]:
                regs = stem_regions_of(inst)
                raw, conf, figs = _ocr_regions(doc, regs, split_figures=True)
                scored.append((_english_score(_clean_ocr_text(raw), conf), inst,
                               (raw, conf, figs)))
            scored.sort(key=lambda s: s[0], reverse=True)
            best = scored[0][1]
            best["_stem_ocr"] = scored[0][2]
            multilingual += 1
            if scored[0][0] < 20:
                best["_language_uncertain"] = True
        chosen.append(best)
    chosen.sort(key=lambda i: (i["head"]["page"], i["head"]["y0"]))
    if multilingual:
        warnings.append(f"{multilingual} questions had multiple language renderings; "
                        "the English rendering was selected by OCR scoring")

    # ---- 3. build questions ----------------------------------------------
    questions: list[Question] = []
    for inst in chosen:
        q = Question(number=inst["number"], question_id=f"Q{inst['number']}")
        q.subject = inst["subject"]
        q.section = inst["section"]
        q.qtype = "SA" if inst["qtype"].upper() == "SA" else "MCQ"

        stem_start = inst["marks"] or inst["head"]
        # only metadata printed *below* the stem can close it
        tail_meta = [m for m in inst["meta_after"]
                     if (m["page"], m["y0"]) > (stem_start["page"], stem_start["y1"])]
        stem_end = inst["options_label"] or (tail_meta[0] if tail_meta else inst["end"])
        stem_regions = _region_between(doc, stem_start, stem_end)
        source_pages = {r.page for r in stem_regions}
        q.question = _ocr_field(doc, stem_regions, want_ocr,
                                precomputed=inst.get("_stem_ocr"))
        if inst.get("_language_uncertain"):
            q.flag("language_selection_uncertain")

        opt_ids = inst["option_ids"][:4]
        if q.qtype == "MCQ":
            if len(opt_ids) < 4:
                q.flag("missing_option_markers")
            bounds = _option_bounds(doc, inst, opt_ids)
            for i, oid in enumerate(opt_ids):
                regs = _option_region_from_artwork(doc, oid)
                if not regs:
                    start, end = bounds[i]
                    regs = _region_between(doc, start, end, left=oid["x0"] - 1)
                    q.flag(f"option_{LETTERS[i].lower()}_region_estimated")
                source_pages.update(r.page for r in regs)
                q.options[LETTERS[i]] = _ocr_field(doc, regs, want_ocr, is_option=True)
        else:
            q.flag("numeric_answer_question")

        q.pages = sorted(source_pages)
        if not q.question.has_content():
            q.flag("empty_question_content")
        questions.append(q)

    # ---- 4. sanity -------------------------------------------------------
    if not questions:
        warnings.append("NTA segmentation produced no questions")
    seen = {}
    for q in questions:
        key = (q.subject, q.section, q.number)
        if key in seen:
            q.flag("duplicate_question_number")
        seen[key] = True
    warnings.append("no answer key inside NTA question-paper PDF (answers left blank)")
    return questions, warnings
