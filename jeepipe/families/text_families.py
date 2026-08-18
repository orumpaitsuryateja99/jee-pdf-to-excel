"""Marker specs + extraction for every text-layer family."""
from __future__ import annotations

import re

from ..model import PaperMeta, Question
from ..assign import assign_figures, drop_typography, fill_empty_fields_with_crops
from ..figures import page_figures
from ..textstream import Line, doc_lines, document_column_split
from ..textutil import clean_text
from .base import FamilySpec, NUM_TO_LETTER, segment_questions

# --------------------------------------------------------------------------
# option-marker patterns
# --------------------------------------------------------------------------
# "Q.2", "Q2.", "2.", "*2." and "2)" are all question markers in this corpus;
# a bare number is only a marker when punctuation or a leading Q backs it up.
Q_MARKER = re.compile(
    r"^[#*\"'~]?\s*(?:Q\s*[.\-:]?\s*(\d{1,3})\s*[.):;]?|(\d{1,3})\s*[.):;])(?=\s|$)")
Q_MARKER_MATHONGO = re.compile(r"^Q\s*\.?\s*(\d{1,3})\s*[.)]")
OPT_PAREN_NUM = re.compile(r"\(\s*([1-4])\s*\)")
OPT_PAREN_ALPHA = re.compile(r"\(\s*([A-D])\s*\)")
OPT_ANY = re.compile(
    r"\(\s*([A-D1-4])\s*\)|(?<![A-Za-z0-9])([ABD])\)|(?<![A-Za-z0-9])(C)(?:c)?\)",
    re.I,
)

DROP_COMMON = (
    re.compile(r"space for rough work", re.I),
    # section instruction blocks: these contain "(1), (2), (3) and (4)" and would
    # otherwise be swallowed as options of the preceding question
    re.compile(r"out of which\s+ONLY\s+ONE", re.I),
    re.compile(r"This (section|part) contains", re.I),
    re.compile(r"^\s*Multiple Choice Questions", re.I),
    re.compile(r"Choose the correct answer\s*:?\s*$", re.I),
    re.compile(r"has four options|each question has", re.I),
    re.compile(r"^\s*\(One Options? Correct", re.I),
    re.compile(r"Answer to each question is a NUMERICAL", re.I),
    re.compile(r"test paper consists of", re.I),
    re.compile(r"maximum marks are", re.I),
    re.compile(r"^\s*Read the following instructions", re.I),
    re.compile(r"marking scheme", re.I),
    re.compile(r"^\s*General Instructions", re.I),
    re.compile(r"^\s*www\.", re.I),
    re.compile(r"careerpoint\.ac\.in|fiitjee\.com|mathongo", re.I),
    re.compile(r"^\s*Join the Most Relevant", re.I),
)

SPECS: dict[str, FamilySpec] = {
    "mathongo": FamilySpec(
        name="mathongo",
        q_marker=Q_MARKER_MATHONGO,
        opt_marker=OPT_ANY,
        sol_marker=None,
        stop_marker=re.compile(r"^\s*ANSWER\s*KEYS?\s*$", re.I),
        drop_lines=DROP_COMMON,
    ),
    "career_point": FamilySpec(
        name="career_point",
        q_marker=Q_MARKER,
        opt_marker=OPT_ANY,
        ans_marker=re.compile(r"^Ans\s*\.?\s*"),
        sol_marker=re.compile(r"^Sol\s*\.?\s*"),
        drop_lines=DROP_COMMON,
    ),
    "fiitjee": FamilySpec(
        name="fiitjee",
        q_marker=Q_MARKER,
        opt_marker=OPT_ANY,
        ans_marker=re.compile(r"^Ans\s*\.?\s*"),
        sol_marker=re.compile(r"^Sol\s*\.?\s*"),
        drop_lines=DROP_COMMON,
    ),
    "aakash": FamilySpec(
        name="aakash",
        q_marker=Q_MARKER,
        opt_marker=OPT_ANY,
        ans_marker=re.compile(r"^Answer\s*"),
        sol_marker=re.compile(r"^Sol\s*\.?\s*"),
        drop_lines=DROP_COMMON,
    ),
    "generic_text": FamilySpec(
        name="generic_text",
        q_marker=Q_MARKER,
        opt_marker=OPT_ANY,
        ans_marker=re.compile(r"^Ans(?:wer)?\s*\.?\s*"),
        sol_marker=re.compile(r"^Sol(?:ution)?\s*\.?\s*"),
        drop_lines=DROP_COMMON,
    ),
}
# 2022 "memory based" papers print no question numbers at all: each item is
# "Question: ... Answer: ... Solution: ..." with no options.
SPECS["memory_based"] = FamilySpec(
    name="memory_based",
    q_marker=re.compile(r"^Question\s*[:.\-]\s*", re.I),
    opt_marker=OPT_ANY,
    ans_marker=re.compile(r"^Answer\s*[:.\-]\s*", re.I),
    sol_marker=re.compile(r"^Solution\s*[:.\-]\s*", re.I),
    drop_lines=DROP_COMMON,
    numbered=False,
)
SPECS["scanned"] = SPECS["generic_text"]


