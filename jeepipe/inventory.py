"""Inventory: walk the source tree, identify what every PDF actually is.

Evidence is taken from BOTH the path/filename and the PDF content; content wins
when the two disagree, and the disagreement is recorded as a note.
"""
from __future__ import annotations

import csv
import logging
import re
from pathlib import Path

from .config import CONFIG
from .model import PaperMeta
from .pdfio import PdfDoc, sha1_of

log = logging.getLogger(__name__)
INVENTORY_VERSION = "3"

MONTHS = {m.lower(): i for i, m in enumerate(
    ["January", "February", "March", "April", "May", "June", "July", "August",
     "September", "October", "November", "December"], start=1)}
MONTH_RE = r"(jan(?:uary)?|feb(?:ruary|uay)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"


# --------------------------------------------------------------------------
# layout families
# --------------------------------------------------------------------------
def corrupt_ratio(text: str) -> float:
    """Fraction of characters that no font mapping could decode.

    Some papers (e.g. IIT-JEE 2014) carry a full text layer built from custom
    encodings with no usable ToUnicode map: extraction yields control characters
    rather than text, so those files must go down the OCR path even though they
    are not scans.
    """
    if not text:
        return 0.0
    bad = sum(1 for ch in text
              if (ord(ch) < 32 and ch not in "\n\r\t") or 0xE000 <= ord(ch) <= 0xF8FF
              or ch == "\ufffd")
    return bad / len(text)


def detect_family(first_page: str, head_text: str, chars_per_page: float) -> str:
    if "National Testing Agency" in first_page and "Question Id" in head_text:
        return "nta_cbt"
    if "MathonGo" in head_text:
        return "mathongo"
    if re.search(r"CAREER\s*POINT", first_page, re.I):
        return "career_point"
    if re.search(r"FIITJEE", first_page, re.I):
        return "fiitjee"
    if re.search(r"JEE\s*\(Main\)-20\d\d\s*:\s*Phase", head_text):
        return "aakash"
    if chars_per_page < 60:
        return "scanned"
    return "generic_text"


ROLE_HINTS = [
    (re.compile(r"answer[\s_-]*key", re.I), "answer_key"),
    (re.compile(r"\bsolution", re.I), "solution"),
]


def detect_role(name: str, head_text: str) -> str:
    for rx, role in ROLE_HINTS:
        if rx.search(name):
            return role
    # A file that carries both questions and worked solutions is still a question
    # paper for our purposes (we harvest the solutions into `explanation`).
    if re.search(r"answer\s*key", head_text, re.I) and not re.search(r"\bQ\.?\s*1\b", head_text):
        return "answer_key"
    return "question_paper"


# --------------------------------------------------------------------------
# metadata parsing
# --------------------------------------------------------------------------
def year_from_path(rel: str) -> int | None:
    m = re.search(r"JEE_(\d{4})", rel)
    if m:
        return int(m.group(1))
    m = re.search(r"(20[0-2]\d)", rel)
    return int(m.group(1)) if m else None


def year_from_content(text: str) -> int | None:
    counts: dict[int, int] = {}
    for m in re.finditer(r"\b(20[0-2]\d)\b", text[:20000]):
        y = int(m.group(1))
        if 2005 <= y <= 2030:
            counts[y] = counts.get(y, 0) + 1
    if not counts:
        return None
    return max(counts.items(), key=lambda kv: kv[1])[0]


def detect_exam(name: str, text: str) -> str:
    hay = f"{name}\n{text[:6000]}"
    if re.search(r"JEE\s*\(?\s*ADVANCED", hay, re.I) or re.search(r"jee-advanced", name, re.I):
        return "JEE Advanced"
    if re.search(r"IIT[\s-]*JEE", hay, re.I):
        return "IIT-JEE"
    if re.search(r"JEE\s*\(?\s*MAIN", hay, re.I) or re.search(r"jee[\s_-]*main", name, re.I):
        return "JEE Main"
    if re.search(r"National Testing Agency", hay):
        return "JEE Main"
    return "JEE Main"


def detect_paper(name: str, text: str) -> str:
    hay = f"{name} {text[:3000]}"
    if re.search(r"B[\s.]*ARCH.*B[\s.]*PLAN", hay, re.I):
        return "B.Arch & B.Plan"
    if re.search(r"B[\s.]*ARCH", hay, re.I):
        return "B.Arch"
    if re.search(r"B[\s.]*PLAN", hay, re.I):
        return "B.Plan"
    m = re.search(r"PAPER\s*[-–_ ]?\s*([12])", hay, re.I)
    if m:
        return f"Paper {m.group(1)}"
    if re.search(r"B[\s.]*TECH", hay, re.I):
        return "B.Tech"
    return ""


def detect_subject_scope(name: str) -> str:
    n = name.lower()
    if "physics" in n:
        return "Physics"
    if "chemistry" in n:
        return "Chemistry"
    if "math" in n:
        return "Mathematics"
    return ""


