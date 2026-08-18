"""Family dispatcher: pick the segmentation strategy for a paper."""
from __future__ import annotations

from ..model import PaperMeta, Question
from . import nta_cbt, scanned, text_families

TEXT_FAMILIES = {"mathongo", "career_point", "fiitjee", "aakash", "generic_text"}


def _substantial(questions) -> int:
    """Questions that actually carry content (not answer-key rows or stubs)."""
    return sum(1 for q in questions
               if len(q.options) >= 2 or len(q.question.text or "") > 40)


def extract(doc, meta: PaperMeta) -> tuple[list[Question], list[str], bool]:
    """Return (questions, warnings, ocr_used)."""
    if meta.family == "nta_cbt":
        qs, warns = nta_cbt.extract(doc, meta)
        return qs, warns, True
    if meta.family == "scanned" or meta.needs_ocr:
        qs, warns = scanned.extract(doc, meta)
        return qs, warns, True
    qs, warns = text_families.extract(doc, meta)
    if _substantial(qs) < 5:
        # Some "digital" papers only carry a thin text overlay (IIT-JEE 2010 has
        # nothing but "ANSWER: A" lines) - fall back to OCR before giving up.
        from ..ocr import tesseract_available
        if tesseract_available():
            ocr_qs, ocr_warns = scanned.extract(doc, meta)
            if _substantial(ocr_qs) > _substantial(qs):
                warns.append(f"text layer yielded only {_substantial(qs)} usable questions; "
                             f"used OCR instead ({_substantial(ocr_qs)})")
                return ocr_qs, warns + ocr_warns, True
    return qs, warns, False
