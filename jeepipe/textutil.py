"""Text cleaning, glyph repair and garble detection.

Many JEE PDFs embed maths with symbol fonts that carry no usable ToUnicode map,
so PyMuPDF yields U+F0XX private-use characters, bare replacement chars, or
simply drops the glyph.  We repair what is unambiguous, and *flag* the rest so
the caller can fall back to an embedded image crop instead of shipping garbage.
"""
from __future__ import annotations

import re
import unicodedata

from .config import CONFIG

# Symbol-font (Adobe "Symbol"/"Wingdings") private-use code points -> Unicode.
PUA_MAP = {
    0xF061: "α", 0xF062: "β", 0xF063: "χ", 0xF064: "δ", 0xF065: "ε", 0xF066: "φ",
    0xF067: "γ", 0xF068: "η", 0xF069: "ι", 0xF06A: "φ", 0xF06B: "κ", 0xF06C: "λ",
    0xF06D: "μ", 0xF06E: "ν", 0xF06F: "ο", 0xF070: "π", 0xF071: "θ", 0xF072: "ρ",
    0xF073: "σ", 0xF074: "τ", 0xF075: "υ", 0xF076: "ϖ", 0xF077: "ω", 0xF078: "ξ",
    0xF079: "ψ", 0xF07A: "ζ", 0xF041: "Α", 0xF042: "Β", 0xF043: "Χ", 0xF044: "Δ",
    0xF045: "Ε", 0xF046: "Φ", 0xF047: "Γ", 0xF048: "Η", 0xF049: "Ι", 0xF04B: "Κ",
    0xF04C: "Λ", 0xF04D: "Μ", 0xF04E: "Ν", 0xF04F: "Ο", 0xF050: "Π", 0xF051: "Θ",
    0xF052: "Ρ", 0xF053: "Σ", 0xF054: "Τ", 0xF055: "Υ", 0xF057: "Ω", 0xF058: "Ξ",
    0xF059: "Ψ", 0xF05A: "Ζ",
    0xF0A5: "∞", 0xF0B1: "±", 0xF0B4: "×", 0xF0B8: "÷", 0xF0B9: "≠", 0xF0A3: "≤",
    0xF0B3: "≥", 0xF0BB: "↔", 0xF0AE: "→", 0xF0AC: "←", 0xF0AD: "↑", 0xF0AF: "↓",
    0xF0D6: "√", 0xF0F2: "∫", 0xF0E5: "∑", 0xF0D0: "∏", 0xF0B6: "∂", 0xF0CE: "∈",
    0xF0CF: "∉", 0xF0C7: "∩", 0xF0C8: "∪", 0xF0CC: "⊂", 0xF0CD: "⊆", 0xF0C5: "⊕",
    0xF0C4: "⊗", 0xF0D8: "¬", 0xF0D9: "∧", 0xF0DA: "∨", 0xF0BA: "∴", 0xF0B7: "·",
    0xF0BC: "≈", 0xF0BD: "≡", 0xF0B0: "°", 0xF0D1: "∇", 0xF0C6: "∅", 0xF0DE: "⇒",
    0xF0DB: "⇐", 0xF0DC: "⇔", 0xF0E0: "◊", 0xF0AB: "↔", 0xF0A2: "′",
}

# Frequent mojibake produced by cp1252/utf-8 confusion in older generators.
MOJIBAKE = {
    "â€“": "–", "â€”": "—", "â€™": "’", "â€œ": "“", "â€\x9d": "”", "â€˜": "‘",
    "Â°": "°", "Âµ": "µ", "Ã—": "×", "Ã·": "÷", "â‰¤": "≤", "â‰¥": "≥",
    "â†’": "→", "âˆš": "√", "âˆ«": "∫", "âˆ‘": "∑",
}

