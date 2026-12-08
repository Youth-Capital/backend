"""Running an intake interview and turning it into a profile.

The write step is deliberately conservative. Everything a person types about
themselves lands as **self-declared** evidence (0.35 confidence), never as
anything stronger — an interview is a claim, not a demonstration. What it buys
is a starting point: a target profession, a first skill list, and enough
context for the plan and the recommender to say something specific instead of
greeting an empty dashboard.
"""

from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from apps.common.enums import EvidenceSource
from apps.common.spoken_languages import LANGUAGE_LEVEL_SCORES, LANGUAGE_SKILL_SLUGS
from apps.experience.models import ExperienceType
from apps.profiles.models import (
    Education,
    EducationStatus,
    StudentProfile,
    WeeklyHours,
)
from apps.taxonomy.models import Profession, Skill, SkillCategory

from .intake import (
    BY_ID,
    InterviewState,
    question_payload,
    validate_answer,
)
from .models import IntakeSession, IntakeStatus

#: Interview answer → profile column. Only statuses the profile actually has.
EDUCATION_MAP = {
    "SCHOOL": EducationStatus.SCHOOL,
    "COLLEGE": EducationStatus.COLLEGE,
    "UNIVERSITY": EducationStatus.UNIVERSITY,
    "GRADUATE": EducationStatus.GRADUATE,
    "NONE": EducationStatus.NONE,
}

#: Still studying, as opposed to finished or never started. Decides whether the
#: education record the interview writes is marked as current.
STUDYING_NOW = frozenset(
    {EducationStatus.SCHOOL, EducationStatus.COLLEGE, EducationStatus.UNIVERSITY}
)

#: The interview's experience answers, in the words the experience table uses.
#:
#: Translated here rather than by every reader: "a job" and "a certificate" are
#: this question's names for what the rest of the product calls WORK and
#: ACHIEVEMENT. "None" maps to nothing, because it is the absence of all of
#: them rather than a kind of its own.
DECLARED_EXPERIENCE = {
    "JOB": ExperienceType.WORK,
    "INTERNSHIP": ExperienceType.INTERNSHIP,
    "PROJECT": ExperienceType.PROJECT,
    "FREELANCE": ExperienceType.FREELANCE,
    "VOLUNTEER": ExperienceType.VOLUNTEER,
    "HACKATHON": ExperienceType.HACKATHON,
    "COMPETITION": ExperienceType.COMPETITION,
    "CERTIFICATE": ExperienceType.ACHIEVEMENT,
}

#: The orientation survey's areas, as the interest categories this interview
#: would otherwise ask for a second time.
#:
#: Four of the survey's eleven areas — science, engineering, medicine,
#: education — have no category on this side. Somebody who picked only those
#: is asked after all, which is right: nothing this question would learn has
#: been learned yet.
ORIENTATION_INTERESTS = {
    "IT": "technology",
    "BUSINESS": "business",
    "DESIGN": "design",
    "MARKETING": "marketing",
    "FINANCE": "finance",
    "MANAGEMENT": "business",
    "SOCIAL": "civic",
}

#: The survey's goal for the year, as this interview's goal code.
ORIENTATION_GOAL = {
    "NEW_SKILL": "LEARN_NEW",
    "JOB": "FIND_JOB",
    "OWN_PROJECT": "EXPERIENCE",
    "STUDY": "LEARN_NEW",
    "FIND_DIRECTION": "CHOOSE_CAREER",
    "EARN": "FIND_JOB",
}


def answers_from_orientation(profile) -> dict:
    """What the survey has already been told, written as interview answers.

    A new learner answers the orientation survey and then, minutes later, was
    asked by this interview what interests them and what they want from the
    year — both of which they had just said. Seeding the session with those
    answers is the whole of not asking twice: the questions are already
    answered, so the interview walks past them, the progress count stays
    honest, and `complete()` writes them like any other answer.
    """
    reading = getattr(profile, "orientation", None) or {}
    seeded: dict = {}

    interests = [
        ORIENTATION_INTERESTS[code]
        for code in reading.get("interests") or []
        if code in ORIENTATION_INTERESTS
    ]
    if interests:
        # Deduplicated with the order kept: management and business are one
        # category here, and picking both must not store it twice.
        seeded["interests"] = list(dict.fromkeys(interests))

    goal = ORIENTATION_GOAL.get(reading.get("near_term_goal"))
    if goal:
        seeded["goals"] = [goal]

    return seeded


