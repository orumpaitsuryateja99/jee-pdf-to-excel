"""Orchestration: PDF -> questions -> workbook -> validation -> report row."""
from __future__ import annotations

import logging
import re
import time
import traceback
from pathlib import Path
from typing import Any, Optional

from . import families, topics
from .checkpoint import Checkpoint
from .config import CONFIG, IMAGE_COLUMNS
from .excel import write_workbook
from .inventory import build_inventory, is_barch_bplan, pair_solutions, write_inventory
from .model import PaperMeta, PaperResult
from .pdfio import PdfDoc
from .validate import validate_workbook

log = logging.getLogger(__name__)

SUBJECT_ORDER_DEFAULT = ["Physics", "Chemistry", "Mathematics"]


# --------------------------------------------------------------------------
# post-processing
# --------------------------------------------------------------------------
def infer_subject_blocks(result: PaperResult) -> None:
    """Assign subjects when the paper prints no subject headings.

    The paper is split into equal contiguous blocks and each block is scored
    against all three syllabi; the winning syllabus names the block.  Every
    question touched this way is flagged.
    """
    qs = result.questions
    if not qs or all(q.subject for q in qs):
        return
    n = len(qs)
    if n < 6:
        return
    blocks: list[list] = []
    if n % 3 == 0:
        size = n // 3
        blocks = [qs[i:i + size] for i in range(0, n, size)]
    else:
        third = max(1, round(n / 3))
        blocks = [qs[0:third], qs[third:2 * third], qs[2 * third:]]
    for block in blocks:
        if not block:
            continue
        text = " ".join((q.question.text or "") + " " +
                        " ".join(o.text for o in q.options.values()) for q in block)
        scored = []
        for subject in SUBJECT_ORDER_DEFAULT:
            total = 0.0
            for q in block:
                _t, conf = topics.classify(subject, (q.question.text or ""),
                                           [o.text for o in q.options.values()])
                total += conf
            scored.append((total, subject))
        scored.sort(reverse=True)
        best_score, best_subject = scored[0]
        for q in block:
            if not q.subject:
                q.subject = best_subject
                q.flag("subject_inferred_by_block")
        if best_score <= 0:
            for q in block:
                q.flag("subject_uncertain")
    result.warn("subjects inferred from question blocks (no printed subject headings)")


def disambiguate_ids(result: PaperResult) -> None:
    """Keep the printed number, but make ids unique inside the workbook.

    Several papers restart numbering at 1 for every subject.  Renumbering would
    destroy the printed number, so the subject is prefixed instead.
    """
    counts: dict[str, int] = {}
    for q in result.questions:
        counts[q.number] = counts.get(q.number, 0) + 1
    dupes = {k for k, v in counts.items() if v > 1}
    if not dupes:
        return
    prefix = {"Physics": "PHY", "Chemistry": "CHE", "Mathematics": "MAT"}
    used: set[str] = set()
    per_subject_restart = all(
        len({q.subject for q in result.questions if q.number == n}) > 1 for n in dupes)
    for q in result.questions:
        qid = q.question_id
        if q.number in dupes:
            tag = prefix.get(q.subject, "")
            sec = (q.section or "").replace("Section ", "Sec").replace(" ", "")
            tag = "-".join(t for t in (tag, sec) if t) or "SEC"
            qid = f"{tag}-Q{q.number}"
            q.flag("question_id_prefixed_with_subject" if per_subject_restart
                   else "duplicate_printed_number")
        base, n = qid, 2
        while qid in used:
            qid = f"{base}#{n}"
            n += 1
            q.flag("question_id_deduplicated")
        used.add(qid)
        q.question_id = qid
    if per_subject_restart:
        result.warn("printed numbering restarts per subject; ids prefixed with the subject")


