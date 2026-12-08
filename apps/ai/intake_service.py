"""Running the intake and turning its answers into a profile.

Two steps on purpose. The last answer *applies* the intake: the profile is
written, because the three options on the result screen are worked out from
it. Picking one of them *completes* it, and only then is onboarding over —
somebody who closes the tab on the result screen comes back to it, not to a
dashboard with nothing chosen.

What a person says about themselves is self-declared evidence and never
anything stronger: an answer is a claim, not a demonstration.
"""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.common.enums import EvidenceSource
from apps.common.spoken_languages import LANGUAGE_LEVEL_SCORES, LANGUAGE_SKILL_SLUGS
from apps.profiles.models import (
    EducationStatus,
    EmploymentStatus,
    StudentProfile,
    WeeklyHours,
)
from apps.taxonomy.models import Profession, Region, Skill, SkillCategory

from .intake import (
    BY_ID,
    GOAL_EXPLORE,
    GOAL_JOB,
    GOAL_LANGUAGE,
    GOAL_SKILL,
    LANGUAGE_ROWS,
    PROFESSION,
    REGION,
    TASHKENT,
    VERSION,
    InterviewState,
    question_payload,
    validate_answer,
)
from .intake_result import build_options, interest_slugs
from .models import AIRecommendation, IntakeSession, IntakeStatus

#: "working" is not here: it says nothing about education.
EDUCATION = {
    "school": EducationStatus.SCHOOL,
    "college": EducationStatus.COLLEGE,
    "university": EducationStatus.UNIVERSITY,
    "graduate": EducationStatus.GRADUATE,
    "not_studying": EducationStatus.NONE,
}

HOURS = {
    "lt3": WeeklyHours.UNDER_3,
    "3_7": WeeklyHours.THREE_TO_7,
    "8_15": WeeklyHours.EIGHT_TO_15,
    "gt15": WeeklyHours.OVER_15,
}

#: The goal in the codes `profile.goals` has held since before this version.
PROFILE_GOAL = {
    GOAL_LANGUAGE: "LEARN_NEW",
    GOAL_SKILL: "LEARN_NEW",
    GOAL_JOB: "FIND_JOB",
    GOAL_EXPLORE: "CHOOSE_CAREER",
}

#: Answers with no profile column of their own, kept in `profile.intake`.
#: `target_role` is what they named; `target_profession` is what they picked.
KEPT = (
    "primary_goal",
    "target_language",
    "target_language_other",
    "target_language_level",
    "language_purpose",
    "skill_area",
    "skill_area_other",
    "skill_start_level",
    "task_preferences",
    "target_role",
    "can_commute_tashkent",
    "work_types",
)

#: Asked when the jobs page is first opened, unless sign-up already did.
ASKED_WITH_JOBS = ("languages", "workplace")

#: Survey and first-version goals that mean one of the four goals here. The
#: ones that could mean several are left out, and the question is asked.
KNOWN_GOAL = {
    "JOB": GOAL_JOB,
    "EARN": GOAL_JOB,
    "FIND_JOB": GOAL_JOB,
    "INTERNSHIP": GOAL_JOB,
    "FIND_DIRECTION": GOAL_EXPLORE,
    "CHOOSE_CAREER": GOAL_EXPLORE,
}


# ---------------------------------------------------------------------------
# Never re-ask
# ---------------------------------------------------------------------------
def coarse_level(level: str) -> str:
    """A stored language level as one of the four the intake offers."""
    score = LANGUAGE_LEVEL_SCORES.get(level, 0)
    if score >= LANGUAGE_LEVEL_SCORES["C1"]:
        return "fluent"
    if score >= LANGUAGE_LEVEL_SCORES["B1"]:
        return "conversational"
    return "basic" if score else "none"


