"""Answer normalisation, answer-key matching and topic classification."""
from __future__ import annotations

import pytest

from jeepipe.families.base import parse_answer
from jeepipe.families.text_families import parse_answer_key_block
from jeepipe import topics


@pytest.mark.parametrize("raw,has_opts,expected", [
    ("[4]", True, "D"),
    ("(3)", True, "C"),
    ("(C)", True, "C"),
    ("Ans. B", True, "B"),
    ("[11]", True, "11"),          # integer-type answer, not an option index
    ("2", False, "2"),             # numeric-answer question
    ("12.6", False, "12.6"),
    ("-4", False, "-4"),
    ("", True, ""),
])
def test_answer_normalisation(raw, has_opts, expected):
    value, _source = parse_answer(raw, has_options=has_opts)
    assert value == expected


def test_multiple_correct_answers_are_preserved():
    value, _ = parse_answer("(A), (C)", has_options=True)
    assert value == "A,C"


def test_answer_key_block_parsing():
    text = ("ANSWER KEYS\n1. (3)\n2. (1)\n3. (2)\n4. (2)\n"
            "88. (2)\n89. (4)\n90. (2)\n")
    key = parse_answer_key_block(text)
    assert key["1"] == "C"
    assert key["2"] == "A"
    assert key["90"] == "B"
    assert len(key) == 7


def test_answer_key_ignores_text_before_the_header():
    text = "Q1. Some question (1) a (2) b\nANSWER KEYS\n1. (4)\n"
    key = parse_answer_key_block(text)
    assert key == {"1": "D"}


def test_topic_classification_uses_concepts_not_single_keywords():
    topic, conf = topics.classify(
        "Physics",
        "In a Young's double slit experiment the fringe width is measured when the "
        "screen is moved; find the new fringe width.")
    assert topic == "Wave Optics"
    assert conf > 0

    topic, conf = topics.classify(
        "Chemistry",
        "The rate constant of a first order reaction doubles when the temperature is "
        "raised; calculate the activation energy using the Arrhenius equation.")
    assert topic == "Chemical Kinetics"


def test_topic_is_flagged_rather_than_guessed():
    topic, conf = topics.classify("Mathematics", "Find the value of the expression.")
    assert topic == topics.UNCLASSIFIED
    assert conf == 0.0


def test_topic_requires_a_margin_over_the_runner_up():
    # a bare mention of "vector" alone must not win a topic outright
    topic, _conf = topics.classify("Mathematics", "vector")
    assert topic == topics.UNCLASSIFIED
