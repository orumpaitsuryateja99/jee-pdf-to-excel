"""Formula text: superscripts, subscripts and symbol-font repair."""
from __future__ import annotations

from jeepipe.textstream import compose_line_text
from jeepipe.textutil import clean_text, map_pua, reflow_prose
from jeepipe.families.nta_cbt import _clean_ocr_text
from jeepipe.mathocr import reconstruct_from_words


def span(text, x0, size=10.0, y0=100.0, y1=110.0):
    return {"x0": x0, "x1": x0 + 6 * len(text), "y0": y0, "y1": y1,
            "text": text, "size": size, "font": "f"}


def test_exponent_is_restored():
    spans = [span("10", 50), span("-3", 62, size=6.5, y0=96.0, y1=103.0),
             span(" kg", 74)]
    assert compose_line_text(spans) == "10⁻³ kg"


def test_index_is_restored():
    spans = [span("R", 50), span("s", 56, size=6.5, y0=104.0, y1=112.0)]
    assert compose_line_text(spans) == "Rₛ"


def test_same_size_text_is_left_alone():
    spans = [span("x", 50), span("-1", 56), span(" = 2", 68)]
    assert compose_line_text(spans) == "x-1 = 2"


def test_clean_text_keeps_reconstructed_scripts():
    assert clean_text("10⁻³ kg m⁻¹") == "10⁻³ kg m⁻¹"
    assert clean_text("R₅ = 5 Ω") == "R₅ = 5 Ω"


def test_symbol_font_private_use_is_mapped():
    raw = "".join(chr(c) for c in (0xF071, 0xF0B3, 0xF070))     # theta, >=, pi
    assert map_pua(raw) == "θ≥π"


def test_mathtype_bracket_pieces_do_not_become_replacement_chars():
    raw = chr(0xF8EB) + "x" + chr(0xF8F6)
    assert map_pua(raw) == "(x)"
    assert "\ufffd" not in clean_text(raw)


def test_explanation_prose_reflows_but_equation_stays_separate():
    raw = "The light is incident normally and produces a\n"
    raw += "diffraction pattern.\n= d sin θ\nTherefore the answer is B."
    assert reflow_prose(raw) == (
        "The light is incident normally and produces a diffraction pattern.\n"
        "= d sin θ\nTherefore the answer is B."
    )


def test_hyphenated_prose_word_is_repaired():
    assert reflow_prose("The diffrac-\ntion pattern is visible") == \
        "The diffraction pattern is visible"


def test_stacked_numeric_option_becomes_editable_fraction():
    assert _clean_ocr_text("29\n5", strip_option_id=True) == "29/5"


def test_math_geometry_reconstructs_fraction_as_text():
    words = [
        {"block": 1, "par": 1, "line": 1, "x0": 10, "y0": 1,
         "x1": 25, "y1": 10, "text": "29", "conf": 88.0},
        {"block": 1, "par": 1, "line": 2, "x0": 14, "y0": 15,
         "x1": 22, "y1": 24, "text": "5", "conf": 90.0},
    ]
    result = reconstruct_from_words(words)
    assert result.text == "29/5"
    assert result.source == "geometry_fraction"