def known_answers(profile, earlier: dict | None = None) -> dict:
    """What the learner has already told the platform, as answers here.

    `earlier` holds the answers of an unfinished interview from before this
    version. Somebody half-way through the old one is not started over.
    """
    earlier = earlier or {}
    known: dict = {}
    if profile is None:
        return known

    status = earlier.get("education_status")
    if not status and profile.education_status != EducationStatus.NONE:
        status = profile.education_status
    for code, value in EDUCATION.items():
        if value == status:
            known["status"] = {"status": code}
            if code == "university" and profile.study_year:
                known["status"]["study_year"] = _year_code(profile.study_year)

    said = earlier.get("goals") or [
        (profile.orientation or {}).get("near_term_goal") or ""
    ]
    goals = {KNOWN_GOAL.get(code) for code in said}
    if len(goals) == 1 and None not in goals:
        known["primary_goal"] = {"primary_goal": goals.pop()}

    if earlier.get("target_profession"):
        known["tasks"] = {"target_role": earlier["target_profession"]}

    rows = {
        entry["code"]: coarse_level(entry.get("level", ""))
        for entry in earlier.get("languages") or profile.languages or []
        if isinstance(entry, dict) and entry.get("code") in LANGUAGE_SKILL_SLUGS
    }
    if rows:
        known["languages"] = {
            "languages": {code: "none" for code in LANGUAGE_ROWS} | rows
        }

    hours = earlier.get("hours_per_week") or profile.weekly_hours
    for code, value in HOURS.items():
        if value == hours:
            known["hours_per_week"] = {"hours_per_week": code}
    return known


def _year_code(year: int) -> str:
    return str(year) if year < 4 else "4+"


def get_or_start(user) -> IntakeSession:
    """The learner's live intake, created on first ask.

    One active session per user is enforced by a database constraint, so a
    double-click on "start" cannot produce two half-finished ones.
    """
    sessions = IntakeSession.objects.filter(user=user)
    session = sessions.filter(status=IntakeStatus.IN_PROGRESS).first()
    profile = StudentProfile.objects.filter(user=user).first()

    if session is not None:
        if session.version != VERSION:
            session.answers = known_answers(profile, session.answers)
            session.version = VERSION
            session.save(update_fields=["answers", "version", "updated_at"])
        return session

    # Coming back to change the goal opens on the answers given last time.
    last = sessions.filter(status=IntakeStatus.COMPLETED, version=VERSION).first()
    return IntakeSession.objects.create(
        user=user,
        version=VERSION,
        answers=dict(last.answers) if last else known_answers(profile),
    )


# ---------------------------------------------------------------------------
# Walking the questions
# ---------------------------------------------------------------------------
def state_for(session: IntakeSession) -> InterviewState:
    return InterviewState(answers=dict(session.answers or {}))


def _options() -> dict:
    """Choices that come from the database, by field kind."""
    regions = Region.objects.filter(is_active=True, parent__isnull=True)
    professions = Profession.objects.filter(is_active=True)
    return {
        PROFESSION: [
            {"value": str(row.id), "label": row.name}
            for row in sorted(professions, key=lambda row: row.name)
        ],
        # Tashkent first: it is the answer most people give.
        REGION: [
            {"value": row.code, "label": row.name}
            for row in sorted(regions, key=lambda row: (row.code != TASHKENT, row.name))
        ],
    }


def describe(session: IntakeSession) -> dict:
    """Everything the client needs to draw the current step and go back."""
    state = state_for(session)
    question = state.next_question()
    answered, total = state.progress()
    options = _options()

    if session.status == IntakeStatus.IN_PROGRESS and question is not None:
        _stamp(session, question.id, "shown")

    return {
        "session_id": str(session.id),
        "status": session.status,
        "question": question.id if question else None,
        "path": [
            question_payload(item, state.goal, options=options) for item in state.path()
        ],
        "answered": answered,
        "total": total,
        "answers": session.answers,
        "goal": state.goal,
        "result": build_options(session.user) if state.is_complete() else None,
    }