SUP_DIGITS = str.maketrans("0123456789+-()ni", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁽⁾ⁿⁱ")
SUB_DIGITS = str.maketrans("0123456789+-()aeioxnpst", "₀₁₂₃₄₅₆₇₈₉₊₋₍₎ₐₑᵢₒₓₙₚₛₜ")
SUP_OK = set("0123456789+-()ni")
SUB_OK = set("0123456789+-()aeioxnpst")

# MathType / Word build big brackets out of private-use pieces; keep the piece
# that carries meaning and drop the extenders instead of emitting U+FFFD.
BRACKET_PIECES = {
    0xF8EB: "(", 0xF8EC: "", 0xF8ED: "", 0xF8EE: "[", 0xF8EF: "", 0xF8F0: "",
    0xF8F1: "{", 0xF8F2: "", 0xF8F3: "", 0xF8F4: "", 0xF8F5: "",
    0xF8F6: ")", 0xF8F7: "", 0xF8F8: "", 0xF8F9: "]", 0xF8FA: "", 0xF8FB: "",
    0xF8FC: "", 0xF8FD: "", 0xF8FE: "", 0xF8E5: "", 0xF8E6: "", 0xF8E7: "",
    0xF8E8: "", 0xF8E9: "", 0xF8EA: "",
}


def superscript(text: str) -> str | None:
    return text.translate(SUP_DIGITS) if text and set(text) <= SUP_OK else None


def subscript(text: str) -> str | None:
    return text.translate(SUB_DIGITS) if text and set(text) <= SUB_OK else None

_WS = re.compile(r"[ \t ]+")
_NL = re.compile(r"\n{3,}")
_HYPHEN_BREAK = re.compile(r"(\w)-\n(\w)")


def map_pua(text: str) -> str:
    out = []
    for ch in text:
        cp = ord(ch)
        if cp in BRACKET_PIECES:
            out.append(BRACKET_PIECES[cp])
        elif 0xF000 <= cp <= 0xF0FF:
            out.append(PUA_MAP.get(cp, "�"))
        elif 0xF800 <= cp <= 0xF8FF:
            out.append("")
        else:
            out.append(ch)
    return "".join(out)


def fix_mojibake(text: str) -> str:
    for bad, good in MOJIBAKE.items():
        if bad in text:
            text = text.replace(bad, good)
    return text


def to_superscript(s: str) -> str:
    return s.translate(SUP_DIGITS)


def to_subscript(s: str) -> str:
    return s.translate(SUB_DIGITS)


CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def strip_controls(text: str) -> str:
    """Remove control characters (Excel rejects them outright)."""
    return CONTROL_RE.sub(" ", text)


def clean_text(text: str) -> str:
    """Normalise whitespace / unicode without destroying scientific notation."""
    if not text:
        return ""
    text = strip_controls(text)
    text = fix_mojibake(map_pua(text))
    # NFC, never NFKC: compatibility folding would turn the reconstructed
    # 10⁻¹ back into 10-1 and R₅ back into R5
    text = unicodedata.normalize("NFC", text)
    text = text.replace(" ", "\n").replace("\r", "\n")
    text = _HYPHEN_BREAK.sub(r"\1\2", text)
    text = _WS.sub(" ", text)
    text = "\n".join(line.strip() for line in text.split("\n"))
    text = _NL.sub("\n\n", text)
    return text.strip()


_SENTENCE_END = re.compile(r"[.!?;:]\s*$")
_LIST_OR_EQUATION = re.compile(
    r"^\s*(?:[(\[]?[A-Da-d1-9][).\]]|Ans(?:wer)?|Sol(?:ution)?|[=+−–×÷∫∑√])\s*"
)


def reflow_prose(text: str) -> str:
    """Join visual PDF wraps in prose without flattening equations or lists."""
    text = clean_text(text)
    if not text or "\n" not in text:
        return text
    out: list[str] = []
    for raw in text.split("\n"):
        line = raw.strip()
        if not line:
            if out and out[-1] != "":
                out.append("")
            continue
        if not out or out[-1] == "":
            out.append(line)
            continue
        prev = out[-1]
        prose_pair = (len(re.findall(r"[A-Za-z]{2,}", prev)) >= 3 and
                      len(re.findall(r"[A-Za-z]{2,}", line)) >= 2 and
                      not _LIST_OR_EQUATION.match(line))
        if prose_pair and not _SENTENCE_END.search(prev):
            if re.search(r"[A-Za-z]-$", prev) and re.match(r"^[a-z]", line):
                out[-1] = prev[:-1] + line
            else:
                out[-1] = prev + " " + line
        else:
            out.append(line)
    return "\n".join(out).strip()


def garble_ratio(text: str) -> float:
    """Fraction of characters that are undecodable / replacement glyphs."""
    if not text:
        return 0.0
    bad = sum(1 for ch in text
              if ch == "\ufffd" or 0xE000 <= ord(ch) <= 0xF8FF
              or (ord(ch) < 32 and ch not in "\n\r\t"))
    return bad / len(text)


def is_garbled(text: str, threshold: float | None = None) -> bool:
    th = CONFIG.garble_ratio_threshold if threshold is None else threshold
    return garble_ratio(text) > th


def looks_like_formula(text: str) -> bool:
    """Heuristic: does this fragment contain maths that plain text may mangle?"""
    if not text:
        return False
    hits = sum(text.count(c) for c in "∫∑√∂∇⇒≤≥≠±×÷→αβγδθλμπσωΩΔ^_")
    return hits >= 2 or bool(re.search(r"\b\d+\s*/\s*\d+\b", text))


HEADER_PATTERNS = [
    re.compile(p, re.I) for p in (
        r"^\s*career\s*point", r"cp tower", r"careerpoint\.ac\.in",
        r"^\s*fiitjee\b", r"fiitjee house", r"www\.fiitjee\.com",
        r"^\s*mathongo\s*$", r"join the most relevant test series",
        r"aakash\s+educational", r"^\s*aakash\b.*(ltd|institute)",
        r"^\s*national testing agency\s*$",
        r"^\s*page\s*\d+\s*(of\s*\d+)?\s*$", r"^\s*-\s*\d+\s*-\s*$",
        r"resonance\s+eduventures", r"^\s*space for rough work\s*$",
        r"^\s*jee\s*\(?main\)?\s*-?\s*20\d\d.*(phase|shift|morning|evening)",
        r"^\s*jee-main-20\d\d\b", r"^\s*jee main online paper\s*$",
        r"^\s*jee\s*[({]?\s*advanced\s*[)}]?\s*20\d\d.*(?:paper|pcm)",
        r"^\s*jee\s*main\s+20\d\d.*previous\s+year\s+paper\s*$",
        r"corporate office", r"toll free", r"^\s*website\s*:", r"^\s*ph[:\s]",
    )
]


def is_header_footer(line: str) -> bool:
    s = line.strip()
    if not s:
        return False
    return any(p.search(s) for p in HEADER_PATTERNS)


def strip_headers(lines: list[str]) -> list[str]:
    return [ln for ln in lines if not is_header_footer(ln)]