def get_or_start(user) -> IntakeSession:
    """The learner's live interview, created on first ask.

    One active session per user is enforced by a database constraint, so a
    double-click on "start" cannot produce two half-finished interviews.
    """
    session = IntakeSession.objects.filter(
        user=user, status=IntakeStatus.IN_PROGRESS
    ).first()
    if session:
        return session

    from .services import get_ai_service

    profile = StudentProfile.objects.filter(user=user).first()
    return IntakeSession.objects.create(
        user=user,
        provider=get_ai_service().provider,
        answers=answers_from_orientation(profile),
    )


def state_for(session: IntakeSession) -> InterviewState:
    return InterviewState(answers=dict(session.answers or {}))


def describe(session: IntakeSession) -> dict:
    """Everything the client needs to render the current step."""
    state = state_for(session)
    question = state.next_question()
    answered, total = state.progress()

    payload = None
    if question is not None:
        professions = None
        if question.id == "target_profession":
            professions = Profession.objects.filter(is_active=True).order_by("name_uz")
        payload = question_payload(question, profession_choices=professions)

    return {
        "session_id": str(session.id),
        "status": session.status,
        "question": payload,
        "answered": answered,
        "total": total,
        "answers": session.answers,
        "applied": session.applied,
    }


@transaction.atomic
def submit(session: IntakeSession, question_id: str, value) -> IntakeSession:
    """Record one answer, validating it against that question's own rules."""
    question = BY_ID.get(question_id)
    if question is None:
        raise ValueError("unknown_question")

    state = state_for(session)
    if not question.is_applicable(state.answers):
        # Answering a branch that does not apply would poison later branching.
        raise ValueError("question_not_applicable")

    cleaned = validate_answer(question, value)

    answers = dict(session.answers or {})
    answers[question_id] = cleaned
    session.answers = answers
    session.save(update_fields=["answers", "updated_at"])
    return session


def skip(session: IntakeSession, question_id: str) -> IntakeSession:
    """Explicitly pass on an optional question so the interview can move on."""
    question = BY_ID.get(question_id)
    if question is None:
        raise ValueError("unknown_question")
    if question.required:
        raise ValueError("question_required")

    answers = dict(session.answers or {})
    answers[question_id] = [] if question.kind in {"MULTI", "SKILLS"} else ""
    session.answers = answers
    session.save(update_fields=["answers", "updated_at"])
    return session


@transaction.atomic
def complete(session: IntakeSession) -> IntakeSession:
    """Write the interview onto the profile and close it."""
    state = state_for(session)
    if not state.is_complete():
        raise ValueError("interview_incomplete")

    profile = StudentProfile.objects.filter(user=session.user).first()
    if profile is None:
        raise ValueError("no_student_profile")

    answers = state.answers
    applied: dict = {}

    # -- plain profile columns --------------------------------------------
    education = answers.get("education_status")
    if education in EDUCATION_MAP:
        profile.education_status = EDUCATION_MAP[education]
        applied["education_status"] = profile.education_status

    institution = (answers.get("institution") or "").strip()[:200]
    if institution:
        profile.institution = institution
        applied["institution"] = profile.institution

    field_of_study = (answers.get("field_of_study") or "").strip()[:160]

    about = (answers.get("about") or "").strip()
    if about and not profile.bio:
        # Only fills an empty bio — never overwrites something the person
        # already wrote about themselves.
        profile.bio = about[:2000]
        applied["bio"] = True

    # Three answers that were asked of everybody and read by nothing until
    # now. The interview validated them against its own choices when they were
    # given, so what arrives here is already one of the codes; the check is
    # for sessions that predate a change to the list.
    hours = answers.get("hours_per_week")
    if hours in WeeklyHours.values:
        profile.weekly_hours = hours
        applied["weekly_hours"] = hours

    goals = [code for code in answers.get("goals") or [] if isinstance(code, str)]
    if goals:
        profile.goals = goals
        applied["goals"] = goals

    experience = [
        DECLARED_EXPERIENCE[code]
        for code in answers.get("experience_kinds") or []
        if code in DECLARED_EXPERIENCE
    ]
    if experience:
        profile.declared_experience = experience
        applied["declared_experience"] = experience

    languages = answers.get("languages") or []
    if languages:
        profile.languages = languages
        applied["languages"] = languages

    target_id = answers.get("target_profession")
    if target_id:
        profession = Profession.objects.filter(id=target_id).first()
        if profession is not None:
            profile.target_profession = profession
            applied["target_profession"] = profession.name

    # Finishing the interview *is* finishing onboarding: it is the only thing
    # that asks these questions, and the sign-in redirect reads this column to
    # decide where a learner lands. Without it every visit went back to the
    # interview — and since a completed session is no longer "in progress",
    # back to question one of a brand new one.
    profile.onboarding_completed_at = profile.onboarding_completed_at or timezone.now()

    profile.save()

    # -- what and where they study, as a record -----------------------------
    #
    # `profile.institution` is a single column: it is what the completion
    # score counts and all the CV and the profile ever had. The interview also
    # asks what they study, which had nowhere to go at all — so both answers
    # are written as an education row: the shape the CV already builds its
    # education section from, and the one the profile page lists.
    #
    # Blanks are filled, answers are never overwritten: somebody who has
    # already written their degree and dates by hand has said more than this
    # interview asks, and a second run of it must not flatten that.
    if institution:
        record, created = Education.objects.get_or_create(
            user=session.user,
            institution=institution,
            defaults={
                "field_of_study": field_of_study,
                "is_current": profile.education_status in STUDYING_NOW,
            },
        )
        if not created and field_of_study and not record.field_of_study:
            record.field_of_study = field_of_study
            record.save(update_fields=["field_of_study", "updated_at"])
        applied["education_record"] = str(record.id)

    # -- interests ---------------------------------------------------------
    slugs = answers.get("interests") or []
    if slugs:
        categories = list(SkillCategory.objects.filter(slug__in=slugs))
        profile.interests.set(categories)
        applied["interests"] = [category.slug for category in categories]

    # -- skills, as self-declared evidence ---------------------------------
    #
    # Languages go in as skills too, because that is how a vacancy asks for
    # them. Last, so that the level given to the language question wins if the
    # same language was also picked from the skill search.
    applied["skills"] = _record_skills(
        session, (answers.get("skills") or []) + _language_skills(languages)
    )

    # -- suggestion when the person does not know what they want -----------
    if answers.get("knows_profession") == "NO":
        applied["suggested_professions"] = suggest_professions(session.user, slugs)

    session.status = IntakeStatus.COMPLETED
    session.completed_at = timezone.now()
    session.applied = applied
    session.save(update_fields=["status", "completed_at", "applied", "updated_at"])

    # One recompute at the end rather than per skill: the chain is
    # skill → knowledge → capital → matches, and running it seven times for a
    # seven-skill interview would do the same work seven times.
    from apps.common.recompute import schedule_recompute

    schedule_recompute(session.user)

    # The chain above only marks existing matches stale. A vacancy that became
    # reachable through an answer just given has no match to mark, so the pool
    # is scored here and the first visit to the jobs page is already right.
    from apps.matching.services import recompute_matches_for_student

    session.user.student_profile = profile
    recompute_matches_for_student(session.user, limit=50)

    return session


