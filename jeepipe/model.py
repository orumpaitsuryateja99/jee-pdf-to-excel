"""Data model shared by every stage of the pipeline."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Optional


@dataclass(frozen=True)
class Region:
    """A rectangular area of a PDF page (PDF points, origin top-left)."""
    page: int
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def width(self) -> float:
        return self.x1 - self.x0

    @property
    def height(self) -> float:
        return self.y1 - self.y0

    def valid(self) -> bool:
        return self.width > 1 and self.height > 1

    def key(self) -> str:
        return f"p{self.page}_{self.x0:.0f}_{self.y0:.0f}_{self.x1:.0f}_{self.y1:.0f}"


@dataclass
class Field:
    """One cell's worth of content: text plus the PDF regions it came from."""
    text: str = ""
    regions: list[Region] = field(default_factory=list)
    from_ocr: bool = False
    garbled: bool = False
    ocr_conf: Optional[float] = None
    flags: list[str] = field(default_factory=list)

    def has_content(self) -> bool:
        return bool(self.text.strip()) or bool(self.regions)


@dataclass
class Question:
    number: str                     # printed number, e.g. "1", "21", "Q1"
    question_id: str                # display id, e.g. "Q1"
    uid: str = ""                   # globally unique: <paper_key>::<number>
    subject: str = ""
    section: str = ""               # e.g. "Section A", "Section B"
    qtype: str = "MCQ"              # MCQ | SA (numeric) | MULTI | MATCH | OTHER
    question: Field = field(default_factory=Field)
    options: dict[str, Field] = field(default_factory=dict)   # keys: A,B,C,D (or more)
    answer: str = ""
    answer_source: str = ""
    explanation: Field = field(default_factory=Field)
    topic: str = ""
    topic_confidence: float = 0.0
    pages: list[int] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    # field name -> [(page, column, y0, y1)] of the text that formed it; used to
    # decide which figure on the page belongs to which cell
    geometry: dict[str, list[tuple[int, int, float, float]]] = field(default_factory=dict)

    def flag(self, name: str) -> None:
        if name not in self.flags:
            self.flags.append(name)


@dataclass
class PaperMeta:
    """Everything we know about one source PDF."""
    path: str
    rel_path: str
    folder_year: Optional[int] = None
    year: Optional[int] = None
    exam: str = ""                  # JEE Main | JEE Advanced | IIT-JEE
    paper: str = ""                 # Paper 1 / Paper 2 / B.Arch ...
    subject_scope: str = ""         # single-subject papers (Physics/Chemistry/Maths)
    session: str = ""               # Jan / April / June ...
    date: str = ""
    shift: str = ""
    paper_code: str = ""
    language: str = "English"
    family: str = ""                # layout family id
    role: str = "question_paper"    # question_paper | answer_key | solution | unknown
    pages: int = 0
    needs_ocr: bool = False
    repaired: bool = False
    sha1: str = ""
    file_size: int = 0
    mtime_ns: int = 0
    notes: list[str] = field(default_factory=list)

    def paper_key(self) -> str:
        base = f"{self.rel_path}|{self.sha1[:10]}"
        return hashlib.sha1(base.encode()).hexdigest()[:10]

    def title(self) -> str:
        bits = [self.exam or "JEE", str(self.year or "")]
        for v in (self.paper, self.date, self.shift, self.subject_scope, self.paper_code):
            if v:
                bits.append(v)
        return " ".join(b for b in bits if b)


@dataclass
class PaperResult:
    meta: PaperMeta
    questions: list[Question] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    error: str = ""
    output_path: str = ""
    ocr_used: bool = False

    def warn(self, msg: str) -> None:
        if msg not in self.warnings:
            self.warnings.append(msg)