def detect_date_shift(name: str, text: str) -> tuple[str, str, str]:
    """Return (date, shift, session) using filename first, then content."""
    hay = f"{name} || {text[:4000]}"
    date = ""
    m = re.search(rf"{MONTH_RE}\s*[-\s]?(\d{{1,2}})\b", hay, re.I)
    if m:
        date = f"{m.group(1).title()} {int(m.group(2))}"
    else:
        m = re.search(rf"(\d{{1,2}})\s*(?:st|nd|rd|th)?\s*{MONTH_RE}", hay, re.I)
        if m:
            date = f"{m.group(2).title()} {int(m.group(1))}"
        else:
            m = re.search(r"\((\d{2})-(\d{2})-(20\d{2})\)", hay)
            if m:
                date = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    shift = ""
    if re.search(r"shift\s*-?\s*(1|i\b|one)|morning|first shift|SHIFT-I\b", hay, re.I):
        shift = "Shift 1"
    if re.search(r"shift\s*-?\s*(2|ii\b|two)|evening|second shift|SHIFT-II\b", hay, re.I):
        shift = "Shift 2"
    session = ""
    m = re.search(rf"{MONTH_RE}", hay, re.I)
    if m:
        session = m.group(1).title()[:3]
    return date, shift, session


def detect_paper_code(name: str, text: str) -> str:
    for rx in (r"code\s*[-–:]?\s*(\d+)", r"Question Paper Name\s*:?\s*([^\n]{0,40})",
               r"\bSET[\s-]*(\d+)\b"):
        m = re.search(rx, f"{name}\n{text[:3000]}", re.I)
        if m:
            return m.group(1).strip()[:40]
    return ""


def is_barch_bplan(meta: PaperMeta) -> bool:
    return meta.paper in {"B.Arch", "B.Plan", "B.Arch & B.Plan"}


# --------------------------------------------------------------------------
def inspect_pdf(path: Path, source_root: Path) -> PaperMeta:
    rel = str(path.relative_to(source_root))
    meta = PaperMeta(path=str(path), rel_path=rel, sha1=sha1_of(path))
    stat = path.stat()
    meta.file_size, meta.mtime_ns = stat.st_size, stat.st_mtime_ns
    meta.folder_year = year_from_path(rel)
    try:
        with PdfDoc(path) as doc:
            meta.repaired = doc.repaired
            meta.pages = len(doc)
            first = doc.page_text(0)[:2500]
            head = doc.all_text(max_pages=min(len(doc), 12))
            cpp = doc.text_chars_per_page(sample=min(8, len(doc)))
            corrupt = corrupt_ratio(head[:40000])
            meta.needs_ocr = cpp < 60 or corrupt > 0.25
            if corrupt > 0.25:
                meta.notes.append(f"text layer undecodable ({corrupt:.0%} bad glyphs) -> OCR")
            meta.family = "scanned" if meta.needs_ocr else detect_family(first, head, cpp)
            content_year = year_from_content(head)
            name = path.name
            meta.exam = detect_exam(name, head)
            meta.paper = detect_paper(name, head)
            meta.subject_scope = detect_subject_scope(name)
            meta.date, meta.shift, meta.session = detect_date_shift(name, head)
            meta.paper_code = detect_paper_code(name, head)
            meta.role = detect_role(name, head)
            if meta.needs_ocr:
                meta.notes.append("no text layer -> OCR required")
                content_year = None
                # The 2014 collection contains Paper-II aptitude/drawing papers
                # whose broken font maps make the extracted title unreadable.
                # OCR only the cover for routing; the full document is still
                # processed later by the selected family.
                try:
                    from .ocr import ocr_png
                    cover_png = doc.render_page(0, dpi=170)
                    cover, _confidence = ocr_png(cover_png or b"", psm=6)
                    title = cover[:5000]
                    if re.search(r"National\s+Testing\s+Agency", title, re.I) and \
                            re.search(r"Question\s+Paper\s+Name", title, re.I):
                        meta.family = "nta_cbt"
                        meta.notes.append("cover OCR identified NTA CBT layout")
                    if re.search(r"APTITUDE\s+TEST|DRAWING\s+TEST|B\.?\s*ARCH", title, re.I):
                        meta.paper = "B.Arch"
                        meta.subject_scope = "Aptitude/Mathematics/Drawing"
                        meta.notes.append("cover OCR identified B.Arch/aptitude paper")
                    meta.exam = detect_exam(name, title or head)
                    meta.date, meta.shift, meta.session = detect_date_shift(name, title or head)
                except Exception as exc:  # noqa: BLE001
                    meta.notes.append(f"cover OCR routing failed: {exc}")
            fname_year = None
            m = re.search(r"(20[0-2]\d)", name)
            if m:
                fname_year = int(m.group(1))
            meta.year = content_year or fname_year or meta.folder_year
            if meta.folder_year and meta.year and meta.year != meta.folder_year:
                # trust folder unless content is unambiguous and repeated
                if content_year and abs(content_year - meta.folder_year) <= 1:
                    meta.notes.append(
                        f"year mismatch: folder={meta.folder_year} content={content_year}; using content")
                else:
                    meta.notes.append(
                        f"year mismatch: folder={meta.folder_year} detected={meta.year}; using folder")
                    meta.year = meta.folder_year
            if meta.repaired:
                meta.notes.append("pdf repaired with pikepdf")
    except Exception as exc:  # noqa: BLE001
        meta.notes.append(f"inspect failed: {exc}")
        meta.family = "unreadable"
    return meta


