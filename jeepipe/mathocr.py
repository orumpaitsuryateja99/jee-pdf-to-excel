"""Fully local mathematical text reconstruction.

The built-in path reconstructs simple fractions and scripts from Tesseract word
geometry.  An optional open-source recognizer (for example pix2tex/texify) can be
configured with MATH_OCR_CMD; it receives a PNG path and must print LaTeX/text.
No network service or API key is used.
"""
from __future__ import annotations

import os
import re
import shlex
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path


@dataclass
class MathResult:
    text: str = ""
    confidence: float = -1.0
    source: str = ""


def reconstruct_from_words(words: list[dict]) -> MathResult:
    if not words:
        return MathResult()
    rows: dict[tuple[int, int, int], list[dict]] = {}
    for word in words:
        rows.setdefault((word["block"], word["par"], word["line"]), []).append(word)
    ordered = sorted(rows.values(), key=lambda ws: min(w["y0"] for w in ws))
    lines = [" ".join(w["text"] for w in sorted(ws, key=lambda w: w["x0"])).strip()
             for ws in ordered]
    atom = r"[-+−]?(?:\d+(?:\.\d+)?|[A-Za-z])"
    if len(lines) == 2 and all(re.fullmatch(atom, line) for line in lines):
        conf = sum(w["conf"] for w in words) / len(words)
        return MathResult(f"{lines[0]}/{lines[1]}", conf, "geometry_fraction")
    conf = sum(w["conf"] for w in words) / len(words)
    return MathResult("\n".join(lines), conf, "tesseract_geometry")


def recognize_formula(png: bytes, words: list[dict] | None = None) -> MathResult:
    command = os.environ.get("MATH_OCR_CMD", "").strip()
    if command:
        with tempfile.TemporaryDirectory() as td:
            image = Path(td) / "formula.png"
            image.write_bytes(png)
            try:
                proc = subprocess.run([*shlex.split(command), str(image)],
                                      capture_output=True, timeout=120, check=False)
                text = proc.stdout.decode("utf-8", "replace").strip()
                if proc.returncode == 0 and text:
                    return MathResult(text, 90.0, "local_math_model")
            except (OSError, subprocess.TimeoutExpired):
                pass
    return reconstruct_from_words(words or [])
