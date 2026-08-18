"""Question segmentation and option mapping (no PDFs needed: synthetic lines)."""
from __future__ import annotations

import pytest

from jeepipe.families.base import segment_questions
from jeepipe.families.text_families import SPECS, best_spec
from jeepipe.textstream import Line


def mkline(text: str, y: float, page: int = 0, x0: float = 50.0, x1: float = 500.0,
           column: int = 0, spans=None) -> Line:
    if spans is None:
        spans = [{"x0": x0, "y0": y, "x1": x1, "y1": y + 10, "text": text,
                  "size": 10.0, "font": "f"}]
    return Line(page=page, x0=x0, y0=y, x1=x1, y1=y + 10, text=text,
                column=column, spans=spans)


def grid_line(parts: list[tuple[str, float]], y: float) -> Line:
    """A line whose pieces sit at given x positions (e.g. '(1) ... (2) ...')."""
    spans = []
    for text, x in parts:
        spans.append({"x0": x, "y0": y, "x1": x + 8 * len(text), "y1": y + 10,
                      "text": text, "size": 10.0, "font": "f"})
    text = " ".join(p[0] for p in parts)
    return Line(page=0, x0=spans[0]["x0"], y0=y, x1=spans[-1]["x1"], y1=y + 10,
                text=text, column=0, spans=spans)


def test_simple_mcq_segmentation():
    lines = [
        mkline("PHYSICS", 10),
        mkline("1. A body of mass 2 kg moves with velocity 3 m/s. Its momentum is", 30),
        mkline("(1) 6 kg m/s", 45),
        mkline("(2) 5 kg m/s", 60),
        mkline("(3) 1 kg m/s", 75),
        mkline("(4) 9 kg m/s", 90),
        mkline("Ans. (1)", 105),
        mkline("Sol. p = mv = 2 x 3 = 6 kg m/s", 120),
        mkline("2. The SI unit of power is", 140),
        mkline("(1) watt", 155),
        mkline("(2) joule", 170),
        mkline("(3) newton", 185),
        mkline("(4) pascal", 200),
        mkline("Ans. (1)", 215),
    ]
    qs = segment_questions(lines, SPECS["career_point"])
    assert [q.number for q in qs] == ["1", "2"]
    q1 = qs[0]
    assert q1.subject == "Physics"
    assert "momentum" in q1.question.text
    assert set(q1.options) == {"A", "B", "C", "D"}
    assert q1.options["A"].text == "6 kg m/s"
    assert q1.options["D"].text == "9 kg m/s"
    assert q1.answer == "A"
    assert "p = mv" in q1.explanation.text


def test_options_on_one_line_are_split_by_position():
    lines = [
        mkline("1. Which is a vector quantity?", 30),
        grid_line([("(1) speed", 60), ("(2) mass", 250)], 45),
        grid_line([("(3) force", 60), ("(4) energy", 250)], 60),
    ]
    qs = segment_questions(lines, SPECS["generic_text"])
    assert len(qs) == 1
    opts = {k: v.text for k, v in qs[0].options.items()}
    assert opts == {"A": "speed", "B": "mass", "C": "force", "D": "energy"}


def test_stacked_fraction_options_are_reassembled():
    """Numerator above the marker row, denominator below - both must be kept."""
    lines = [
        mkline("5. The value of the expression is", 30),
        grid_line([("25", 88), ("288", 205)], 45),
        grid_line([("(1)", 68), ("(2)", 180)], 58),
        grid_line([("6", 91), ("5", 206)], 70),
        grid_line([("144", 88), ("24", 205)], 84),
        grid_line([("(3)", 68), ("(4)", 180)], 97),
        grid_line([("5", 94), ("5", 204)], 109),
    ]
    qs = segment_questions(lines, SPECS["aakash"])
    assert len(qs) == 1
    opts = {k: v.text.replace("\n", "/") for k, v in qs[0].options.items()}
    assert opts["A"] == "25/6"
    assert opts["B"] == "288/5"
    assert opts["C"] == "144/5"
    assert opts["D"] == "24/5"


def test_numbered_line_inside_solution_is_not_a_new_question():
    lines = [
        mkline("1. Find the current in the circuit.", 30),
        mkline("(1) 1 A", 45), mkline("(2) 2 A", 55),
        mkline("(3) 3 A", 65), mkline("(4) 4 A", 75),
        mkline("Ans. (2)", 85),
        mkline("Sol. Using Ohm's law", 95),
        mkline("8. is the total resistance in ohm", 105),   # looks like a marker
        mkline("2. The unit of charge is", 120),
        mkline("(1) coulomb", 130), mkline("(2) ampere", 140),
        mkline("(3) volt", 150), mkline("(4) ohm", 160),
    ]
    qs = segment_questions(lines, SPECS["career_point"])
    assert [q.number for q in qs] == ["1", "2"]


def test_numbering_restart_allowed_after_subject_banner():
    lines = [
        mkline("PHYSICS", 10),
        mkline("1. Physics question one", 20),
        mkline("(1) a", 30), mkline("(2) b", 40),
        mkline("(3) c", 50), mkline("(4) d", 60),
        mkline("CHEMISTRY", 70),
        mkline("1. Chemistry question one", 80),
        mkline("(1) a", 90), mkline("(2) b", 100),
        mkline("(3) c", 110), mkline("(4) d", 120),
    ]
    qs = segment_questions(lines, SPECS["generic_text"])
    assert [q.number for q in qs] == ["1", "1"]
    assert [q.subject for q in qs] == ["Physics", "Chemistry"]


