"""The orientation survey a new learner answers right after registering.

Seven questions in two stages: how the person thinks (1–4) and what they want
(5–7). The bank lives here, not in the client, for the same reason the intake
interview's does: the server is what validates an answer, so the server has to
know which answers exist. The client only knows how to *say* them — every
question and option is an i18n key, `orientation.q.<id>.title` and
`orientation.q.<id>.opt.<code>`, in Uzbek, Russian and English.

What the analysis is, and what it is not
----------------------------------------
It is a reading of seven self-reported answers, kept so the platform can pick
courses, vacancies and plans that fit. It is not psychological testing and it
does not pretend to be:

* no percentages — seven multiple-choice answers cannot support "73% creative",
  and a number like that reads as a measurement it is not;
* no profession — a direction is only suggested when at least two *different*
  questions point at it, so one answer can never decide anything on its own;
* every conclusion carries the question ids it came from, so whatever shows it
  to the person later can say *why*, and a recommender can weigh it.

Scores below are small integers used only to rank. They are tallies of how many
answers point somewhere, not measurements, and nothing user-facing should print
them as one.
"""

from __future__ import annotations

from dataclasses import dataclass

ANALYSIS_VERSION = 1

SINGLE = "SINGLE"
MULTI = "MULTI"

# --------------------------------------------------------------------------
# The bank
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Question:
    id: str
    stage: int
    kind: str
    options: tuple[str, ...]
    #: An option that means "none of these" and cannot be combined with others.
    exclusive: str = ""


QUESTIONS: tuple[Question, ...] = (
    Question(
        "free_day", 1, SINGLE,
        ("CREATE", "LEARN", "SOLVE", "SOCIALIZE", "ORGANIZE", "HANDS_ON"),
    ),
    Question(
        "idea_money", 1, SINGLE,
        ("BUSINESS", "TECH_PRODUCT", "CREATIVE_BRAND", "SOCIAL_IMPACT", "RESEARCH", "UNSURE"),
    ),
    Question(
        "hard_task", 1, SINGLE,
        ("ANALYZE", "EXPERIMENT", "DISCUSS", "PLAN", "RESEARCH"),
    ),
    Question(
        "satisfaction", 1, SINGLE,
        ("ANSWER", "CREATE", "HELP", "UNITE", "ACHIEVE", "DISCOVER"),
    ),
    Question(
        "interests", 2, MULTI,
        (
            "IT", "BUSINESS", "DESIGN", "MARKETING", "SCIENCE", "FINANCE",
            "EDUCATION", "ENGINEERING", "MEDICINE", "SOCIAL", "MANAGEMENT",
            "UNDECIDED",
        ),
        exclusive="UNDECIDED",
    ),
    Question(
        "year_goal", 2, SINGLE,
        ("NEW_SKILL", "JOB", "OWN_PROJECT", "STUDY", "FIND_DIRECTION", "EARN"),
    ),
    Question(
        "learning_style", 2, SINGLE,
        ("PRACTICE", "VIDEO", "READING", "MENTOR", "GROUP", "MIXED"),
    ),
)

BY_ID = {question.id: question for question in QUESTIONS}
ORDER = [question.id for question in QUESTIONS]
TOTAL = len(QUESTIONS)


def bank_payload() -> list[dict]:
    """The bank as the client renders it."""
    return [
        {
            "id": question.id,
            "stage": question.stage,
            "kind": question.kind,
            "options": list(question.options),
            "exclusive": question.exclusive,
        }
        for question in QUESTIONS
    ]


def validate_answer(question_id: str, value):
    """Return the cleaned answer, or raise ValueError with a stable code."""
    question = BY_ID.get(question_id)
    if question is None:
        raise ValueError("unknown_question")

    if question.kind == SINGLE:
        if not isinstance(value, str) or value not in question.options:
            raise ValueError("invalid_choice")
        return value

    if not isinstance(value, list):
        raise ValueError("expected_list")
    cleaned: list[str] = []
    for item in value:
        if not isinstance(item, str) or item not in question.options:
            raise ValueError("invalid_choice")
        if item not in cleaned:
            cleaned.append(item)
    if not cleaned:
        raise ValueError("answer_required")
    # "Not decided yet" next to three decided topics is a contradiction; the
    # topics are the more specific statement, so they win.
    if question.exclusive and question.exclusive in cleaned and len(cleaned) > 1:
        cleaned.remove(question.exclusive)
    return cleaned


