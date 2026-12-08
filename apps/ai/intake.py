"""The intake: five questions a new learner answers before the dashboard.

Onboarding Intake Spec v2. Two questions are for everybody; the second one —
what brought you here — decides the other three. Whatever the first feed does
not need is asked later, by the feature it belongs to.

The *schema* is fixed here, not by a model or the client: matching, the plan
and the recommender need these fields with these values. A question is a small
group of fields, because several of them are two taps that belong together —
a language and the level in it, a region and whether Tashkent is in reach.

Answers are kept per question as {field: value}. An empty object means the
question was skipped.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from apps.common.spoken_languages import LANGUAGE_SKILL_SLUGS

VERSION = "v2"

# -- field kinds -------------------------------------------------------------
SINGLE = "SINGLE"
MULTI = "MULTI"
TEXT = "TEXT"
PROFESSION = "PROFESSION"
REGION = "REGION"
LANGUAGES = "LANGUAGES"

TEXT_LIMIT = 80

# -- codes other modules read ------------------------------------------------
GOAL_LANGUAGE = "language"
GOAL_SKILL = "skill"
GOAL_JOB = "job"
GOAL_EXPLORE = "explore"

TASKS = (
    "support",
    "sales",
    "smm",
    "numbers",
    "admin",
    "it",
    "design",
    "teaching",
    "translation",
)
WORK_TYPES = ("part_time", "full_time", "remote", "internship")
SPOKEN_LEVELS = ("none", "basic", "conversational", "fluent")
#: Rows everybody is shown; another language can be added to them.
LANGUAGE_ROWS = ("uz", "ru", "en")
TASHKENT = "TAS"


@dataclass(frozen=True)
class Field:
    """One control inside a question. Labels are i18n keys, never sentences."""

    id: str
    kind: str
    choices: tuple[str, ...] = ()
    required: bool = True
    max_choices: int = 0
    #: (other field, values): shown only when that field has one of them.
    shown_if: tuple[str, tuple[str, ...]] | None = None
    #: (other field, values): hidden until that field has some *other* value.
    shown_unless: tuple[str, tuple[str, ...]] | None = None
    #: Goals this field exists for; empty means all of the question's.
    goals: tuple[str, ...] = ()

    def is_shown(self, answer: dict) -> bool:
        if self.shown_if:
            other, values = self.shown_if
            return answer.get(other) in values
        if self.shown_unless:
            other, values = self.shown_unless
            return bool(answer.get(other)) and answer[other] not in values
        return True


@dataclass(frozen=True)
class Question:
    id: str
    fields: tuple[Field, ...]
    required: bool = False
    hint: bool = False
    #: Goals whose path this question is on; empty means everybody.
    goals: tuple[str, ...] = ()
    #: Fields that answer the question instead of each other.
    one_of: tuple[str, ...] = ()

    def fields_for(self, goal: str) -> list[Field]:
        return [f for f in self.fields if not f.goals or goal in f.goals]


HOURS = ("lt3", "3_7", "8_15", "gt15")

#: In the order they are asked. Each goal's path is the two shared questions
#: plus exactly three of the rest.
QUESTIONS: tuple[Question, ...] = (
    Question(
        id="status",
        required=True,
        fields=(
            Field(
                "status",
                SINGLE,
                ("school", "college", "university", "graduate", "working", "not_studying"),
            ),
            Field(
                "study_year",
                SINGLE,
                ("1", "2", "3", "4+"),
                shown_if=("status", ("university",)),
            ),
        ),
    ),
    Question(
        id="primary_goal",
        required=True,
        hint=True,
        fields=(
            Field(
                "primary_goal",
                SINGLE,
                (GOAL_LANGUAGE, GOAL_SKILL, GOAL_JOB, GOAL_EXPLORE),
            ),
        ),
    ),
    Question(
        id="target_language",
        goals=(GOAL_LANGUAGE,),
        fields=(
            Field("target_language", SINGLE, ("en", "ru", "ko", "de", "tr", "other")),
            Field("target_language_other", TEXT, shown_if=("target_language", ("other",))),
            Field(
                "target_language_level",
                SINGLE,
                SPOKEN_LEVELS,
                shown_unless=("target_language", ()),
            ),
        ),
    ),
    Question(
        id="language_purpose",
        goals=(GOAL_LANGUAGE,),
        fields=(
            Field(
                "language_purpose",
                SINGLE,
                ("certificate", "study_abroad", "work", "everyday"),
            ),
        ),
    ),
    Question(
        id="skill_area",
        goals=(GOAL_SKILL,),
        fields=(
            Field(
                "skill_area",
                SINGLE,
                (
                    "office_tools",
                    "programming",
                    "design",
                    "marketing_smm",
                    "finance_accounting",
                    "sales_communication",
                    "other",
                ),
            ),
            Field("skill_area_other", TEXT, shown_if=("skill_area", ("other",))),
        ),
    ),
    Question(
        id="skill_start_level",
        goals=(GOAL_SKILL,),
        fields=(Field("skill_start_level", SINGLE, ("zero", "basics", "deeper")),),
    ),
    Question(
        id="tasks",
        goals=(GOAL_JOB, GOAL_EXPLORE),
        hint=True,
        one_of=("target_role", "task_preferences"),
        fields=(
            Field("task_preferences", MULTI, TASKS, max_choices=3),
            # "I already know what I want" — only for somebody after a job.
            Field("target_role", PROFESSION, goals=(GOAL_JOB,)),
        ),
    ),
    Question(
        id="languages",
        goals=(GOAL_JOB, GOAL_EXPLORE),
        fields=(Field("languages", LANGUAGES, tuple(LANGUAGE_SKILL_SLUGS)),),
    ),
    Question(
        id="workplace",
        goals=(GOAL_JOB,),
        fields=(
            Field("city", REGION),
            Field(
                "can_commute_tashkent",
                SINGLE,
                ("yes", "no"),
                shown_unless=("city", (TASHKENT,)),
            ),
            Field("work_types", MULTI, WORK_TYPES),
        ),
    ),
    Question(
        id="hours_per_week",
        goals=(GOAL_LANGUAGE, GOAL_SKILL, GOAL_EXPLORE),
        hint=True,
        fields=(Field("hours_per_week", SINGLE, HOURS),),
    ),
)

BY_ID = {question.id: question for question in QUESTIONS}

#: Every path is this long, so the count is right before the goal is known.
PATH_LENGTH = 5


@dataclass
class InterviewState:
    answers: dict[str, Any] = field(default_factory=dict)

    @property
    def goal(self) -> str:
        return (self.answers.get("primary_goal") or {}).get("primary_goal", "")

    def path(self) -> list[Question]:
        """The questions this person is asked, as far as that is decided."""
        return [q for q in QUESTIONS if not q.goals or self.goal in q.goals]

    def is_answered(self, question: Question) -> bool:
        """Answered, or skipped, in a way that is still valid.

        Checked again rather than remembered: changing the goal can leave an
        answer that made sense on the old path and not on the new one.
        """
        answer = self.answers.get(question.id)
        if answer is None:
            return False
        if answer == {}:
            return not question.required
        try:
            validate_answer(question, answer, goal=self.goal)
        except ValueError:
            return False
        return True

    def next_question(self) -> Question | None:
        return next((q for q in self.path() if not self.is_answered(q)), None)

    def progress(self) -> tuple[int, int]:
        return sum(1 for q in self.path() if self.is_answered(q)), PATH_LENGTH

    def is_complete(self) -> bool:
        return bool(self.goal) and self.next_question() is None

    def values(self) -> dict[str, Any]:
        """Every field answered on this path, flat. Other branches are left out."""
        out: dict[str, Any] = {}
        for question in self.path():
            if self.is_answered(question) and self.answers[question.id]:
                out |= validate_answer(
                    question, self.answers[question.id], goal=self.goal
                )
        return out


def validate_answer(question: Question, value: Any, *, goal: str = "") -> dict:
    """The answer with only its own valid fields, or ValueError with a code."""
    if not isinstance(value, dict):
        raise ValueError("expected_object")

    fields = question.fields_for(goal)
    if question.one_of:
        chosen = next((name for name in question.one_of if value.get(name)), None)
        fields = [f for f in fields if f.id == chosen]
        if not fields:
            raise ValueError("answer_required")

    cleaned: dict[str, Any] = {}
    for item in fields:
        if not item.is_shown(cleaned):
            continue
        given = _clean(item, value.get(item.id))
        if given in (None, "", [], {}):
            if item.required:
                raise ValueError("answer_required")
            continue
        cleaned[item.id] = given
    return cleaned


def _clean(item: Field, value: Any) -> Any:
    if value in (None, "", [], {}):
        return None

    if item.kind == TEXT:
        return " ".join(str(value).split())[:TEXT_LIMIT]

    if item.kind == SINGLE:
        if value not in item.choices:
            raise ValueError("invalid_choice")
        return value

    if item.kind == MULTI:
        if not isinstance(value, list):
            raise ValueError("expected_list")
        if any(code not in item.choices for code in value):
            raise ValueError("invalid_choice")
        picked = [code for code in item.choices if code in value]
        if item.max_choices and len(picked) > item.max_choices:
            raise ValueError("too_many_choices")
        return picked

    if item.kind == LANGUAGES:
        if not isinstance(value, dict):
            raise ValueError("expected_object")
        if any(
            code not in item.choices or level not in SPOKEN_LEVELS
            for code, level in value.items()
        ):
            raise ValueError("invalid_choice")
        if any(code not in value for code in LANGUAGE_ROWS):
            raise ValueError("answer_required")
        return {code: value[code] for code in item.choices if code in value}

    # PROFESSION and REGION come from the database; the service checks them.
    return str(value)


def question_payload(question: Question, goal: str = "", *, options=None) -> dict:
    """One question for the client. `options` fills the database-backed fields."""
    options = options or {}
    return {
        "id": question.id,
        "required": question.required,
        "hint": question.hint,
        "one_of": list(question.one_of),
        "fields": [
            {
                "id": item.id,
                "kind": item.kind,
                "required": item.required,
                "max_choices": item.max_choices,
                "shown_if": _condition(item.shown_if),
                "shown_unless": _condition(item.shown_unless),
                "choices": options.get(item.kind)
                or [{"value": code} for code in item.choices],
            }
            for item in question.fields_for(goal)
        ],
    }


def _condition(rule) -> dict | None:
    return {"field": rule[0], "values": list(rule[1])} if rule else None
