"""Matching Uzbek text while the alphabet is changing under it.

The Latin alphabet was reformed in 2026: ``o'`` became ``ö``, ``g'`` became
``ğ``, ``sh`` became ``ş`` and ``ch`` became ``ç``. The interface is written in
the new letters. What a person *types* is not something the interface decides.

For a label that is a one-off edit. For the places where the platform reads
Uzbek back — the assistant's intent keywords, the prompt-injection gate, the
safety filter — it is not, because all of these compare what the server holds
against what a seventeen-year-old typed, and during a reform those disagree in
four different ways at once:

* the new letters, from someone with the new keyboard layout: ``öz``;
* the typewriter apostrophe, which is most of the existing content: ``o'z``;
* the typographic one, which phones and Word produce on their own: ``o‘z``;
* neither, from someone whose keyboard has no way to make either: ``oz``.

A list of spellings per keyword cannot hold this. Four spellings of a word with
two such letters is sixteen rows, every pattern has to remember all of them,
and the one that gets forgotten fails silently — the filter simply does not
fire. So nothing is listed twice. Both sides, the stored pattern and the typed
text, are folded to one form first, and the comparison happens there.

The fold is deliberately lossy and is only ever used for comparison. It is
never shown to anyone and never stored::

    öz joniga  ->  oz joniga
    o'z joniga ->  oz joniga
    o‘z joniga ->  oz joniga
    oz joniga  ->  oz joniga

The apostrophe disappears entirely, which also folds the tutuq belgisi: the
twenty-ninth letter, as in ``ma'lumot``. That is correct *here* and only here.
It is a letter and it stays in every string a person reads; but someone asking
a question will leave it out as often as not, and a gate that only fires on the
typed-out form is a gate with a hole in it. Folding it means ``e'tiborsiz`` and
``etiborsiz`` are one word to a matcher, and still two different spellings
everywhere a reader is involved.
"""

from __future__ import annotations

import re

#: Every mark seen standing in for ``ʻ``: the official one, its modifier-letter
#: twin, both curly quotes, the ASCII apostrophe and the two keys people reach
#: for when the layout offers nothing closer.
MARKS = "ʻʼ‘’'`´"

#: The reformed letters, each paired with what it replaced. Mapping towards the
#: old digraph rather than away from it keeps the fold inside ASCII, so a folded
#: pattern still works with ``\b`` and with ``re.IGNORECASE``.
REFORMED = {"ö": "o", "ğ": "g", "ş": "sh", "ç": "ch"}

_TABLE: dict[int, str | None] = {}
for _new, _old in REFORMED.items():
    _TABLE[ord(_new)] = _old
    _TABLE[ord(_new.upper())] = _old.capitalize()
for _mark in MARKS:
    _TABLE[ord(_mark)] = None


def fold(text: str) -> str:
    """One comparable form for a word however its writer spelled it.

    For comparison only — it loses letters and must never be stored or shown.
    """
    return text.translate(_TABLE) if text else text


def compile_folded(source: str, flags: int = 0) -> re.Pattern[str]:
    """Compile a pattern that is written in the new alphabet and matches any of them.

    The pattern's own source is folded before compiling, so a rule may be
    written the way it is read — ``öz joniga``, ``körsatma`` — and still fire on
    all four spellings. Only letters and apostrophes are touched, never a
    metacharacter, with one constraint worth knowing: ``ş`` and ``ç`` fold to
    two characters, so a quantifier must not be attached directly to one.
    Write ``ş\\w*``, not ``ş*``.
    """
    return re.compile(fold(source), flags)
