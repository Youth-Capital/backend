"""The languages a person can say they speak, and what each is worth.

Not `enums.Language`, which is the three languages the *interface* comes in.
Somebody who speaks Korean speaks Korean whether or not the site does.
"""

from __future__ import annotations

#: Stored code → slug of the skill a vacancy asks for it by. A vacancy has no
#: language column of its own for this: an employer who needs English adds
#: English to the required skills, so that is what an answer is matched on.
LANGUAGE_SKILL_SLUGS: dict[str, str] = {
    "uz": "uzbek",
    "ru": "russian",
    "en": "english",
    "kaa": "karakalpak",
    "tg": "tajik",
    "kk": "kazakh",
    "tr": "turkish",
    "de": "german",
    "fr": "french",
    "ko": "korean",
    "zh": "chinese",
    "ar": "arabic",
}

#: Level → the 0–100 scale every other skill uses.
LANGUAGE_LEVEL_SCORES: dict[str, int] = {
    "A1": 15,
    "A2": 30,
    "B1": 50,
    "B2": 70,
    "C1": 85,
    "C2": 95,
    "native": 100,
    # The three levels the intake offers, for people who do not know the
    # letters. "Can talk" is the start of holding a conversation, so it does
    # not pass for a B2 a posting asks for.
    "basic": 30,
    "conversational": 50,
    "fluent": 95,
}


def meets_languages(required, spoken) -> bool | None:
    """Whether `spoken` covers `required`. None when there is nothing to compare.

    Nothing to compare is either a posting that names no language or a person
    who was never asked — neither is a reason to say they do not qualify.
    """
    if not required or not declared_codes(spoken):
        return None
    levels = {
        entry["code"].lower(): LANGUAGE_LEVEL_SCORES.get(entry.get("level"), 0)
        for entry in spoken
        if isinstance(entry, dict) and isinstance(entry.get("code"), str)
    }
    return all(
        entry["code"] in levels
        and levels[entry["code"]] >= LANGUAGE_LEVEL_SCORES.get(entry.get("level"), 0)
        for entry in required
    )


def declared_codes(languages) -> list[str]:
    """Recognised codes in a profile's `languages`, whatever shape it is in.

    The column is free JSON and has more than one writer, so an entry that is
    not understood is passed over rather than trusted.
    """
    if not isinstance(languages, list):
        return []
    codes = [
        str(entry.get("code") or "").lower()
        for entry in languages
        if isinstance(entry, dict)
    ]
    return [code for code in dict.fromkeys(codes) if code in LANGUAGE_SKILL_SLUGS]