def _language_skills(languages: list[dict]) -> list[dict]:
    """Spoken languages as skill entries, for those the taxonomy knows."""
    scores = {
        LANGUAGE_SKILL_SLUGS[entry["code"]]: LANGUAGE_LEVEL_SCORES[entry["level"]]
        for entry in languages
    }
    return [
        {"skill": skill.id, "level": scores[skill.slug]}
        for skill in Skill.objects.filter(slug__in=scores)
    ]


def _record_skills(session, entries: list[dict]) -> list[str]:
    """Write declared skills as SELF evidence, tagged with this interview.

    The reference matters: without ref_type *and* ref_id the evidence row is
    stored untagged, so re-running an interview could not update its own
    earlier claims and would instead sit next to them.
    """
    from apps.profiles.services import record_skill_evidence

    recorded = []
    for entry in entries:
        skill = Skill.objects.filter(id=entry.get("skill")).first()
        if skill is None:
            continue
        record_skill_evidence(
            user=session.user,
            skill=skill,
            source=EvidenceSource.SELF,
            score=entry.get("level", 40),
            ref_type="IntakeSession",
            ref_id=session.id,
            note="Declared during intake interview",
        )
        if skill.slug not in recorded:
            recorded.append(skill.slug)
    return recorded


def suggest_professions(user, interest_slugs: list[str], limit: int = 3) -> list[dict]:
    """Professions worth looking at when the answer was "I'm not sure".

    Ranked by how much of the profession's required-skill set sits inside the
    categories the person said interested them. Crude on purpose: this is a
    conversation starter shown as suggestions, not the matching engine.
    """
    if not interest_slugs:
        return []

    professions = (
        Profession.objects.filter(is_active=True)
        .prefetch_related("skill_links__skill__category")
        .distinct()
    )

    scored = []
    for profession in professions:
        links = list(profession.skill_links.all())
        if not links:
            continue
        hits = sum(
            1
            for link in links
            if link.skill.category and link.skill.category.slug in interest_slugs
        )
        if hits:
            scored.append(
                {
                    "id": str(profession.id),
                    "name": profession.name,
                    "overlap": round(hits / len(links) * 100),
                }
            )

    scored.sort(key=lambda row: row["overlap"], reverse=True)
    return scored[:limit]