def enforce_subject_blocks(result: PaperResult) -> None:
    """Make printed subject sections contiguous in question-number order.

    Subject banners are typeset at the top of a column, so in two-column papers a
    banner can be *read* a few questions after the subject actually changes.  The
    printed sections are contiguous by construction, so we choose the two cut
    points that best agree with the banner labels and relabel the strays.
    """
    qs = [q for q in result.questions if q.subject]
    if len(qs) < 9:
        return
    numbers = [q.number for q in result.questions]
    if len(set(numbers)) != len(numbers):
        return                      # numbering restarts per subject: already contiguous
    try:
        ordered = sorted(result.questions, key=lambda q: int(q.number))
    except ValueError:
        return
    labels = [q.subject for q in ordered]
    order: list[str] = []
    for s in labels:
        if s and s not in order:
            order.append(s)
    if len(order) != 3:
        return
    n = len(ordered)
    best = None
    for i in range(1, n - 1):
        for j in range(i + 1, n):
            blocks = [(0, i, order[0]), (i, j, order[1]), (j, n, order[2])]
            score = sum(1 for a, b, lab in blocks for k in range(a, b) if labels[k] == lab)
            if best is None or score > best[0]:
                best = (score, i, j)
    if not best:
        return
    _score, i, j = best
    # JEE Main papers always carry three equal subject sections; when the banner
    # evidence lands within a few questions of the equal split, trust the exam
    # structure (a banner is typeset at the top of a column and can be *read*
    # slightly after the subject really changes).
    nums = [q.number for q in ordered]
    if n % 3 == 0 and nums == [str(k) for k in range(1, n + 1)]:
        third = n // 3
        if abs(i - third) <= max(1, 0.15 * n) and abs(j - 2 * third) <= max(1, 0.15 * n):
            if (i, j) != (third, 2 * third):
                result.warn("subject boundaries snapped to the paper's three equal sections")
            i, j = third, 2 * third
    changed = 0
    for k, q in enumerate(ordered):
        want = order[0] if k < i else order[1] if k < j else order[2]
        if q.subject != want:
            q.subject = want
            q.flag("subject_corrected_to_printed_section")
            changed += 1
    if changed:
        result.warn(f"{changed} questions relabelled to keep printed subject sections contiguous")


def assign_topics(result: PaperResult) -> None:
    for q in result.questions:
        text = q.question.text or ""
        opts = [o.text for o in q.options.values()]
        topic, conf = topics.classify(q.subject, text, opts)
        q.topic = topic
        q.topic_confidence = conf
        if topic == topics.UNCLASSIFIED:
            q.flag("topic_needs_review")


def apply_uids(result: PaperResult) -> None:
    key = result.meta.paper_key()
    for q in result.questions:
        q.uid = f"{key}::{q.number}"


def check_numbering(result: PaperResult) -> None:
    seen: dict[str, int] = {}
    for q in result.questions:
        seen[q.number] = seen.get(q.number, 0) + 1
    dupes = [k for k, v in seen.items() if v > 1]
    if dupes:
        result.warn(f"duplicate printed question numbers: {sorted(dupes)[:10]}")
        for q in result.questions:
            if seen[q.number] > 1:
                q.flag("duplicate_question_number")
    nums = []
    for q in result.questions:
        try:
            nums.append(int(q.number))
        except ValueError:
            continue
    if nums:
        expected = set(range(min(nums), max(nums) + 1))
        missing = sorted(expected - set(nums))
        if missing:
            result.warn(f"gaps in question numbering: {missing[:15]}")


KEY_ROW_RE = re.compile(r"^[\s\d.,()\[\]A-D:;/-]{0,80}$")