def best_spec(lines, candidates: list[str], default_subject: str = "",
              figures: dict | None = None):
    """Segment with each candidate spec and keep the most convincing result."""
    best_name, best_qs, best_score = candidates[0], [], -1.0
    for name in candidates:
        spec = SPECS[name]
        qs = segment_questions(lines, spec, default_subject=default_subject,
                               figures=figures)
        with_opts = sum(1 for q in qs if len(q.options) >= 2)
        with_text = sum(1 for q in qs if len((q.question.text or "")) > 30)
        score = 2.0 * with_opts + with_text + 0.1 * len(qs)
        if score > best_score:
            best_name, best_qs, best_score = name, qs, score
    return best_name, best_qs


# --------------------------------------------------------------------------
# answer keys printed as a block at the end of the paper
# --------------------------------------------------------------------------
KEY_ENTRY = re.compile(r"(?<![\d.])(\d{1,3})\s*[.)]\s*\(?\s*([A-D1-4])\s*\)?")
KEY_HEADER = re.compile(r"ANSWER\s*KEYS?|ANSWERS?\s*$", re.I)


def parse_answer_key_block(text: str) -> dict[str, str]:
    """Parse a trailing '1. (3) 2. (1) ...' answer-key block."""
    out: dict[str, str] = {}
    m = KEY_HEADER.search(text)
    tail = text[m.end():] if m else text
    for num, val in KEY_ENTRY.findall(tail):
        letter = NUM_TO_LETTER.get(val, val.upper())
        if letter in "ABCD" and num not in out:
            out[num] = letter
    return out


def find_answer_key_text(doc, last_n: int = 4) -> str:
    start = max(0, len(doc) - last_n)
    return clean_text("\n".join(doc.page_text(i) for i in range(start, len(doc))))


# --------------------------------------------------------------------------
def extract(doc, meta: PaperMeta) -> tuple[list[Question], list[str]]:
    """Extract questions from a text-layer paper."""
    warnings: list[str] = []
    spec = SPECS.get(meta.family, SPECS["generic_text"])
    lines: list[Line] = doc_lines(doc, detect_columns=True)

    # figures first: the text cells must not contain what the picture shows
    split = document_column_split(doc)
    figures = {i: page_figures(doc, i, column_split=split) for i in range(len(doc))}
    figures = drop_typography(figures, lines)

    questions = segment_questions(lines, spec, default_subject=meta.subject_scope,
                                  figures=figures)
    if len(questions) < 5:
        name, alt = best_spec(lines, ["generic_text", "memory_based", "mathongo"],
                              meta.subject_scope, figures=figures)
        if len(alt) > len(questions):
            warnings.append(f"family spec '{meta.family}' matched {len(questions)} questions; "
                            f"fell back to '{name}' with {len(alt)}")
            spec, questions = SPECS[name], alt

    assigned, unassigned = assign_figures(questions, figures, column_split=split)
    page_h = 792.0
    try:
        page_h = doc.page(0).rect.height
    except Exception:  # noqa: BLE001
        pass
    filled = fill_empty_fields_with_crops(questions, page_height=page_h)
    if filled:
        warnings.append(f"{filled} cells with unreadable text were embedded as crops")
    if assigned or unassigned:
        warnings.append(f"figures: {assigned} attached to a cell, {unassigned} unattributed")
    if unassigned:
        warnings.append("unattributed figures are listed for manual review")

    # answers printed as the first token of a worked solution, e.g. "Sol. (C)"
    lead = re.compile(r"^\(?\s*([A-D])\s*\)?\b")
    for q in questions:
        if not q.answer and q.explanation.text:
            m = lead.match(q.explanation.text.strip())
            if m and len(q.options) >= 2:
                q.answer = m.group(1)
                q.answer_source = "printed solution"
                q.flag("answer_taken_from_solution_lead")

    if spec.stop_marker or meta.family == "mathongo":
        key = parse_answer_key_block(find_answer_key_text(doc, last_n=4))
        if key:
            hit = 0
            for q in questions:
                if q.number in key and not q.answer:
                    q.answer = key[q.number]
                    q.answer_source = "answer key page (same PDF)"
                    hit += 1
            warnings.append(f"answer key matched for {hit}/{len(questions)} questions")
        else:
            warnings.append("no answer-key block found in PDF")
    return questions, warnings