def first_unanswered(answers: dict) -> int:
    """Index of the first question without an answer; TOTAL when all are."""
    for index, question_id in enumerate(ORDER):
        if question_id not in answers:
            return index
    return TOTAL


def is_complete(answers: dict) -> bool:
    return first_unanswered(answers) == TOTAL


# --------------------------------------------------------------------------
# Analysis tables
#
# Each answer contributes small weights. Reading the tables is the whole
# method — there is nothing hidden elsewhere.
# --------------------------------------------------------------------------
ANALYTICAL, CREATIVE, PRACTICAL, SOCIAL = "ANALYTICAL", "CREATIVE", "PRACTICAL", "SOCIAL"
STYLES = (ANALYTICAL, CREATIVE, PRACTICAL, SOCIAL)

STYLE_WEIGHTS: dict[str, dict[str, dict[str, int]]] = {
    "free_day": {
        "CREATE": {CREATIVE: 2},
        "LEARN": {ANALYTICAL: 1},
        "SOLVE": {ANALYTICAL: 2},
        "SOCIALIZE": {SOCIAL: 2},
        "ORGANIZE": {SOCIAL: 1, PRACTICAL: 1},
        "HANDS_ON": {PRACTICAL: 2},
    },
    "idea_money": {
        "BUSINESS": {PRACTICAL: 1, SOCIAL: 1},
        "TECH_PRODUCT": {ANALYTICAL: 1, CREATIVE: 1},
        "CREATIVE_BRAND": {CREATIVE: 2},
        "SOCIAL_IMPACT": {SOCIAL: 2},
        "RESEARCH": {ANALYTICAL: 2},
        "UNSURE": {},
    },
    "hard_task": {
        "ANALYZE": {ANALYTICAL: 2},
        "EXPERIMENT": {PRACTICAL: 2},
        "DISCUSS": {SOCIAL: 2},
        "PLAN": {PRACTICAL: 1, ANALYTICAL: 1},
        "RESEARCH": {ANALYTICAL: 1},
    },
    "satisfaction": {
        "ANSWER": {ANALYTICAL: 2},
        "CREATE": {CREATIVE: 2},
        "HELP": {SOCIAL: 2},
        "UNITE": {SOCIAL: 2},
        "ACHIEVE": {PRACTICAL: 2},
        "DISCOVER": {ANALYTICAL: 1, CREATIVE: 1},
    },
}

#: Q3 answered directly: how the person approaches a hard problem.
PROBLEM_SOLVING = {
    "ANALYZE": "ANALYSIS",
    "EXPERIMENT": "EXPERIMENTATION",
    "DISCUSS": "COLLABORATION",
    "PLAN": "PLANNING",
    "RESEARCH": "RESEARCH",
}

UNDERSTANDING, CREATION, HELPING, TEAMWORK, ACHIEVEMENT, DISCOVERY = (
    "UNDERSTANDING", "CREATION", "HELPING", "TEAMWORK", "ACHIEVEMENT", "DISCOVERY",
)

#: Q4 is the direct question about motivation and counts double; Q1 and Q2
#: corroborate or not.
MOTIVATION_WEIGHTS: dict[str, dict[str, tuple[str, int]]] = {
    "satisfaction": {
        "ANSWER": (UNDERSTANDING, 2),
        "CREATE": (CREATION, 2),
        "HELP": (HELPING, 2),
        "UNITE": (TEAMWORK, 2),
        "ACHIEVE": (ACHIEVEMENT, 2),
        "DISCOVER": (DISCOVERY, 2),
    },
    "free_day": {
        "CREATE": (CREATION, 1),
        "LEARN": (DISCOVERY, 1),
        "SOLVE": (UNDERSTANDING, 1),
        "SOCIALIZE": (TEAMWORK, 1),
        "ORGANIZE": (TEAMWORK, 1),
        "HANDS_ON": (ACHIEVEMENT, 1),
    },
    "idea_money": {
        "BUSINESS": (ACHIEVEMENT, 1),
        "TECH_PRODUCT": (CREATION, 1),
        "CREATIVE_BRAND": (CREATION, 1),
        "SOCIAL_IMPACT": (HELPING, 1),
        "RESEARCH": (DISCOVERY, 1),
    },
}

#: Development directions — the topics of Q5.
AREAS = (
    "IT", "BUSINESS", "DESIGN", "MARKETING", "SCIENCE", "FINANCE",
    "EDUCATION", "ENGINEERING", "MEDICINE", "SOCIAL", "MANAGEMENT",
)