def sanity_filter(result: PaperResult) -> None:
    """Drop obvious non-questions (instruction blocks and answer-key grids)."""
    kept = []
    for q in result.questions:
        text = (q.question.text or "").strip()
        has_body = (bool(q.options) or bool(q.answer) or bool(q.explanation.text)
                    or bool(q.question.regions))
        if not text and not q.question.regions:
            result.warn(f"dropped empty segment at {q.question_id}")
            continue
        if len(text) < CONFIG.min_question_chars and not q.question.regions and not q.options:
            result.warn(f"dropped too-short segment {q.question_id}: {text[:40]!r}")
            continue
        if not has_body and len(text) < 40:
            result.warn(f"dropped stub segment {q.question_id}: {text[:40]!r}")
            continue
        if not has_body and KEY_ROW_RE.match(text):
            # an answer-key grid row such as "1. 3   5. 2   9. 4"
            result.warn(f"dropped answer-key row {q.question_id}: {text[:40]!r}")
            continue
        kept.append(q)
    result.questions = kept


# --------------------------------------------------------------------------
# output naming
# --------------------------------------------------------------------------
def safe_output_path(meta: PaperMeta) -> Path:
    rel = Path(meta.rel_path)
    stem = re.sub(r"[^A-Za-z0-9._ \-()&]+", "_", rel.stem).strip()[:110]
    folder = CONFIG.output_root / rel.parent
    candidate = folder / f"{stem}.xlsx"
    if candidate.exists() or True:
        # always disambiguate with the content hash: two similarly named PDFs
        # can never collide, and re-runs stay stable.
        candidate = folder / f"{stem}__{meta.sha1[:8]}.xlsx"
    return candidate


# --------------------------------------------------------------------------
# main per-paper entry point
# --------------------------------------------------------------------------
def process_paper(meta: PaperMeta, crop_policy: str = "always",
                  out_path: Optional[Path] = None) -> dict[str, Any]:
    from .ocr import reset_ocr_stats
    reset_ocr_stats()
    started = time.time()
    row: dict[str, Any] = {
        "source_pdf": meta.rel_path, "exam": meta.exam, "year": meta.year,
        "paper": meta.paper, "date": meta.date, "shift": meta.shift,
        "paper_code": meta.paper_code, "layout_family": meta.family,
        "pdf_pages": meta.pages, "output_workbook": "", "ocr_used": "no",
        "validation_status": "FAIL", "warnings": "", "failure_reason": "",
        "questions_extracted": 0, "answers_extracted": 0,
        "explanations_extracted": 0, "questions_with_images": 0,
        "questions_needing_review": 0,
    }
    result = PaperResult(meta=meta)
    extract_seconds = write_seconds = validate_seconds = 0.0
    try:
        with PdfDoc(meta.path) as doc:
            meta.pages = len(doc)
            row["pdf_pages"] = meta.pages
            stage = time.perf_counter()
            questions, warnings, ocr_used = families.extract(doc, meta)
            extract_seconds = time.perf_counter() - stage
            result.questions = questions
            result.ocr_used = ocr_used
            for w in warnings:
                result.warn(w)

            sanity_filter(result)
            infer_subject_blocks(result)
            enforce_subject_blocks(result)
            disambiguate_ids(result)
            assign_topics(result)
            apply_uids(result)
            check_numbering(result)

            if not result.questions:
                raise RuntimeError("no questions segmented from this PDF")

            out = out_path or safe_output_path(meta)
            stage = time.perf_counter()
            stats = write_workbook(result, doc, out, crop_policy=crop_policy)
            write_seconds = time.perf_counter() - stage
            result.output_path = str(out)

        stage = time.perf_counter()
        vr = validate_workbook(out, result, stats)
        validate_seconds = time.perf_counter() - stage
        review = [q for q in result.questions
                  if q.flags or not q.answer or
                  (q.qtype == "MCQ" and len(q.options) < 4)]
        try:
            out_label = str(out.relative_to(CONFIG.output_root))
        except ValueError:
            out_label = str(out)
        row.update({
            "output_workbook": out_label,
            "questions_extracted": len(result.questions),
            "answers_extracted": sum(1 for q in result.questions if q.answer),
            "explanations_extracted": sum(1 for q in result.questions
                                          if q.explanation.text or q.explanation.regions),
            "questions_with_images": stats.get("detected_question", 0),
            "option_images_detected": sum(stats.get(f"detected_option_{c}", 0)
                                          for c in "abcd"),
            "option_images_embedded": sum(stats.get(f"embedded_option_{c}", 0)
                                          for c in "abcd"),
            "ocr_used": "yes" if result.ocr_used else "no",
            "questions_needing_review": len(review),
            "extract_seconds": round(extract_seconds, 2),
            "write_seconds": round(write_seconds, 2),
            "validate_seconds": round(validate_seconds, 2),
            "warnings": "; ".join(result.warnings + vr.warnings)[:1500],
            "validation_status": ("PASS" if vr.ok and not vr.warnings else
                                  "PASS_WITH_WARNINGS" if vr.ok else "FAIL_VALIDATION"),
            "failure_reason": "; ".join(vr.errors)[:800],
        })
        for c in IMAGE_COLUMNS:
            row[f"images_detected_{c}"] = stats.get(f"detected_{c}", 0)
            row[f"images_embedded_{c}"] = stats.get(f"embedded_{c}", 0)
        row["_result"] = result
        row["_validation"] = vr
    except Exception as exc:  # noqa: BLE001
        log.error("failed %s: %s", meta.rel_path, exc)
        row["validation_status"] = "FAIL"
        row["failure_reason"] = f"{type(exc).__name__}: {exc}"
        row["_traceback"] = traceback.format_exc()
        row["warnings"] = "; ".join(result.warnings)[:1500]
    row["_seconds"] = round(time.time() - started, 1)
    row["total_seconds"] = row["_seconds"]
    try:
        from .ocr import ocr_stats
        os = ocr_stats()
        row.update({f"ocr_{k}": v for k, v in os.items()})
    except Exception:  # noqa: BLE001
        pass
    return row


