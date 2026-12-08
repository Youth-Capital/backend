"""AI service abstraction (prompt §13).

The platform is never wired to one provider. Everything goes through
``AIService``; the default implementation is deterministic and needs no network
access, no API key and no budget, so the MVP works out of the box and can be
tested. Swapping in an LLM is a configuration change (``AIProviderConfig``),
not a refactor.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from abc import ABC, abstractmethod
from contextlib import contextmanager
from dataclasses import dataclass, field

from django.conf import settings
from django.utils import timezone

from .models import (
    AIProvider,
    AIProviderConfig,
    AIRecommendation,
    AIRequestLog,
    AIRequestStatus,
    AIUseCase,
    RecommendationType,
)

logger = logging.getLogger(__name__)

PROMPT_VERSION = "v1"

#: At this level a course on the skill has nothing left to teach.
KNOWN_SKILL_LEVEL = 80

#: Where courses for the learner's stated goal start, each next one lower.
GOAL_SCORE = 100


# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------
@dataclass
class Recommendation:
    type: str
    ref_id: str | None
    title: str
    score: int
    reason_code: str
    reason_data: dict = field(default_factory=dict)
    ref_type: str = ""


@dataclass
class CapabilityInsight:
    """Hard and soft ability side by side — never averaged together."""

    hard: dict = field(default_factory=dict)
    soft: dict = field(default_factory=dict)
    balance: str = "insufficient_data"
    notes: list[dict] = field(default_factory=list)
    next_actions: list[dict] = field(default_factory=list)


@dataclass
class SkillGapReport:
    profession: str
    readiness: int
    matching: list[dict] = field(default_factory=list)
    partial: list[dict] = field(default_factory=list)
    missing: list[dict] = field(default_factory=list)
    next_actions: list[dict] = field(default_factory=list)


@dataclass
class KnowledgeInsight:
    average_score: int
    strongest: list[dict] = field(default_factory=list)
    weakest: list[dict] = field(default_factory=list)
    notes: list[dict] = field(default_factory=list)


@dataclass
class Explanation:
    summary_code: str
    reasons: list[dict] = field(default_factory=list)
    data: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Interface
# ---------------------------------------------------------------------------
class AIService(ABC):
    """The contract every provider implements.

    Method names follow the prompt's `AIService` sketch so the two stay
    recognisably the same object.
    """

    provider: str = AIProvider.RULE_BASED
    model: str = ""

    @abstractmethod
    def analyze_knowledge(self, user) -> KnowledgeInsight: ...

    @abstractmethod
    def analyze_skills(self, user, target) -> SkillGapReport: ...

    @abstractmethod
    def generate_career_recommendations(self, user, limit: int = 5) -> list[Recommendation]: ...

    @abstractmethod
    def calculate_match(self, student, vacancy): ...

    @abstractmethod
    def recommend_courses(self, user, limit: int = 5) -> list[Recommendation]: ...

    @abstractmethod
    def recommend_vacancies(self, user, limit: int = 5) -> list[Recommendation]: ...

    @abstractmethod

    @abstractmethod
    def explain_candidate(self, student, vacancy) -> Explanation: ...

    @abstractmethod
    def improve_cv(self, cv, vacancy=None) -> list[dict]: ...


# ---------------------------------------------------------------------------
# Logging wrapper
# ---------------------------------------------------------------------------
@contextmanager
def _logged(use_case: str, *, user=None, provider: str, model: str, payload: dict):
    """Record every AI call: provider, model, prompt version, latency (TZ §13).

    The prompt content is hashed rather than stored — these payloads describe a
    young person's profile, and an operations log is the wrong home for that.
    """
    started = time.monotonic()
    serialised = json.dumps(payload, sort_keys=True, default=str)
    entry = AIRequestLog(
        user=user if getattr(user, "pk", None) else None,
        use_case=use_case,
        provider=provider,
        model=model,
        prompt_version=PROMPT_VERSION,
        input_hash=hashlib.sha256(serialised.encode()).hexdigest(),
        input_preview=serialised[:500] if settings.AI_LOG_PROMPT_CONTENT else "",
    )
    try:
        yield entry
        entry.status = AIRequestStatus.SUCCESS
    except Exception as exc:
        entry.status = AIRequestStatus.ERROR
        entry.error_code = type(exc).__name__[:64]
        raise
    finally:
        entry.latency_ms = int((time.monotonic() - started) * 1000)
        try:
            entry.save()
        except Exception:  # pragma: no cover
            logger.exception("Failed to persist AIRequestLog")


# ---------------------------------------------------------------------------
# Default implementation
# ---------------------------------------------------------------------------
class RuleBasedAIService(AIService):
    """Deterministic recommendations built on the platform's own signals.

    Not a placeholder: it reads the same skill, knowledge and matching data an
    LLM would be given, and produces explanations from facts rather than
    prose. It is auditable, free, offline, and its output is reproducible in
    tests — properties a language model cannot offer.
    """

    provider = AIProvider.RULE_BASED

    # -- analysis --------------------------------------------------------
    def analyze_knowledge(self, user) -> KnowledgeInsight:
        from apps.knowledge.services import get_knowledge_overview

        with _logged(
            AIUseCase.LEARNING,
            user=user,
            provider=self.provider,
            model=self.model,
            payload={"user": str(user.id)},
        ):
            overview = get_knowledge_overview(user, limit=50)
            topics = overview["topics"]
            strongest = topics[:3]
            weakest = sorted(topics, key=lambda t: t["score"])[:3]

            notes = []
            for topic in weakest:
                if topic["score"] < 50:
                    notes.append(
                        {
                            "code": "weak_topic",
                            "data": {"skill": topic["skill"], "score": topic["score"]},
                        }
                    )
            low_confidence = [t for t in topics if t["confidence"] < 0.6]
            if low_confidence:
                notes.append(
                    {
                        "code": "needs_verification",
                        "data": {"skills": [t["skill"] for t in low_confidence[:5]]},
                    }
                )

            return KnowledgeInsight(
                average_score=overview["average_score"],
                strongest=strongest,
                weakest=weakest,
                notes=notes,
            )

    def analyze_skills(self, user, target) -> SkillGapReport:
        from apps.profiles.services import get_skill_gap

        with _logged(
            AIUseCase.SKILL_GAP,
            user=user,
            provider=self.provider,
            model=self.model,
            payload={"user": str(user.id), "target": str(getattr(target, "id", target))},
        ):
            gap = get_skill_gap(user, target)
            next_actions = [
                {
                    "code": "learn_skill",
                    "skill": entry["skill"],
                    "skill_id": entry["skill_id"],
                    "from": entry["current_level"],
                    "to": entry["required_level"],
                }
                for entry in (gap["missing_skills"] + gap["partial_skills"])[:3]
            ]
            return SkillGapReport(
                profession=gap["profession"],
                readiness=gap["readiness"],
                matching=gap["matching_skills"],
                partial=gap["partial_skills"],
                missing=gap["missing_skills"],
                next_actions=next_actions,
            )

    # -- recommendations -------------------------------------------------
    def generate_career_recommendations(self, user, limit: int = 5) -> list[Recommendation]:
        from apps.matching.services import compute_profession_match, top_professions
        from apps.taxonomy.models import Profession

        from .intake_result import recommended_profession_slugs

        with _logged(
            AIUseCase.CAREER,
            user=user,
            provider=self.provider,
            model=self.model,
            payload={"user": str(user.id)},
        ):
            profile = getattr(user, "student_profile", None)
            interests = (
                set(profile.interests.values_list("id", flat=True)) if profile else set()
            )
            matches = top_professions(user, limit=limit)
            allowed = recommended_profession_slugs(profile) if profile else None
            if allowed is not None:
                # Shared skills alone would offer design to somebody who picked
                # sales, because both want communication.
                matches = sorted(
                    (
                        compute_profession_match(user, profession)
                        for profession in Profession.objects.filter(
                            is_active=True, slug__in=allowed
                        )
                    ),
                    key=lambda match: -match.score,
                )[:limit]
            return [_profession_recommendation(match, interests) for match in matches]

    def recommend_courses(self, user, limit: int = 5) -> list[Recommendation]:
        """Courses worth this person's time, strongest reason first.

        Three signals, read from the profile and never guessed:

          1. the skills their target profession asks for and they lack;
          2. the directions they said interest them;
          3. the fields they already have skills in — only when they have
             named neither a profession nor an interest.

        It used to know the first one alone, so a learner who had answered
        every question except "which profession" was recommended nothing.
        """
        from apps.common.enums import ModerationStatus, RequirementLevel
        from apps.learning.models import Course, Enrollment
        from apps.profiles.models import UserSkill
        from apps.profiles.services import get_skill_gap

        from .intake_result import goal_courses

        with _logged(
            AIUseCase.LEARNING,
            user=user,
            provider=self.provider,
            model=self.model,
            payload={"user": str(user.id), "limit": limit},
        ):
            profile = getattr(user, "student_profile", None)
            if profile is None:
                return []

            profession = profile.target_profession
            wanted: dict[str, dict] = {}
            if profession is not None:
                gap = get_skill_gap(user, profession)
                wanted = {
                    entry["skill_id"]: entry
                    for entry in gap["missing_skills"] + gap["partial_skills"]
                }

            # A language or a skill they came for outranks everything inferred.
            goal = {
                course.id: GOAL_SCORE - position
                for position, course in enumerate(goal_courses(profile))
            }

            interests = {c.id: c for c in profile.interests.all()}
            owned = {
                us.skill_id: us
                for us in UserSkill.objects.filter(
                    user=user, proficiency__gt=0
                ).select_related("skill__category")
            }
            # Soft skills sit under everything, so they point nowhere.
            fields = (
                {}
                if profession or interests
                else {
                    us.skill.category_id: us.skill.category
                    for us in owned.values()
                    if not us.skill.category.is_soft_skill
                }
            )
            if not (wanted or interests or fields or goal):
                return []

            enrolled = Enrollment.objects.filter(user=user).values("course_id")
            dismissed = AIRecommendation.objects.filter(
                user=user,
                type=RecommendationType.COURSE,
                status="DISMISSED",
                ref_id__isnull=False,
            ).values("ref_id")
            courses = (
                Course.objects.filter(status=ModerationStatus.PUBLISHED)
                .exclude(id__in=enrolled)
                .exclude(id__in=dismissed)
                .prefetch_related("skill_links__skill")
            )

            if goal and profession is None:
                courses = courses.filter(id__in=goal)

            scored: list[Recommendation] = []
            for course in courses:
                skills = [link.skill for link in course.skill_links.all()]
                categories = {course.category_id, *(s.category_id for s in skills)}
                closes = [s for s in skills if str(s.id) in wanted]
                liked = [c for key, c in interests.items() if key in categories]
                familiar = [c for key, c in fields.items() if key in categories]
                # Nothing left to learn there, whatever the topic.
                known = bool(skills) and all(
                    s.id in owned and owned[s.id].proficiency >= KNOWN_SKILL_LEVEL
                    for s in skills
                )

                data: dict = {"level": course.level}
                if course.id in goal:
                    score, code = max(goal[course.id], 60), "matches_goal"
                elif closes:
                    # A required skill is worth two preferred ones.
                    score = 40 + sum(
                        20
                        if wanted[str(s.id)]["requirement"] == RequirementLevel.REQUIRED
                        else 10
                        for s in closes
                    )
                    score += 5 if liked else 0
                    code = "closes_skill_gap"
                    data["skills"] = [s.name for s in closes]
                    data["profession"] = profession.name
                elif liked and not known:
                    # Kept below any required gap: the profession is a goal,
                    # an interest is a leaning.
                    score, code = 40, "matches_interest"
                    data["category"] = ", ".join(c.name for c in liked[:2])
                elif familiar and not known:
                    score, code = 30, "builds_on_skills"
                    data["category"] = ", ".join(c.name for c in familiar[:2])
                else:
                    continue

                # Proven quality decides between equals.
                if course.id not in goal:
                    score = min(100, score + round(float(course.rating_avg) * 2))
                scored.append(
                    Recommendation(
                        type=RecommendationType.COURSE,
                        ref_type="Course",
                        ref_id=str(course.id),
                        title=course.title,
                        score=score,
                        reason_code=code,
                        reason_data=data,
                    )
                )
            scored.sort(key=lambda r: (-r.score, r.title))
            return scored[:limit]

    def recommend_vacancies(self, user, limit: int = 5) -> list[Recommendation]:
        from apps.jobs.models import Application
        from apps.matching.eligibility import recommendable_matches
        from apps.matching.services import recompute_matches_for_student

        with _logged(
            AIUseCase.CAREER,
            user=user,
            provider=self.provider,
            model=self.model,
            payload={"user": str(user.id), "limit": limit},
        ):
            applied = set(
                Application.objects.filter(student=user).values_list(
                    "vacancy_id", flat=True
                )
            )
            matches = recommendable_matches(user).exclude(
                vacancy_id__in=applied
            )
            if not matches.exists():
                recompute_matches_for_student(user, limit=50)
                matches = recommendable_matches(user).exclude(
                    vacancy_id__in=applied
                )

            return [
                Recommendation(
                    type=RecommendationType.VACANCY,
                    ref_type="Vacancy",
                    ref_id=str(match.vacancy_id),
                    title=match.vacancy.title,
                    score=match.overall_score,
                    reason_code="match_score",
                    reason_data={
                        "company": match.vacancy.employer.display_name,
                        "matched": [s["skill"] for s in match.matched_skills[:4]],
                        "missing": [s["skill"] for s in match.missing_skills[:3]],
                        "explanation": match.explanation,
                    },
                )
                for match in matches.select_related(
                    "vacancy", "vacancy__employer"
                ).order_by("-overall_score")[:limit]
            ]

    def analyze_capability(self, user) -> CapabilityInsight: ...

    def analyze_capability(self, user) -> CapabilityInsight:
        """Hard and soft ability, reported side by side.

        The two are never averaged into one number: a strong engineer who has
        not been assessed on communication and a strong communicator who
        cannot yet code would come out identical, and the advice each needs is
        the opposite of the other's.
        """
        from .capability import build_capability_report

        report = build_capability_report(user)
        return CapabilityInsight(
            hard=report.hard,
            soft=report.soft,
            balance=report.balance,
            notes=report.notes,
            next_actions=report.next_actions,
        )

    # -- matching --------------------------------------------------------
    def calculate_match(self, student, vacancy):
        from apps.matching.engine import compute_match

        return compute_match(student, vacancy)

    def explain_candidate(self, student, vacancy) -> Explanation:
        """The "Why this candidate?" answer required by prompt §19.

        Facts and codes, not a percentage and not free prose: the employer sees
        what the score is made of, and the reasoning stays auditable.
        """
        from apps.matching.services import get_match

        with _logged(
            AIUseCase.MATCH_EXPLAIN,
            user=student,
            provider=self.provider,
            model=self.model,
            payload={"student": str(student.id), "vacancy": str(vacancy.id)},
        ):
            match = get_match(student, vacancy)
            if match is None:
                return Explanation(summary_code="no_match_data")

            if match.overall_score >= 80:
                summary = "strong_candidate"
            elif match.overall_score >= 60:
                summary = "promising_candidate"
            elif match.overall_score >= 40:
                summary = "partial_candidate"
            else:
                summary = "weak_candidate"

            return Explanation(
                summary_code=summary,
                reasons=match.explanation,
                data={
                    "overall": match.overall_score,
                    "coverage": match.coverage_score,
                    "knowledge": match.knowledge_score,
                    "verification": match.verification_score,
                    "experience": match.experience_score,
                    "matched_skills": match.matched_skills,
                    "missing_skills": match.missing_skills,
                },
            )

    # -- CV --------------------------------------------------------------
    def improve_cv(self, cv, vacancy=None) -> list[dict]:
        from apps.experience.models import Experience
        from apps.profiles.models import SkillStatus, UserSkill

        with _logged(
            AIUseCase.CV,
            user=cv.user,
            provider=self.provider,
            model=self.model,
            payload={"cv": str(cv.id), "vacancy": str(vacancy.id) if vacancy else None},
        ):
            suggestions: list[dict] = []
            user = cv.user

            if not cv.summary:
                suggestions.append({"code": "cv.add_summary", "severity": "high"})
            if len(cv.summary or "") > 600:
                suggestions.append({"code": "cv.summary_too_long", "severity": "low"})

            unverified = UserSkill.objects.filter(
                user=user, status=SkillStatus.DECLARED
            ).count()
            if unverified:
                suggestions.append(
                    {
                        "code": "cv.verify_skills",
                        "severity": "medium",
                        "data": {"count": unverified},
                    }
                )

            if not Experience.objects.filter(user=user).exists():
                suggestions.append({"code": "cv.add_experience", "severity": "high"})

            without_skills = Experience.objects.filter(
                user=user, skill_links__isnull=True
            ).count()
            if without_skills:
                suggestions.append(
                    {
                        "code": "cv.tag_experience_skills",
                        "severity": "medium",
                        "data": {"count": without_skills},
                    }
                )

            if vacancy is not None:
                match = self.calculate_match(user, vacancy)
                if match.missing_skills:
                    suggestions.append(
                        {
                            "code": "cv.missing_for_vacancy",
                            "severity": "high",
                            "data": {
                                "skills": [s["skill"] for s in match.missing_skills[:5]],
                                "vacancy": vacancy.title,
                            },
                        }
                    )
            return suggestions


class LLMAIService(RuleBasedAIService):
    """Scaffold for a hosted model.

    Inherits the rule-based behaviour so an unconfigured or failing provider
    degrades to something correct instead of to nothing. Each method would call
    the provider, run the output through `safety.check_text`, and fall back to
    `super()` on error — the wiring is intentionally left explicit rather than
    half-implemented against a provider that has not been chosen (TZ §21).
    """

    def __init__(self, config: AIProviderConfig):
        self.config = config
        self.provider = config.provider
        self.model = config.model

    def _api_key(self) -> str | None:
        import os

        if not self.config.api_key_env_name:
            return None
        return os.environ.get(self.config.api_key_env_name)


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------
def get_ai_service() -> AIService:
    config = AIProviderConfig.objects.filter(is_active=True).first()
    if config is None or config.provider == AIProvider.RULE_BASED:
        return RuleBasedAIService()
    return LLMAIService(config)


# ---------------------------------------------------------------------------
# Persistence of recommendations
# ---------------------------------------------------------------------------
def refresh_recommendations(user, *, limit: int = 5) -> int:
    """Regenerate and store the user's recommendation set."""
    service = get_ai_service()
    produced: list[Recommendation] = []
    produced += service.recommend_courses(user, limit=limit)
    produced += service.recommend_vacancies(user, limit=limit)
    produced += service.generate_career_recommendations(user, limit=3)

    for item in produced:
        AIRecommendation.objects.update_or_create(
            user=user,
            type=item.type,
            ref_id=item.ref_id,
            defaults={
                "ref_type": item.ref_type,
                "title": item.title[:255],
                "score": item.score,
                "reason_code": item.reason_code,
                "reason_data": item.reason_data,
                "expires_at": timezone.now() + timezone.timedelta(days=14),
            },
        )
    return len(produced)