def _stamp(session, question_id: str, event: str, **extra) -> None:
    """Log when a question was shown or answered. The first showing is kept."""
    entry = dict(session.timings.get(question_id) or {})
    if event == "shown" and "shown" in entry:
        return
    entry |= {event: timezone.now().isoformat(), **extra}
    session.timings = {**session.timings, question_id: entry}
    session.save(update_fields=["timings", "updated_at"])


def _question_on_path(session, question_id):
    question = BY_ID.get(question_id)
    if question is None:
        raise ValueError("unknown_question")
    if question not in state_for(session).path():
        raise ValueError("question_not_applicable")
    return question


def _check_references(answer: dict) -> None:
    """Professions and regions exist in the database, not in the bank."""
    role, city = answer.get("target_role"), answer.get("city")
    try:
        known = not role or Profession.objects.filter(id=role, is_active=True).exists()
    except ValidationError:
        # Not a UUID at all.
        known = False
    if not known or (
        city and not Region.objects.filter(code=city, is_active=True).exists()
    ):
        raise ValueError("invalid_choice")


@transaction.atomic
def submit(session: IntakeSession, question_id: str, value) -> IntakeSession:
    question = _question_on_path(session, question_id)
    cleaned = validate_answer(question, value, goal=state_for(session).goal)
    _check_references(cleaned)
    return _record(session, question_id, cleaned)


@transaction.atomic
def skip(session: IntakeSession, question_id: str) -> IntakeSession:
    question = _question_on_path(session, question_id)
    if question.required:
        raise ValueError("question_required")
    return _record(session, question_id, {})


def _record(session, question_id: str, answer: dict) -> IntakeSession:
    session.answers = {**(session.answers or {}), question_id: answer}
    session.save(update_fields=["answers", "updated_at"])
    _stamp(session, question_id, "answered", skipped=not answer)

    state = state_for(session)
    if state.is_complete():
        if session.seconds is None:
            session.seconds = _elapsed(session)
            session.save(update_fields=["seconds", "updated_at"])
        _apply(session, state)
    return session


def _elapsed(session) -> int:
    shown = [
        parse_datetime(entry["shown"])
        for entry in session.timings.values()
        if entry.get("shown")
    ]
    return round((timezone.now() - min(shown)).total_seconds()) if shown else 0


# ---------------------------------------------------------------------------
# Onto the profile
# ---------------------------------------------------------------------------
def _apply(session, state: InterviewState) -> StudentProfile:
    profile = StudentProfile.objects.filter(user=session.user).first()
    if profile is None:
        raise ValueError("no_student_profile")

    before = profile.intake or {}
    values = state.values()
    profile.intake = {key: values[key] for key in KEPT if key in values}
    # The pick belongs to its goal. A new goal needs a new one, and the old
    # must not stand in for it meanwhile.
    if before.get("primary_goal") == state.goal and "pick" in before:
        profile.intake["pick"] = before["pick"]
    # Learned on the jobs page, and not asked on this path.
    for key in ("can_commute_tashkent", "work_types"):
        if state.goal != GOAL_JOB and key in before:
            profile.intake[key] = before[key]
    profile.intake |= {"version": VERSION, "seconds": session.seconds}

    _write_columns(profile, values)
    profile.save()

    slugs = interest_slugs(profile.intake)
    if slugs:
        profile.interests.set(SkillCategory.objects.filter(slug__in=slugs))

    # `session.user` may hold a copy of the profile read before this was
    # written, and the result screen is worked out from it.
    session.user.student_profile = profile
    return profile