#: Choosing a topic outright is the strongest single signal there is — but it
#: is still one signal, so on its own it does not make a direction.
INTEREST_WEIGHT = 3

AREA_WEIGHTS: dict[str, dict[str, dict[str, int]]] = {
    "idea_money": {
        "BUSINESS": {"BUSINESS": 2, "FINANCE": 1, "MANAGEMENT": 1},
        "TECH_PRODUCT": {"IT": 2, "ENGINEERING": 1},
        "CREATIVE_BRAND": {"DESIGN": 2, "MARKETING": 1},
        "SOCIAL_IMPACT": {"SOCIAL": 2, "EDUCATION": 1, "MEDICINE": 1},
        "RESEARCH": {"SCIENCE": 2, "MEDICINE": 1},
        "UNSURE": {},
    },
    "free_day": {
        "CREATE": {"DESIGN": 1, "IT": 1},
        "LEARN": {"SCIENCE": 1, "EDUCATION": 1},
        "SOLVE": {"IT": 1, "ENGINEERING": 1, "SCIENCE": 1},
        "SOCIALIZE": {"MARKETING": 1, "SOCIAL": 1},
        "ORGANIZE": {"MANAGEMENT": 1, "BUSINESS": 1},
        "HANDS_ON": {"ENGINEERING": 1, "DESIGN": 1},
    },
    "satisfaction": {
        "ANSWER": {"SCIENCE": 1, "IT": 1},
        "CREATE": {"DESIGN": 1, "ENGINEERING": 1},
        "HELP": {"MEDICINE": 1, "EDUCATION": 1, "SOCIAL": 1},
        "UNITE": {"MANAGEMENT": 1, "SOCIAL": 1},
        "ACHIEVE": {"BUSINESS": 1, "FINANCE": 1},
        "DISCOVER": {"SCIENCE": 1},
    },
}

#: Which thinking styles each direction tends to reward. A match with the
#: person's leading style is one more, independent, piece of support.
AREA_STYLES: dict[str, tuple[str, ...]] = {
    "IT": (ANALYTICAL, PRACTICAL),
    "BUSINESS": (PRACTICAL, SOCIAL),
    "DESIGN": (CREATIVE,),
    "MARKETING": (CREATIVE, SOCIAL),
    "SCIENCE": (ANALYTICAL,),
    "FINANCE": (ANALYTICAL, PRACTICAL),
    "EDUCATION": (SOCIAL,),
    "ENGINEERING": (PRACTICAL, ANALYTICAL),
    "MEDICINE": (ANALYTICAL, SOCIAL),
    "SOCIAL": (SOCIAL,),
    "MANAGEMENT": (SOCIAL, PRACTICAL),
}

#: Q5 topic → SkillCategory slug, for topics the taxonomy already has. Lets
#: the survey fill the profile's existing `interests` rather than keep a
#: second, parallel list of them.
INTEREST_CATEGORY_SLUGS = {
    "IT": ("technology", "programming"),
    "BUSINESS": ("business",),
    "DESIGN": ("design",),
    "MARKETING": ("marketing",),
    "FINANCE": ("finance",),
    "EDUCATION": ("languages",),
    "SOCIAL": ("civic",),
}

#: A direction needs this many *different* questions behind it.
MIN_DIRECTION_SUPPORT = 2
MAX_DIRECTIONS = 3


# --------------------------------------------------------------------------
# Analysis
# --------------------------------------------------------------------------
def _ranked(tally: dict[str, int], evidence: dict[str, list[str]], order) -> list[dict]:
    rows = [
        {"code": code, "score": tally[code], "evidence": evidence[code]}
        for code in order
        if tally.get(code)
    ]
    # Stable sort keeps `order` as the tie-break, so the result is deterministic.
    rows.sort(key=lambda row: row["score"], reverse=True)
    return rows


def _thinking(answers: dict) -> dict:
    tally = {style: 0 for style in STYLES}
    evidence: dict[str, list[str]] = {style: [] for style in STYLES}
    for question_id, table in STYLE_WEIGHTS.items():
        for style, weight in table.get(answers.get(question_id), {}).items():
            tally[style] += weight
            if question_id not in evidence[style]:
                evidence[style].append(question_id)

    ranked = _ranked(tally, evidence, STYLES)
    if not ranked:
        return {"leading": [], "ranked": [], "balanced": True}
    top = ranked[0]["score"]
    # Everything within one point of the top counts as leading: the gap
    # between 4 and 3 here is one answer, which is not a difference worth
    # telling somebody they are one kind of thinker rather than another.
    leading = [row["code"] for row in ranked if row["score"] >= top - 1]
    return {
        "leading": leading,
        "ranked": ranked,
        "balanced": len(leading) >= 3,
    }


