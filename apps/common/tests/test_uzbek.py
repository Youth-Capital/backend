"""The fold that lets one stored spelling match four typed ones.

The alphabet reform splits every Uzbek word with `o'`, `g'`, `sh` or `ch` in
it into several spellings that will all be in use for years: the new letters,
the typewriter apostrophe, the typographic one, and neither. Everything the
server reads Uzbek *back* with — the assistant's intent keywords, the
injection gate, the safety filter — compares a stored string against a typed
one, so each of them is only as good as this function.

What is being protected is not tidiness. A pattern that fires on `o'z joniga`
and not on `öz joniga` is a safety filter that works for learners with one
keyboard layout and silently fails for learners with another.
"""

import re

import pytest

from apps.common.uzbek import compile_folded, fold

#: The four ways the same word reaches the server.
SPELLINGS = {
    "oz": ["öz", "o'z", "o‘z", "oʻz", "oz"],
    "togri": ["töğri", "to'g'ri", "to‘g‘ri", "togri"],
    "ishlash": ["işlaş", "ishlash"],
    "kichik": ["kiçik", "kichik"],
    "malumot": ["ma'lumot", "ma‘lumot", "malumot"],
}


@pytest.mark.parametrize("folded,variants", SPELLINGS.items())
def test_every_spelling_of_a_word_folds_together(folded, variants):
    assert {fold(v) for v in variants} == {folded}


def test_the_fold_is_for_comparison_only():
    """It loses letters, so nothing folded may be shown or stored.

    Asserted rather than merely documented: if someone ever reaches for this
    to normalise content on the way into the database, this is the line that
    says what that would cost.
    """
    assert fold("Ma'lumotlar tahlilçisi") == "Malumotlar tahlilchisi"
    assert fold("Toşkent") == "Toshkent"


def test_case_survives():
    assert fold("Şart") == "Shart"
    assert fold("ŞART") == "ShART"
    assert fold("Özbekça") == "Ozbekcha"


def test_other_languages_are_left_alone():
    """Folding runs over whole messages, which are rarely only Uzbek."""
    assert fold("у меня депрессия") == "у меня депрессия"
    assert fold("I have suicidal thoughts") == "I have suicidal thoughts"
    # The English `sh` and `ch` that the reform's letters stand for are not
    # themselves touched — only the reformed letters fold towards them.
    assert fold("machine learning dashboard") == "machine learning dashboard"


def test_empty_input():
    assert fold("") == ""


# -- compile_folded ---------------------------------------------------------
def test_a_rule_written_in_the_new_alphabet_catches_the_old_spellings():
    pattern = compile_folded(r"\b(öz joniga|özingni öldir)\b", re.IGNORECASE)

    for text in ["öz joniga qasd", "o'z joniga qasd", "o‘z joniga qasd", "oz joniga qasd"]:
        assert pattern.search(fold(text)), text


def test_word_boundaries_still_work_after_folding():
    """`ö` folds to an ASCII letter, so `\\b` behaves as written."""
    pattern = compile_folded(r"\bözbek\b", re.IGNORECASE)

    assert pattern.search(fold("men özbekman")) is None
    assert pattern.search(fold("men özbek tilida yozaman"))


def test_the_tutuq_belgisi_is_optional_to_a_matcher():
    """A letter everywhere a person reads; a hole in a gate if it is required.

    `e'tiborsiz` is the correct spelling and stays that way in every string
    shown to anyone. But somebody typing a question in a hurry leaves the mark
    out as often as not, and a rule that only fires on the typed-out form is
    not a rule.
    """
    pattern = compile_folded(r"(e'tiborsiz|bekor)", re.IGNORECASE)

    assert pattern.search(fold("e'tiborsiz qoldir"))
    assert pattern.search(fold("etiborsiz qoldir"))