def _write_columns(profile, values: dict) -> None:
    """The answers the profile has had columns for all along.

    Only what was answered: a skipped question is not an instruction to forget
    what the profile already says.
    """
    status = values.get("status")
    if status in EDUCATION:
        profile.education_status = EDUCATION[status]
    if status:
        year = values.get("study_year")
        profile.study_year = int(year.rstrip("+")) if year else None
        if status == "working":
            profile.employment_status = EmploymentStatus.EMPLOYED
        elif values.get("primary_goal") == GOAL_JOB:
            profile.employment_status = EmploymentStatus.LOOKING

    if values.get("primary_goal"):
        profile.goals = [PROFILE_GOAL[values["primary_goal"]]]
    if values.get("hours_per_week"):
        profile.weekly_hours = HOURS[values["hours_per_week"]]
    if values.get("languages"):
        profile.languages = _merge_languages(profile.languages, values["languages"])

    if values.get("city"):
        region = Region.objects.get(code=values["city"])
        if profile.region_id != region.id:
            profile.region = region
            # Free text about the place they are no longer in.
            profile.city = ""


def _merge_languages(stored, answered: dict[str, str]) -> list[dict]:
    """The answer, without losing what the profile says more precisely.

    A language not among the rows stays, and "B2" stays "B2" for somebody who
    has just said they can hold a conversation in it.
    """
    before = {
        entry["code"]: entry
        for entry in stored or []
        if isinstance(entry, dict) and entry.get("code")
    }
    merged = [
        before[code]
        if code in before and coarse_level(before[code].get("level", "")) == level
        else {"code": code, "level": level}
        for code, level in answered.items()
        if level != "none"
    ]
    return merged + [entry for code, entry in before.items() if code not in answered]


@transaction.atomic
def complete(session: IntakeSession, pick: str | None = None) -> IntakeSession:
    """Take one of the three options and finish onboarding with it.

    `pick` is the id of an option. It may be missing only when there was
    nothing to offer, which is an empty catalogue rather than an answer.
    """
    state = state_for(session)
    if not state.is_complete():
        raise ValueError("interview_incomplete")
    profile = _apply(session, state)

    options = build_options(session.user)
    chosen = next((item for item in options if item["id"] == str(pick or "")), None)
    if options and chosen is None:
        raise ValueError("invalid_choice" if pick else "pick_required")

    now = timezone.now()
    if chosen:
        profile.intake["pick"] = {key: chosen[key] for key in ("kind", "id", "title")}
        if chosen["kind"] == "profession":
            profile.target_profession = Profession.objects.get(id=chosen["id"])
            profile.custom_profession = ""
    profile.intake["completed_at"] = now.isoformat()
    # The sign-in redirect reads this to decide where a learner lands.
    profile.onboarding_completed_at = profile.onboarding_completed_at or now
    profile.save()

    declared = dict(state.values().get("languages") or {})
    if profile.intake.get("target_language") in LANGUAGE_SKILL_SLUGS:
        declared[profile.intake["target_language"]] = profile.intake[
            "target_language_level"
        ]
    recorded = _record_languages(session.user, declared, session.id)

    session.status = IntakeStatus.COMPLETED
    session.completed_at = now
    session.applied = {"pick": profile.intake.get("pick"), "skills": recorded}
    session.save(update_fields=["status", "completed_at", "applied", "updated_at"])

    _refresh_feeds(session.user)

    from apps.analytics.services import track

    track(
        session.user,
        "onboarding_completed",
        {"goal": state.goal, "intake_seconds": session.seconds, "version": VERSION},
    )
    return session


def _refresh_feeds(user) -> None:
    """Make the first dashboard reflect the answers rather than precede them."""
    from apps.common.recompute import schedule_recompute
    from apps.matching.services import recompute_matches_for_student

    # Stored suggestions are reused until there are none, so those from before
    # the goal was known would outlive it. A dismissal is an answer and stays.
    AIRecommendation.objects.filter(user=user, status__in=["NEW", "SEEN"]).delete()
    schedule_recompute(user)
    # The chain above only marks existing matches stale. A vacancy that became
    # reachable through an answer just given has no match to mark.
    recompute_matches_for_student(user, limit=50)