def _motivation(answers: dict) -> dict:
    tally: dict[str, int] = {}
    evidence: dict[str, list[str]] = {}
    for question_id, table in MOTIVATION_WEIGHTS.items():
        hit = table.get(answers.get(question_id))
        if hit is None:
            continue
        code, weight = hit
        tally[code] = tally.get(code, 0) + weight
        evidence.setdefault(code, []).append(question_id)

    order = (UNDERSTANDING, CREATION, HELPING, TEAMWORK, ACHIEVEMENT, DISCOVERY)
    # Q4's own answer goes first in the tie-break: it is the direct question.
    direct = MOTIVATION_WEIGHTS["satisfaction"].get(answers.get("satisfaction"))
    if direct:
        order = (direct[0],) + tuple(code for code in order if code != direct[0])
    ranked = _ranked(tally, {code: evidence.get(code, []) for code in order}, order)

    primary = ranked[0] if ranked else None
    # A second motivation only when two separate answers back it.
    secondary = next((row for row in ranked[1:] if len(row["evidence"]) >= 2), None)
    return {
        "primary": primary["code"] if primary else None,
        "secondary": secondary["code"] if secondary else None,
        "evidence": {row["code"]: row["evidence"] for row in ranked},
    }


def _directions(answers: dict, leading_styles: list[str]) -> list[dict]:
    tally = {area: 0 for area in AREAS}
    evidence: dict[str, list[str]] = {area: [] for area in AREAS}

    chosen = [code for code in answers.get("interests") or [] if code in AREAS]
    for area in chosen:
        tally[area] += INTEREST_WEIGHT
        evidence[area].append("interests")

    for question_id, table in AREA_WEIGHTS.items():
        for area, weight in table.get(answers.get(question_id), {}).items():
            tally[area] += weight
            if question_id not in evidence[area]:
                evidence[area].append(question_id)

    for area in AREAS:
        if any(style in leading_styles for style in AREA_STYLES[area]) and tally[area]:
            # Only reinforces a direction something else already pointed at:
            # a thinking style alone says nothing about a subject.
            tally[area] += 1
            evidence[area].append("thinking_style")

    rows = []
    for area in AREAS:
        support = [item for item in evidence[area] if item != "thinking_style"]
        if len(support) < MIN_DIRECTION_SUPPORT:
            continue
        rows.append(
            {
                "area": area,
                "score": tally[area],
                "evidence": evidence[area],
                # "clear" means the person named the topic *and* two other
                # answers agree; otherwise it is a lead worth trying.
                "strength": "CLEAR"
                if area in chosen and len(support) >= 3
                else "WORTH_EXPLORING",
                "chosen": area in chosen,
            }
        )
    rows.sort(key=lambda row: (row["score"], len(row["evidence"])), reverse=True)
    return rows[:MAX_DIRECTIONS]


def analyse(answers: dict) -> dict:
    """Read a complete set of answers. Pure: same answers, same result."""
    interests = [code for code in answers.get("interests") or [] if code in AREAS]
    thinking = _thinking(answers)
    directions = _directions(answers, thinking["leading"])

    return {
        "version": ANALYSIS_VERSION,
        "basis": "SELF_REPORTED",
        "interests": interests,
        "interests_undecided": not interests,
        "thinking": thinking,
        "problem_solving": PROBLEM_SOLVING.get(answers.get("hard_task")),
        "motivation": _motivation(answers),
        "learning_format": answers.get("learning_style"),
        "near_term_goal": answers.get("year_goal"),
        "directions": directions,
        # Said out loud so a consumer does not have to infer it from an empty
        # list: the answers did not converge on anything yet.
        "needs_exploration": not directions
        or answers.get("year_goal") == "FIND_DIRECTION"
        or not interests,
    }


def interest_category_slugs(answers: dict) -> list[str]:
    slugs: list[str] = []
    for code in answers.get("interests") or []:
        for slug in INTEREST_CATEGORY_SLUGS.get(code, ()):
            if slug not in slugs:
                slugs.append(slug)
    return slugs
