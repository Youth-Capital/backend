"""Running the orientation survey and writing its reading onto the profile."""

from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from apps.common.exceptions import Conflict, DomainError

from . import orientation
from .models import OrientationStatus, OrientationSurvey, StudentProfile


def _profile(user) -> StudentProfile:
    profile = StudentProfile.objects.filter(user=user).first()
    if profile is None:
        raise DomainError("Student profile missing.", code="no_profile")
    return profile


def get_or_start(user) -> OrientationSurvey:
    survey, _ = OrientationSurvey.objects.get_or_create(user=user)
    return survey


def describe(survey: OrientationSurvey, profile: StudentProfile) -> dict:
    """Everything the client needs to draw the current step."""
    completed = survey.completed_at is not None
    return {
        "status": OrientationStatus.COMPLETED if completed else profile.orientation_status,
        "questions": orientation.bank_payload(),
        "total": orientation.TOTAL,
        "answers": survey.answers,
        "position": survey.position,
        "completed_at": survey.completed_at,
        # The reading is shown only once there is one; a half-answered survey
        # has nothing honest to say yet.
        "analysis": profile.orientation if completed else None,
    }


@transaction.atomic
def save_step(user, *, answers: dict | None, position) -> OrientationSurvey:
    """Record answers and where the person is. One call per Back/Continue."""
    survey = OrientationSurvey.objects.select_for_update().get(pk=get_or_start(user).pk)
    if survey.completed_at is not None:
        raise Conflict("The survey is already finished.", code="orientation_completed")

    merged = dict(survey.answers or {})
    for question_id, value in (answers or {}).items():
        try:
            merged[question_id] = orientation.validate_answer(question_id, value)
        except ValueError as error:
            raise DomainError(
                str(error), code=str(error), details={"question": question_id}
            ) from error

    if position is not None:
        try:
            position = int(position)
        except (TypeError, ValueError) as error:
            raise DomainError("Invalid position.", code="invalid_position") from error
        # Never past the first unanswered question: the position is where the
        # person *is*, and they cannot be beyond something they have not seen.
        ceiling = min(orientation.first_unanswered(merged), orientation.TOTAL - 1)
        survey.position = max(0, min(position, ceiling))

    survey.answers = merged
    survey.save(update_fields=["answers", "position", "updated_at"])
    return survey


@transaction.atomic
def complete(user) -> OrientationSurvey:
    """Analyse the answers, store the reading on the profile, close the survey."""
    survey = OrientationSurvey.objects.select_for_update().get(pk=get_or_start(user).pk)
    profile = _profile(user)
    if survey.completed_at is not None:
        # Idempotent: a double-clicked "Finish" is not an error.
        return survey
    if not orientation.is_complete(survey.answers or {}):
        raise DomainError(
            "Answer every question first.",
            code="orientation_incomplete",
            details={"position": orientation.first_unanswered(survey.answers or {})},
        )

    now = timezone.now()
    profile.orientation = orientation.analyse(survey.answers)
    profile.orientation_status = OrientationStatus.COMPLETED
    profile.orientation_completed_at = now
    profile.save(
        update_fields=[
            "orientation",
            "orientation_status",
            "orientation_completed_at",
            "updated_at",
        ]
    )

    # Topics the taxonomy already knows go into the profile's own interests —
    # added, never replacing what the person picked elsewhere (the intake
    # interview writes the same field).
    slugs = orientation.interest_category_slugs(survey.answers)
    if slugs:
        from apps.taxonomy.models import SkillCategory

        profile.interests.add(*SkillCategory.objects.filter(slug__in=slugs))

    survey.completed_at = now
    survey.position = orientation.TOTAL - 1
    survey.save(update_fields=["completed_at", "position", "updated_at"])

    from apps.common.recompute import schedule_recompute

    schedule_recompute(user, reason="orientation")
    return survey