def _record_languages(user, declared: dict[str, str], ref_id) -> list[str]:
    """Languages as SELF evidence, because a vacancy asks for them as skills.

    Tagged with where the claim was made, so that making it again updates it
    instead of leaving a second one beside it.
    """
    from apps.profiles.services import record_skill_evidence

    scores = {
        LANGUAGE_SKILL_SLUGS[code]: LANGUAGE_LEVEL_SCORES[level]
        for code, level in declared.items()
        if level != "none"
    }
    skills = list(Skill.objects.filter(slug__in=scores))
    for skill in skills:
        record_skill_evidence(
            user=user,
            skill=skill,
            source=EvidenceSource.SELF,
            score=scores[skill.slug],
            ref_type="IntakeSession",
            ref_id=ref_id,
            note="Declared during intake",
        )
    return sorted(skill.slug for skill in skills)


# ---------------------------------------------------------------------------
# Asked later, when the jobs page needs them
# ---------------------------------------------------------------------------
def describe_for_jobs(profile) -> dict:
    """The job questions this learner was never asked, if any."""
    intake = profile.intake or {}
    asked = {
        "languages": bool(profile.languages),
        "workplace": bool(intake.get("work_types")),
    }
    pending = [BY_ID[item] for item in ASKED_WITH_JOBS if not asked[item]]

    answers: dict = {}
    if profile.region_id:
        answers["workplace"] = {"city": profile.region.code}
    if intake.get("target_language") in LANGUAGE_ROWS:
        answers["languages"] = {
            "languages": {intake["target_language"]: intake["target_language_level"]}
        }
    options = _options() if pending else {}
    return {
        "questions": [
            question_payload(item, GOAL_JOB, options=options) for item in pending
        ],
        "answers": answers,
    }


@transaction.atomic
def answer_for_jobs(user, question_id: str, value) -> StudentProfile:
    if question_id not in ASKED_WITH_JOBS:
        raise ValueError("unknown_question")
    profile = StudentProfile.objects.filter(user=user).first()
    if profile is None:
        raise ValueError("no_student_profile")

    cleaned = validate_answer(BY_ID[question_id], value, goal=GOAL_JOB)
    _check_references(cleaned)
    _write_columns(profile, cleaned)
    profile.intake = {
        **(profile.intake or {}),
        **{key: cleaned[key] for key in KEPT if key in cleaned},
    }
    profile.save()
    user.student_profile = profile

    if "languages" in cleaned:
        _record_languages(user, cleaned["languages"], profile.id)
    _refresh_feeds(user)
    return profile


# ---------------------------------------------------------------------------
# The profile object the spec gives the AI agent
# ---------------------------------------------------------------------------
def intake_object(profile) -> dict:
    """One learner, in the spec's field names. Not asked means null.

    Put together on reading, because region, hours and languages can be edited
    elsewhere and a stored copy would go on saying what they used to be.
    """
    kept = profile.intake or {}
    status = next(
        (code for code, v in EDUCATION.items() if v == profile.education_status), None
    )
    if (
        status == "not_studying"
        and profile.employment_status == EmploymentStatus.EMPLOYED
    ):
        status = "working"
    commute = kept.get("can_commute_tashkent")
    return {
        "status": status,
        "study_year": _year_code(profile.study_year) if profile.study_year else None,
        **{key: kept.get(key) for key in KEPT},
        "task_preferences": kept.get("task_preferences") or [],
        "target_role": str(profile.target_profession_id)
        if profile.target_profession_id
        else None,
        "languages": {
            entry["code"]: coarse_level(entry.get("level", ""))
            for entry in profile.languages or []
            if isinstance(entry, dict) and entry.get("code")
        },
        "city": profile.region.code if profile.region_id else None,
        "can_commute_tashkent": None if commute is None else commute == "yes",
        "work_types": kept.get("work_types") or [],
        "hours_per_week": next(
            (code for code, value in HOURS.items() if value == profile.weekly_hours),
            None,
        ),
        "intake_version": kept.get("version"),
        "intake_completed_at": kept.get("completed_at"),
        "intake_seconds": kept.get("seconds"),
    }
