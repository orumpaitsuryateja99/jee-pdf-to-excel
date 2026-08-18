"""Shared machinery for marker-driven question segmentation.

Every text-layer family (MathonGo, Career Point, FIITJEE, Aakash, generic
IIT-JEE / JEE Advanced) is the same problem: a linear stream of positioned text
lines with markers for question start, option labels, answers and solutions.
This module turns that stream into `Question` objects *with* the PDF regions each
field occupies, so the Excel writer can embed a faithful crop next to the text.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable, Optional

from ..figures import inside_any
from ..model import Field, Question, Region
from ..textstream import Line
from ..textutil import clean_text, garble_ratio, is_header_footer, looks_like_formula, reflow_prose

OPTION_LABELS = ["A", "B", "C", "D"]
NUM_TO_LETTER = {"1": "A", "2": "B", "3": "C", "4": "D"}


@dataclass
class Segment:
    """A horizontal slice of one line (a line can hold several options)."""
    page: int
    column: int
    x0: float
    y0: float
    x1: float
    y1: float
    text: str
    marker: Optional[str] = None      # 'q' | 'opt:A' | 'ans' | 'sol' | None
    number: str = ""


@dataclass
class FamilySpec:
    name: str
    q_marker: re.Pattern
    opt_marker: re.Pattern           # must expose group 1 = label token
    ans_marker: Optional[re.Pattern] = None
    sol_marker: Optional[re.Pattern] = None
    section_markers: dict[str, re.Pattern] = field(default_factory=dict)
    stop_marker: Optional[re.Pattern] = None
    answer_value: Optional[re.Pattern] = None   # value inside the answer line
    inline_options: bool = True      # options may share a line
    numbered: bool = True            # False when the paper prints no question numbers
    drop_lines: tuple[re.Pattern, ...] = ()


# A subject banner may be printed as "PHYSICS", "PART - A (PHYSICS)",
# "PART I : PHYSICS", "Physics Section A", ... - always a short line.
_SUBJ_PREFIX = r"^\s*(?:part\s*[-–—:]?\s*[a-c1-3]?\s*[:\-–—]?\s*)?[\(\[]?\s*"
_SUBJ_SUFFIX = r"\s*[\)\]]?\s*(?:section\s*[-–:]?\s*[ab12])?\s*[:.]?\s*$"
SUBJECT_PATTERNS = {
    "Physics": re.compile(_SUBJ_PREFIX + r"(physics)" + _SUBJ_SUFFIX, re.I),
    "Chemistry": re.compile(_SUBJ_PREFIX + r"(chemistry)" + _SUBJ_SUFFIX, re.I),
    "Mathematics": re.compile(_SUBJ_PREFIX + r"(mathematics|mathematic|maths)" + _SUBJ_SUFFIX, re.I),
}
SECTION_RE = re.compile(r"^\s*section\s*[-–:]?\s*(A|B|1|2|3|4|I|II|III|IV)\b", re.I)
PART_HEADER_RE = re.compile(r"^\s*part\s*[-–:]?\s*(?:[a-c1-3]|I|II|III)\b", re.I)
INSTRUCTIONS_HEADER_RE = re.compile(
    r"^\s*(important\s+)?(general\s+)?instructions\s*:?\s*$|"
    r"read\s+carefully\s+the\s+instructions|read\s+the\s+following\s+instructions", re.I)


# --------------------------------------------------------------------------
# char-offset -> x coordinate
# --------------------------------------------------------------------------
def _x_at_offset(line: Line, offset: int) -> float:
    """Approximate the x coordinate of a character offset inside a merged line."""
    if not line.spans:
        return line.x0
    pos = 0
    prev_x1 = None
    for sp in line.spans:
        if prev_x1 is not None and sp["x0"] - prev_x1 > 1.2:
            pos += 1                                   # the synthetic space
            if pos > offset:
                return prev_x1
        text = sp["text"]
        if pos + len(text) > offset:
            frac = (offset - pos) / max(1, len(text))
            return sp["x0"] + frac * (sp["x1"] - sp["x0"])
        pos += len(text)
        prev_x1 = sp["x1"]
    return line.x1


def split_line_by_options(line: Line, spec: FamilySpec) -> list[Segment]:
    """Split one visual line into segments at option markers."""
    text = line.text
    matches = [m for m in spec.opt_marker.finditer(text)]
    if spec.inline_options:
        matches = [m for m in matches if m.start() == 0 or text[m.start() - 1] in " \t([{"]
    else:
        matches = [m for m in matches if m.start() == 0]
    if not matches:
        return [Segment(line.page, line.column, line.x0, line.y0, line.x1, line.y1, text)]
    segs: list[Segment] = []
    if matches[0].start() > 0:
        head = text[:matches[0].start()].strip()
        if head:
            segs.append(Segment(line.page, line.column, line.x0, line.y0,
                                _x_at_offset(line, matches[0].start()), line.y1, head))
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        chunk = text[m.end():end].strip()
        label = normalise_label(marker_number(m))
        x0 = _x_at_offset(line, m.start())
        x1 = _x_at_offset(line, end) if i + 1 < len(matches) else line.x1
        segs.append(Segment(line.page, line.column, x0, line.y0, x1, line.y1,
                            chunk, marker=f"opt:{label}" if label else None))
    return segs


def normalise_label(token: str) -> str:
    t = (token or "").strip().strip("().[] ").upper()
    if t in NUM_TO_LETTER:
        return NUM_TO_LETTER[t]
    if t in OPTION_LABELS:
        return t
    return ""


# --------------------------------------------------------------------------
# region accumulation
# --------------------------------------------------------------------------
class RegionBuilder:
    """Collect segments and emit one bounding region per (page, column) run."""

    def __init__(self) -> None:
        self._runs: list[dict] = []

    def add(self, seg: Segment) -> None:
        if self._runs:
            last = self._runs[-1]
            if last["page"] == seg.page and last["column"] == seg.column:
                last["x0"] = min(last["x0"], seg.x0)
                last["y0"] = min(last["y0"], seg.y0)
                last["x1"] = max(last["x1"], seg.x1)
                last["y1"] = max(last["y1"], seg.y1)
                return
        self._runs.append({"page": seg.page, "column": seg.column,
                           "x0": seg.x0, "y0": seg.y0, "x1": seg.x1, "y1": seg.y1})

    def regions(self) -> list[Region]:
        return [Region(r["page"], r["x0"], r["y0"], r["x1"], r["y1"]) for r in self._runs]


PAGE_NUMBER_RE = re.compile(r"^\s*[-–]?\s*\d{1,3}\s*[-–]?\s*$")


def _is_page_furniture(seg: Segment) -> bool:
    """Page numbers only count as furniture when they sit in a page margin."""
    if PAGE_NUMBER_RE.match(seg.text):
        return seg.y1 < 55 or seg.y0 > 745
    return is_header_footer(seg.text)


UNUSABLE_GARBLE_RATIO = 0.15


def _bounding_region(segments: list[Segment]) -> Region | None:
    """One Region spanning every segment (used as a last-resort crop)."""
    real = [s for s in segments if s.text.strip()]
    if not real:
        return None
    # a fallback crop only makes sense for a single (page, column) run
    page, column = real[0].page, real[0].column
    same = [s for s in real if s.page == page and s.column == column]
    return Region(page, min(s.x0 for s in same), min(s.y0 for s in same),
                  max(s.x1 for s in same), max(s.y1 for s in same))


def make_field(segments: list[Segment], drop_headers: bool = True,
               figures: dict[int, list] | None = None) -> Field:
    """Build a cell from text segments.

    Text that is drawn *inside* a figure (axis labels, circuit values) stays with
    the figure image and is kept out of the text cell, so the cell reads as the
    question does and the picture carries the rest.

    A cell must never end up silently empty when the PDF actually had content
    there, and it must never carry text so corrupted (broken symbol-font maths)
    that it would mislead a reader.  In both cases a crop of the original
    region stands in for the text instead - faithful, even if not editable.
    """
    texts: list[str] = []
    for seg in segments:
        if drop_headers and _is_page_furniture(seg):
            continue
        if figures and inside_any((seg.x0, seg.y0, seg.x1, seg.y1),
                                  figures.get(seg.page, []), pad=3.0):
            continue                       # this text is part of the picture
        if seg.text.strip():
            texts.append(seg.text)
    raw = "\n".join(texts)
    txt = clean_text(raw)
    ratio = garble_ratio(raw)
    f = Field(text=txt)
    f.garbled = ratio > 0.02

    if not txt and any(s.text.strip() for s in segments):
        # every segment was filtered out (furniture / inside a figure) even
        # though the PDF had real content here - fall back to a faithful crop
        region = _bounding_region(segments)
        if region is not None:
            f.regions = [region]
            f.flags.append("empty_after_filtering_fallback_image")
    elif txt and ratio > UNUSABLE_GARBLE_RATIO:
        # text this corrupted (broken symbol-font maths) would mislead more
        # than it helps - show the true crop instead of guessing
        region = _bounding_region(segments)
        if region is not None:
            f.text = ""
            f.regions = [region]
            f.flags.append("garbled_text_replaced_with_image")
        else:
            f.flags.append("garbled_text")
    elif f.garbled:
        f.flags.append("garbled_text")
    if looks_like_formula(txt):
        f.flags.append("formula")
    return f


# --------------------------------------------------------------------------
# main segmentation loop
# --------------------------------------------------------------------------
def _marker_ranges(segs: list[Segment]) -> list[tuple[str, float, float]]:
    """Column bands for the options on a marker line.

    A band runs from its own marker to the NEXT marker; the last band runs to the
    right edge of the page, because a stacked fraction's numerator/denominator is
    usually wider than the `(4)` label itself.
    """
    marks = [s for s in segs if s.marker and s.marker.startswith("opt:")]
    out = []
    for i, s in enumerate(marks):
        x1 = marks[i + 1].x0 if i + 1 < len(marks) else 10_000.0
        out.append((s.marker.split(":", 1)[1], s.x0, x1))
    return out


PROSE_RE = re.compile(r"[A-Za-z]{4,}")


def _is_stacked_row(line: Line, parts: list[tuple[str, "Segment"]]) -> bool:
    """True when a line looks like the numerator row of stacked-fraction options.

    Prose (a stem line that merely spans the page) must never be chopped into
    option columns, so anything with real words is rejected.
    """
    text = line.text.strip()
    if len(text) > 40 or PROSE_RE.search(text):
        return False
    return all(len(seg.text) <= 16 for _lab, seg in parts)


def _split_by_ranges(line: Line, ranges: list[tuple[str, float, float]]) -> list[tuple[str, Segment]]:
    """Distribute one continuation line across a previous line's option columns.

    JEE papers print stacked fractions, so an option's numerator sits on the line
    ABOVE the `(1) (2) (3) (4)` marker line and its denominator on the line
    BELOW.  Both must land in the right option column, not in the stem or in the
    last option seen.
    """
    if not ranges or not line.spans:
        return []
    buckets: dict[str, list[dict]] = {}
    for sp in line.spans:
        cx = (sp["x0"] + sp["x1"]) / 2
        for label, x0, x1 in ranges:
            if x0 - 6 <= cx <= x1 + 6:
                buckets.setdefault(label, []).append(sp)
                break
    out = []
    for label, sps in buckets.items():
        text = "".join(s["text"] for s in sps).strip()
        if not text:
            continue
        out.append((label, Segment(line.page, line.column,
                                   min(s["x0"] for s in sps), min(s["y0"] for s in sps),
                                   max(s["x1"] for s in sps), max(s["y1"] for s in sps),
                                   text)))
    return out


def marker_number(match: re.Match) -> str:
    """First non-empty capture group of a question-marker match."""
    for g in match.groups():
        if g:
            return g
    return ""


def _accept_marker(token: str, current: Optional[dict], last_number: Optional[int],
                   after_heading: bool = False) -> bool:
    if token == "":
        return True                 # unnumbered paper: every marker is a question
    """Guard against numbered lines inside worked solutions.

    Solutions are full of lines like "8." or "2. " that look exactly like a
    question marker, so a marker is only honoured when it continues the printed
    numbering, restarts a section at 1, or follows an already complete question.
    """
    try:
        num = int(token)
    except ValueError:
        return False
    if current is None or last_number is None:
        return True
    if num == last_number + 1:
        return True
    if after_heading:
        # a printed section/subject banner legitimately restarts the numbering
        return True
    complete = len(current.get("options", {})) >= 2 or bool(current.get("answer"))
    stub = not complete and len(" ".join(sg.text for sg in current.get("stem", []))) < 40
    if num == 1:
        # a restart at 1 is a new section/subject - always honour it
        return True
    if num < last_number and stub:
        # we are inside an answer-key grid or similar noise: let the real
        # numbering take over again
        return True
    if complete and last_number < num <= last_number + 3:
        # tolerate a small gap (a question dropped by the publisher); a big jump
        # is almost always a numbered line inside a worked solution
        return True
    return False


def segment_questions(lines: Iterable[Line], spec: FamilySpec,
                      default_subject: str = "",
                      figures: dict[int, list] | None = None) -> list[Question]:
    """Walk the line stream and cut it into questions."""
    current: Optional[dict] = None
    out: list[dict] = []
    subject = default_subject
    section = ""
    pending_ranges: list[tuple[str, float, float]] = []
    last_number: Optional[int] = None
    marker_line_y: Optional[float] = None
    marker_line_page: int = -1
    after_heading = False
    # Cover pages print a numbered "Important Instructions" list (1. Immediately
    # fill in the particulars... 2. The Answer Sheet is kept inside...) whose
    # items match the question-marker pattern exactly.  Marker matches are
    # ignored from an instructions header until the next subject/part header.
    in_preamble = False
    auto_number = 0
    last_plain: Optional[tuple[Line, list]] = None    # (line, target list) for undo
    last_dist: Optional[tuple[Line, list]] = None     # (line, [(label, seg)]) for undo
    # Shared passages are printed before a range of questions.  They belong to
    # every question in that range, not to the preceding question's solution.
    paragraph: Optional[dict] = None

    paragraph_re = re.compile(
        r"paragraph\s+for\s+questions?(?:\s+nos?\.?)?\s+(\d+)\s+"
        r"(?:and|to|[-–])\s+(\d+)", re.I)
    running_header_prefix = re.compile(
        r"^\s*JEE\s*[({]?\s*ADVANCED\s*[)}]?\s*20\d\d\s*[-–]?\s*"
        r"Paper\s*\d*\s*[-–]?\s*PCM\s*[-–]?\s*\d+\s*", re.I)

    def flush() -> None:
        nonlocal current
        if current is not None:
            out.append(current)
            current = None

    lines = list(lines)
    for line in lines:
        raw = line.text.strip()
        cleaned_raw = running_header_prefix.sub("", raw).strip()
        if cleaned_raw != raw:
            if not cleaned_raw:
                continue
            line = _line_like(line, cleaned_raw)
            raw = cleaned_raw
        if not raw:
            continue
        if any(rx.search(raw) for rx in spec.drop_lines):
            continue
        if spec.stop_marker and spec.stop_marker.search(raw):
            flush()
            break

        pm = paragraph_re.search(raw)
        if pm:
            # A running publisher header is sometimes OCRed before the real
            # paragraph heading on the same line.  Keep only the meaningful
            # heading and passage text.
            flush()
            start, end = int(pm.group(1)), int(pm.group(2))
            paragraph = {"start": min(start, end), "end": max(start, end),
                         "segments": [Segment(line.page, line.column, line.x0, line.y0,
                                              line.x1, line.y1, raw[pm.start():])],
                         "pages": {line.page}}
            pending_ranges = []
            last_plain = None
            continue

        if INSTRUCTIONS_HEADER_RE.search(raw):
            in_preamble = True

        # subject / section headings ------------------------------------
        if len(raw) < 48:
            for subj, rx in SUBJECT_PATTERNS.items():
                if rx.match(raw):
                    subject = subj
                    after_heading = True
                    in_preamble = False
                    break
            sm = SECTION_RE.match(raw)
            if sm:
                section = f"Section {sm.group(1).upper()}"
                after_heading = True
                in_preamble = False
            if PART_HEADER_RE.match(raw):
                in_preamble = False

        qm = spec.q_marker.match(raw)
        if qm and in_preamble:
            continue           # a numbered item in the instructions, not a question
        if qm and not _accept_marker(marker_number(qm), current, last_number, after_heading):
            qm = None          # a numbered line inside a solution, not a new question
        if qm:
            qnum_text = marker_number(qm)
            try:
                qnum = int(qnum_text)
                last_number = qnum
            except ValueError:
                qnum = None
                last_number = None
            auto_number += 1
            flush()
            pending_ranges = []
            last_plain = None
            after_heading = False
            current = {"number": marker_number(qm) or str(auto_number),
                       "auto_numbered": not marker_number(qm), "subject": subject, "section": section,
                       "stem": [], "options": {}, "answer": [], "solution": [],
                       "state": "stem", "pages": set()}
            if paragraph is not None and qnum is not None and \
                    paragraph["start"] <= qnum <= paragraph["end"]:
                current["stem"].extend(paragraph["segments"])
                current["pages"].update(paragraph["pages"])
                if qnum >= paragraph["end"]:
                    # This question has received its copy; do not leak the
                    # passage into later unrelated questions.
                    paragraph = None
            segs = split_line_by_options(line, spec)
            if segs:
                # drop the printed question number from the stem text
                segs[0].text = qm.re.sub("", segs[0].text, count=1).strip()
            for seg in segs:
                _consume(current, seg)
            current["pages"].add(line.page)
            continue

        if current is None:
            if paragraph is not None:
                paragraph["segments"].append(
                    Segment(line.page, line.column, line.x0, line.y0,
                            line.x1, line.y1, raw))
                paragraph["pages"].add(line.page)
            continue
        current["pages"].add(line.page)

        if spec.ans_marker and spec.ans_marker.match(raw):
            pending_ranges = []
            last_plain = None
            current["state"] = "answer"
            m = spec.ans_marker.match(raw)
            tail = raw[m.end():].strip()
            current["answer"].append(Segment(line.page, line.column, line.x0, line.y0,
                                             line.x1, line.y1, tail or m.group(0)))
            continue
        if spec.sol_marker and spec.sol_marker.match(raw):
            pending_ranges = []
            last_plain = None
            current["state"] = "solution"
            m = spec.sol_marker.match(raw)
            tail = raw[m.end():].strip()
            if tail:
                current["solution"].append(Segment(line.page, line.column, line.x0,
                                                   line.y0, line.x1, line.y1, tail))
            continue

        if current["state"] in ("answer", "solution"):
            # once the printed answer/solution starts, "(1)" inside the working is
            # part of the maths - never a new option label
            _consume(current, Segment(line.page, line.column, line.x0, line.y0,
                                      line.x1, line.y1, raw))
            last_plain = None
            last_dist = None
            pending_ranges = []
            continue

        segs = split_line_by_options(line, spec)
        ranges = _marker_ranges(segs)
        if ranges:
            # A marker line. The row immediately above it may be the numerator of
            # stacked-fraction options; re-file it under the NEW option columns,
            # whether it previously landed in the stem or under the previous
            # option row.
            if len(ranges) >= 2:
                prev_line = None
                if last_plain is not None:
                    prev_line, prev_target = last_plain
                elif last_dist is not None:
                    prev_line, prev_parts = last_dist
                if prev_line is not None and (
                        prev_line.page == line.page and prev_line.column == line.column
                        and -12 < line.y0 - prev_line.y1 < 26):
                    parts = _split_by_ranges(prev_line, ranges)
                    if len(parts) >= 2 and _is_stacked_row(prev_line, parts):
                        if last_plain is not None:
                            for i, sg in enumerate(list(prev_target)):
                                if sg.page == prev_line.page and abs(sg.y0 - prev_line.y0) < 0.6:
                                    prev_target.pop(i)
                                    break
                        else:
                            for label, sg in prev_parts:
                                bucket = current["options"].get(label, [])
                                if sg in bucket:
                                    bucket.remove(sg)
                        for label, seg in parts:
                            current["options"].setdefault(label, []).append(seg)
            for seg in segs:
                _consume(current, seg)
            pending_ranges = ranges
            marker_line_y, marker_line_page = line.y1, line.page
            last_plain = None
            last_dist = None
            continue

        # a continuation line under a marker line: distribute across columns
        if pending_ranges and marker_line_y is not None and \
                (line.page, line.y0) > (marker_line_page, marker_line_y + 60):
            pending_ranges = []            # too far below: no longer that option row
        if pending_ranges and len(pending_ranges) >= 2:
            parts = _split_by_ranges(line, pending_ranges)
            if len(parts) >= 2 and _is_stacked_row(line, parts):
                for label, seg in parts:
                    current["options"].setdefault(label, []).append(seg)
                last_plain = None
                last_dist = (line, parts)
                continue

        for seg in segs:
            target = _consume(current, seg)
            last_plain = (line, target) if target is not None else None
            last_dist = None

    flush()
    for d in out:
        d["figures"] = figures
    return [_to_question(d) for d in out]


def _line_like(line: Line, text: str) -> Line:
    """A shallow copy of `line` carrying replacement text (spans kept for x math)."""
    return Line(page=line.page, x0=line.x0, y0=line.y0, x1=line.x1, y1=line.y1,
                text=text, column=line.column, spans=line.spans)


def _consume(cur: dict, seg: Segment) -> Optional[list]:
    """Append a segment to the current bucket; return the bucket (for undo)."""
    if seg.marker and seg.marker.startswith("opt:"):
        label = seg.marker.split(":", 1)[1]
        cur["state"] = f"opt:{label}"
        bucket = cur["options"].setdefault(label, [])
        bucket.append(seg)
        return bucket
    state = cur["state"]
    if state == "stem":
        cur["stem"].append(seg)
        return cur["stem"]
    if state.startswith("opt:"):
        bucket = cur["options"].setdefault(state.split(":", 1)[1], [])
        bucket.append(seg)
        return bucket
    if state == "answer":
        cur["answer"].append(seg)
        return cur["answer"]
    if state == "solution":
        cur["solution"].append(seg)
        return cur["solution"]
    return None


ANSWER_VALUE_RE = re.compile(r"\[?\(?\s*([A-Da-d1-4])\s*\)?\]?")
NUMERIC_ANSWER_RE = re.compile(r"(-?\d+(?:\.\d+)?)")


def _geometry(segments: list[Segment]):
    """(page, column, y0, y1, x0, x1, carries_text) per segment.

    `carries_text` distinguishes a line the extractor actually read from a
    marker-only or empty fragment, so a fallback crop can start below the last
    line of real wording rather than below OCR debris.
    """
    out = []
    for s in segments:
        readable = len(re.sub(r"[^A-Za-z0-9]", "", s.text)) >= 3
        out.append((s.page, s.column, s.y0, s.y1, s.x0, s.x1, readable))
    return out


def _to_question(d: dict) -> Question:
    q = Question(number=str(d["number"]), question_id=f"Q{d['number']}")
    if d.get("auto_numbered"):
        q.flag("numbering_assigned_by_order_paper_prints_none")
    q.subject = d["subject"]
    q.section = d["section"]
    q.pages = sorted(d["pages"])
    figures = d.get("figures")
    q.question = make_field(d["stem"], figures=figures)
    q.question.text = reflow_prose(q.question.text)
    q.geometry["question"] = _geometry(d["stem"])
    for label in list(OPTION_LABELS) + [l for l in d["options"] if l not in OPTION_LABELS]:
        if label in d["options"]:
            q.options[label] = make_field(d["options"][label], figures=figures)
            q.options[label].text = reflow_prose(q.options[label].text)
            q.geometry[f"option_{label.lower()}"] = _geometry(d["options"][label])
    if d["answer"]:
        raw = clean_text(" ".join(s.text for s in d["answer"]))
        q.answer, q.answer_source = parse_answer(raw, has_options=len(q.options) >= 2)
    if not q.options:
        q.qtype = "SA"
    if d["solution"]:
        q.explanation = make_field(d["solution"], figures=figures)
        q.explanation.text = reflow_prose(q.explanation.text)
        q.geometry["explanation"] = _geometry(d["solution"])
    return q


def parse_answer(raw: str, has_options: bool) -> tuple[str, str]:
    """Normalise a printed answer.

    MCQ answers become A-D; numeric/integer answers are preserved verbatim;
    multiple-correct answers are kept as a comma list.
    """
    raw = raw.strip().strip(":=")
    if not raw:
        return "", ""
    body = raw[:60]
    if has_options:
        letters = re.findall(r"(?<![A-Za-z])([A-D])(?![A-Za-z])", body.upper())
        if len(set(letters)) > 1:
            return ",".join(sorted(set(letters))), "paper"
        digits = re.findall(r"(?<!\d)([1-4])(?!\d)", body)
        if letters and not digits:
            return letters[0], "paper"
        if digits and not letters:
            if len(set(digits)) > 1:
                return ",".join(NUM_TO_LETTER[d] for d in sorted(set(digits))), "paper"
            return NUM_TO_LETTER[digits[0]], "paper"
        if letters and digits:
            return letters[0], "paper"
    m = NUMERIC_ANSWER_RE.search(body)
    if m:
        return m.group(1), "paper"
    return body.strip()[:40], "paper"