def get_recommendations(user, *, type: str | None = None, limit: int = 20):
    queryset = AIRecommendation.objects.filter(user=user).exclude(status="DISMISSED")
    if type:
        queryset = queryset.filter(type=type)
    if not queryset.exists():
        refresh_recommendations(user)
        queryset = AIRecommendation.objects.filter(user=user).exclude(status="DISMISSED")
        if type:
            queryset = queryset.filter(type=type)
    return queryset.order_by("-score")[:limit]


def _profession_recommendation(match, interest_ids: set) -> Recommendation:
    """Why this profession is worth a look, in the terms the person gave us.

    The only reason this could give was a tally — "0 of 5 required skills
    met". A tally is a score, not a reason, and it reads as a verdict on the
    reader. What explains a suggestion is what they already have and what
    they said interested them, so those come first and the tally is what is
    left when neither of them is true.

    Partly-held skills are listed apart from absent ones. Both were stored in
    `missing_skills` when the match was computed, so a skill somebody had
    declared themselves came back to them under "you are missing" — which is
    the complaint about declared skills not counting, in its plainest form.

    The list parameter is called `skills` because that is the name both
    screens already join with commas before rendering.
    """
    partial = [
        entry["skill"] for entry in match.missing_skills if entry.get("current_level")
    ]
    absent = [
        entry["skill"]
        for entry in match.missing_skills
        if not entry.get("current_level")
    ]
    met = [entry["skill"] for entry in match.matched_skills]

    data: dict = {
        "readiness": match.score,
        "required_met": match.breakdown.get("required_met", 0),
        "required_total": match.breakdown.get("required_total", 0),
        "missing": absent[:3],
    }

    if met:
        code = "profession_skills_met"
        data["skills"] = met[:3]
    elif partial:
        code = "profession_skills_partial"
        data["skills"] = partial[:3]
    elif match.profession.category_id in interest_ids:
        code = "profession_interest"
        data["category"] = match.profession.category.name
    else:
        code = "profession_readiness"

    return Recommendation(
        type=RecommendationType.PROFESSION,
        ref_type="Profession",
        ref_id=str(match.profession_id),
        title=match.profession.name,
        score=match.score,
        reason_code=code,
        reason_data=data,
    )