def review_rows(row: dict[str, Any]) -> list[dict[str, Any]]:
    result: PaperResult | None = row.get("_result")
    if result is None:
        return [{"source_pdf": row["source_pdf"], "question_id": "*",
                 "pdf_pages": row.get("pdf_pages", ""),
                 "reason": row.get("failure_reason", "processing failed")}]
    out = []
    for q in result.questions:
        reasons = list(q.flags)
        if not q.answer:
            reasons.append("no_authoritative_answer")
        if q.qtype == "MCQ" and len(q.options) < 4:
            reasons.append(f"only_{len(q.options)}_options")
        for name, f in [("question", q.question), ("explanation", q.explanation),
                        *[(f"option_{k.lower()}", v) for k, v in q.options.items()]]:
            reasons.extend(f"{name}:{fl}" for fl in f.flags)
        if reasons:
            out.append({"source_pdf": row["source_pdf"], "question_id": q.question_id,
                        "pdf_pages": ",".join(str(p + 1) for p in q.pages),
                        "reason": "; ".join(sorted(set(reasons)))})
    return out


# --------------------------------------------------------------------------
def load_or_build_inventory(rebuild: bool = False) -> list[PaperMeta]:
    from .inventory import INVENTORY_FIELDS  # noqa: F401
    inv_path = CONFIG.state_dir / "inventory.csv"
    metas = build_inventory(rebuild=rebuild)
    write_inventory(metas, inv_path)
    pairs = pair_solutions(metas)
    if pairs:
        import json
        (CONFIG.state_dir / "paper_solution_pairs.json").write_text(
            json.dumps(pairs, indent=2), encoding="utf-8")
    return metas


def in_scope(meta: PaperMeta) -> tuple[bool, str]:
    if meta.family == "unreadable":
        return False, "PDF could not be opened"
    if meta.role in {"answer_key"}:
        return False, f"file role = {meta.role} (used as a source of answers, not a paper)"
    if not CONFIG.include_barch_bplan and is_barch_bplan(meta):
        return False, "B.Arch/B.Plan paper excluded by configuration"
    return True, ""