def test_instruction_blocks_do_not_become_options():
    spec = SPECS["fiitjee"]
    lines = [
        mkline("1. A real question with four choices", 30),
        mkline("(A) alpha", 45), mkline("(B) beta", 55),
        mkline("(C) gamma", 65), mkline("(D) delta", 75),
        mkline("This section contains 20 multiple choice questions. Each question "
               "has four choices (A), (B), (C) and (D), out of which ONLY ONE is correct.", 90),
    ]
    qs = segment_questions(lines, spec)
    assert len(qs) == 1
    assert qs[0].options["D"].text == "delta"


def test_memory_based_paper_without_numbers():
    lines = [
        mkline("Question: A Carnot engine absorbs 5000 kcal at 727 C", 20),
        mkline("Answer: 12.6", 35),
        mkline("Solution: eta = 0.6 so W = 3000 kcal", 50),
        mkline("Question: Two springs with constants 2k and 9k", 70),
        mkline("Answer: 3:1", 85),
        mkline("Solution: A1 w1 = A2 w2", 100),
    ]
    name, qs = best_spec(lines, ["generic_text", "memory_based", "mathongo"])
    assert name == "memory_based"
    assert len(qs) == 2
    assert qs[0].number == "1"                      # assigned by order
    assert "numbering_assigned_by_order_paper_prints_none" in qs[0].flags
    assert qs[0].answer == "12.6"
    assert "eta = 0.6" in qs[0].explanation.text


def test_text_fields_carry_no_image():
    """Text that extracted cleanly must never be duplicated as a picture."""
    lines = [
        mkline("1. A purely textual question", 30),
        mkline("(1) a", 45), mkline("(2) b", 55),
        mkline("(3) c", 65), mkline("(4) d", 75),
    ]
    q = segment_questions(lines, SPECS["generic_text"])[0]
    assert q.question.text
    assert q.question.regions == []
    for label in "ABCD":
        assert q.options[label].regions == []


def test_figure_is_attached_to_the_field_it_follows():
    from jeepipe.assign import assign_figures

    lines = [
        mkline("1. The circuit shown in the figure has", 30),
        mkline("resistance R. Find the current.", 42),
        # a diagram occupies y 60..140 here
        mkline("(1) 1 A", 150), mkline("(2) 2 A", 162),
        mkline("(3) 3 A", 174), mkline("(4) 4 A", 186),
    ]
    qs = segment_questions(lines, SPECS["generic_text"])
    assigned, unassigned = assign_figures(qs, {0: [(60.0, 60.0, 300.0, 140.0)]})
    assert (assigned, unassigned) == (1, 0)
    q = qs[0]
    assert len(q.question.regions) == 1          # figure went to the question
    assert q.question.regions[0].y0 == 60.0
    assert all(not f.regions for f in q.options.values())


def test_figure_belonging_to_an_option_lands_in_that_option():
    from jeepipe.assign import assign_figures

    lines = [
        mkline("1. Which graph is correct?", 30),
        mkline("(1)", 50), mkline("(2)", 130),
        mkline("(3)", 210), mkline("(4)", 290),
    ]
    qs = segment_questions(lines, SPECS["generic_text"])
    figs = {0: [(60.0, 52.0, 200.0, 110.0), (60.0, 132.0, 200.0, 190.0)]}
    assigned, unassigned = assign_figures(qs, figs)
    assert assigned == 2 and unassigned == 0
    assert len(qs[0].options["A"].regions) == 1
    assert len(qs[0].options["B"].regions) == 1
    assert not qs[0].options["C"].regions


def test_option_markers_inside_a_solution_are_ignored():
    lines = [
        mkline("1. Count the arrangements", 30),
        mkline("(1) 4356  (2) 6084", 45),
        mkline("(3) 14950  (4) 5148", 60),
        mkline("Ans. (4)", 75),
        mkline("Sol. 12C2 (1) [1] 13C2 (1) ways before M", 90),
        mkline("= 5148", 105),
    ]
    q = segment_questions(lines, SPECS["career_point"])[0]
    assert q.options["A"].text == "4356"
    assert q.options["D"].text == "5148"
    assert "ways before M" in q.explanation.text


def test_shared_paragraph_is_copied_to_its_questions_not_previous_solution():
    lines = [
        mkline("54. Previous question", 20),
        mkline("(A) x (B) y (C) z (D) w", 32),
        mkline("Sol. Previous working", 44),
        mkline("Publisher header Paragraph for Questions 55 and 56", 60),
        mkline("A box contains red and white balls.", 72),
        mkline("55. Probability of red is", 88),
        mkline("(A) 1/2 (B) 1/3 (C) 1/4 (D) 1/5", 100),
        mkline("Sol. First solution", 112),
        mkline("56. Probability of white is", 128),
        mkline("(A) 1/2 (B) 2/3 (C) 3/4 (D) 4/5", 140),
    ]
    qs = segment_questions(lines, SPECS["generic_text"])
    assert [q.number for q in qs] == ["54", "55", "56"]
    assert "Paragraph for Questions" not in qs[0].explanation.text
    assert "A box contains" in qs[1].question.text
    assert "A box contains" in qs[2].question.text