def _cached_inventory(path: Path, root: Path) -> dict[str, PaperMeta]:
    if not path.exists():
        return {}
    out: dict[str, PaperMeta] = {}
    try:
        with path.open(newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                if row.get("inventory_version") != INVENTORY_VERSION:
                    continue
                rel = row.get("rel_path", "")
                src = root / rel
                if not rel or not src.exists():
                    continue
                stat = src.stat()
                if int(row.get("file_size") or -1) != stat.st_size or \
                        int(row.get("mtime_ns") or -1) != stat.st_mtime_ns:
                    continue
                m = PaperMeta(path=str(src), rel_path=rel)
                for name in ("family", "role", "exam", "paper", "subject_scope",
                             "session", "date", "shift", "paper_code", "sha1"):
                    setattr(m, name, row.get(name, ""))
                for name in ("year", "folder_year", "pages", "file_size", "mtime_ns"):
                    value = row.get(name, "")
                    setattr(m, name, int(value) if value not in ("", None) else None)
                m.needs_ocr = row.get("needs_ocr") in {"1", "True", "true"}
                m.repaired = row.get("repaired") in {"1", "True", "true"}
                m.notes = [x.strip() for x in row.get("notes", "").split(";") if x.strip()]
                out[rel] = m
    except (OSError, ValueError):
        return {}
    return out


def build_inventory(source_root: Path | None = None, rebuild: bool = False) -> list[PaperMeta]:
    root = Path(source_root or CONFIG.source_root)
    pdfs = sorted(p for p in root.rglob("*.pdf") if not p.name.startswith("."))
    cached = {} if rebuild else _cached_inventory(CONFIG.state_dir / "inventory.csv", root)
    out = []
    for i, p in enumerate(pdfs, 1):
        rel = str(p.relative_to(root))
        if rel in cached:
            out.append(cached[rel])
            continue
        log.info("[inventory %d/%d] inspect %s", i, len(pdfs), rel)
        out.append(inspect_pdf(p, root))
    return out


INVENTORY_FIELDS = [
    "inventory_version",
    "rel_path", "family", "role", "exam", "year", "folder_year", "paper",
    "subject_scope", "session", "date", "shift", "paper_code", "pages",
    "needs_ocr", "repaired", "sha1", "notes",
    "file_size", "mtime_ns",
]


def write_inventory(metas: list[PaperMeta], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=INVENTORY_FIELDS)
        w.writeheader()
        for m in metas:
            w.writerow({
                "inventory_version": INVENTORY_VERSION,
                "rel_path": m.rel_path, "family": m.family, "role": m.role,
                "exam": m.exam, "year": m.year, "folder_year": m.folder_year,
                "paper": m.paper, "subject_scope": m.subject_scope,
                "session": m.session, "date": m.date, "shift": m.shift,
                "paper_code": m.paper_code, "pages": m.pages,
                "needs_ocr": int(m.needs_ocr), "repaired": int(m.repaired),
                "sha1": m.sha1[:12], "notes": "; ".join(m.notes),
                "file_size": m.file_size, "mtime_ns": m.mtime_ns,
            })


def pair_solutions(metas: list[PaperMeta]) -> dict[str, list[str]]:
    """Propose (question paper -> answer/solution file) pairings.

    A pairing is only proposed when year AND exam AND paper AND (date or shift or
    subject or code) all agree.  Same-folder proximity alone is never enough.
    """
    papers = [m for m in metas if m.role == "question_paper"]
    aux = [m for m in metas if m.role in ("answer_key", "solution")]
    pairs: dict[str, list[str]] = {}
    for p in papers:
        hits = []
        for a in aux:
            if p.year != a.year or p.exam != a.exam:
                continue
            if p.paper and a.paper and p.paper != a.paper:
                continue
            score = 0
            if p.date and a.date and p.date == a.date:
                score += 2
            if p.shift and a.shift and p.shift == a.shift:
                score += 2
            if p.subject_scope and a.subject_scope and p.subject_scope == a.subject_scope:
                score += 2
            if p.paper_code and a.paper_code and p.paper_code == a.paper_code:
                score += 3
            if score >= 2:
                hits.append((score, a.rel_path))
        if hits:
            hits.sort(reverse=True)
            pairs[p.rel_path] = [h[1] for h in hits]
    return pairs
