"""Learning endpoints."""

import logging

from django.db.models import Q
from django.utils.translation import get_language
from drf_spectacular.utils import extend_schema
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.common.access import company_owned
from apps.common.enums import ModerationStatus, Role
from apps.common.exceptions import DomainError, NotAllowed
from apps.common.permissions import IsAdmin, IsOwnerOrAdmin

from ..models import Certificate, Course, CourseSkill, Enrollment, Lesson, LessonNote
from ..services import (
    can_open_course,
    can_open_lesson,
    complete_lesson,
    enroll,
    generate_course_slug,
    get_course_analytics,
    moderate_course,
    submit_for_review,
)
from .serializers import (
    CertificateSerializer,
    CourseDetailSerializer,
    CourseListSerializer,
    CourseMaterialSerializer,
    CourseModuleWriteSerializer,
    CourseSkillSerializer,
    CourseWriteSerializer,
    EnrollmentSerializer,
    LessonDetailSerializer,
    LessonNoteSerializer,
)

logger = logging.getLogger(__name__)


@extend_schema(tags=["learning"])
class CourseViewSet(viewsets.ModelViewSet):
    """Catalogue for learners, authoring surface for employers and admins."""

    permission_classes = [IsAuthenticated]
    filterset_fields = [
        "category",
        "level",
        "language",
        "provider_type",
        "is_certified",
        "employer",
    ]
    ordering_fields = [
        "published_at",
        "rating_avg",
        "enrollment_count",
        "duration_minutes",
        "created_at",
    ]

    @property
    def search_fields(self):
        fields = ["title", "summary", "description"]
        # Admins look courses up by who sent them. Nobody else may: searching
        # by an author's email would tell anyone whether that address wrote a
        # published course.
        user = getattr(getattr(self, "request", None), "user", None)
        if user is not None and getattr(user, "is_admin", False):
            fields += ["employer__legal_name", "employer__brand_name", "author__email"]
        return fields

    def get_queryset(self):
        user = self.request.user
        base = Course.objects.select_related(
            "employer", "category", "provider"
        ).prefetch_related("skill_links__skill")

        if self.action in {"retrieve", "modules"}:
            base = base.prefetch_related("modules__lessons", "tests")

        # Everyone sees published courses. Admins see everything, including
        # the moderation queue — and who each course came from, which the
        # serializer reads off these relations.
        if user.is_admin:
            queryset = base.select_related(
                "author__student_profile",
                "author__employer_profile",
                "provider",
                "moderated_by__student_profile",
                "moderated_by__employer_profile",
            )
        elif user.role == Role.EMPLOYER:
            company = getattr(user, "employer_profile", None)
            mine = Q(author=user)
            if company is not None:
                mine = mine | Q(employer=company)

            if self.request.query_params.get("scope") == "catalogue":
                # Deliberate opt-in: browsing what the platform offers.
                queryset = base.filter(Q(status=ModerationStatus.PUBLISHED) | mine)
            else:
                # A company's course page is a management surface, so it shows
                # that company's courses — drafts included.
                #
                # It used to add every published course on the platform, which
                # is how one employer's page came to list six other companies'
                # courses beside their own, each with an "Analytics" button
                # that answers 403. Nothing leaked; the list simply had no
                # business offering the row. Same fault as the vacancy list.
                queryset = base.filter(mine)
        else:
            queryset = base.filter(status=ModerationStatus.PUBLISHED)

        skill = self.request.query_params.get("skill")
        if skill:
            queryset = queryset.filter(skill_links__skill_id=skill)

        moderation_status = self.request.query_params.get("status")
        if moderation_status and user.is_admin:
            queryset = queryset.filter(status=moderation_status)

        return queryset.distinct()

    def get_serializer_class(self):
        if self.action in {"create", "update", "partial_update"}:
            return CourseWriteSerializer
        if self.action == "retrieve":
            return CourseDetailSerializer
        return CourseListSerializer

    def get_serializer_context(self):
        context = super().get_serializer_context()
        user = self.request.user
        if user.is_authenticated and user.role == Role.STUDENT:
            context["enrollments_by_course"] = {
                e.course_id: e for e in Enrollment.objects.filter(user=user)
            }
        return context

    def perform_create(self, serializer):
        user = self.request.user
        if user.role not in {Role.EMPLOYER, Role.ADMIN} and not user.is_superuser:
            raise NotAllowed("Only employers and admins can create courses.")

        company = getattr(user, "employer_profile", None)
        serializer.save(
            author=user,
            employer=company,
            provider_type="EMPLOYER" if company else "PLATFORM",
            slug=generate_course_slug(serializer.validated_data["title"]),
        )

    def perform_update(self, serializer):
        course = self.get_object()
        self._assert_can_edit(course)
        serializer.save()

    def perform_destroy(self, instance):
        self._assert_can_edit(instance)
        instance.status = ModerationStatus.ARCHIVED
        instance.save(update_fields=["status", "updated_at"])

    def _assert_can_edit(self, course: Course) -> None:
        user = self.request.user
        if user.is_admin:
            return
        company = getattr(user, "employer_profile", None)
        if course.author_id == user.id or (company and course.employer_id == company.id):
            return
        raise NotAllowed("You cannot edit this course.")

    @extend_schema(responses={200: CourseListSerializer(many=True)})
    @action(detail=False, methods=["get"])
    def recommended(self, request):
        """The catalogue narrowed to this learner, each course with its reason.

        Computed on request rather than read from the stored recommendations:
        those are kept for two weeks, and a list that still argues for the
        profession somebody changed this morning is worse than none.
        """
        from apps.ai.services import get_ai_service

        if request.user.role != Role.STUDENT:
            raise NotAllowed("Only learners get course recommendations.")

        picks = get_ai_service().recommend_courses(request.user, limit=24)
        courses = {
            str(course.id): course
            for course in self.get_queryset().filter(id__in=[p.ref_id for p in picks])
        }
        return Response(
            [
                {
                    "course": self.get_serializer(courses[pick.ref_id]).data,
                    "reason_code": pick.reason_code,
                    "reason_data": pick.reason_data,
                }
                for pick in picks
                if pick.ref_id in courses
            ]
        )

    # -- learner actions -------------------------------------------------
    @extend_schema(request=None, responses={201: EnrollmentSerializer})
    @action(detail=True, methods=["post"])
    def enroll(self, request, pk=None):
        from apps.billing.enums import Feature as BillingFeature
        from apps.billing.services import consume

        course = self.get_object()
        # Before the quota is charged: an external course cannot be enrolled
        # on, and refusing it must not cost the learner an enrolment.
        if course.external_url:
            raise DomainError(
                "This course is taken on the partner's site.", code="course_is_external"
            )
        consume(request.user, BillingFeature.COURSE_ENROLLMENT)
        enrollment = enroll(request.user, course)
        return Response(
            EnrollmentSerializer(enrollment).data, status=status.HTTP_201_CREATED
        )

    @extend_schema(responses={200: dict})
    @action(detail=True, methods=["get"])
    def analytics(self, request, pk=None):
        """Employer-facing course performance (prompt §15)."""
        course = self.get_object()
        self._assert_can_edit(course)
        return Response(get_course_analytics(course))

    # -- authoring workflow ----------------------------------------------
    @extend_schema(request=None, responses={200: CourseDetailSerializer})
    @action(detail=True, methods=["post"], url_path="submit")
    def submit(self, request, pk=None):
        course = self.get_object()
        self._assert_can_edit(course)
        course = submit_for_review(course, actor=request.user)
        return Response(CourseDetailSerializer(course).data)

    @extend_schema(request=dict, responses={200: CourseDetailSerializer})
    @action(detail=True, methods=["post"], permission_classes=[IsAdmin])
    def moderate(self, request, pk=None):
        course = moderate_course(
            self.get_object(),
            approve=bool(request.data.get("approve")),
            actor=request.user,
            note=request.data.get("note", ""),
        )
        return Response(CourseDetailSerializer(course).data)

    @extend_schema(request=CourseSkillSerializer, responses={201: CourseSkillSerializer})
    @action(detail=True, methods=["post"], url_path="skills")
    def add_skill(self, request, pk=None):
        course = self.get_object()
        self._assert_can_edit(course)
        serializer = CourseSkillSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        link, _created = CourseSkill.objects.update_or_create(
            course=course,
            skill=serializer.validated_data["skill"],
            defaults={
                "target_proficiency": serializer.validated_data.get(
                    "target_proficiency", 60
                ),
                "weight": serializer.validated_data.get("weight", 1),
            },
        )
        return Response(CourseSkillSerializer(link).data, status=201)

    @extend_schema(request=None, responses={204: None})
    @action(
        detail=True,
        methods=["delete"],
        url_path=r"skills/(?P<skill_id>[0-9a-f-]+)",
    )
    def remove_skill(self, request, pk=None, skill_id=None):
        """Adding a skill had an endpoint and taking one off did not, so a
        mistaken pick stayed on the course for good."""
        course = self.get_object()
        self._assert_can_edit(course)
        CourseSkill.objects.filter(course=course, skill_id=skill_id).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


def _questions_without_answers(questions: list[dict]) -> list[dict]:
    """The learner's copy: prompt and options, never the answer index."""
    return [
        {"index": index, "question": item["question"], "options": item["options"]}
        for index, item in enumerate(questions)
    ]


@extend_schema(tags=["learning"])
class LessonViewSet(viewsets.ModelViewSet):
    """Lesson bodies are gated: enrol, or it must be a free preview.

    Reading was guarded from the start; writing was not. This is a
    ModelViewSet, so `create`, `update` and `destroy` came for free with only
    `IsAuthenticated` behind them — any signed-in account, a student included,
    could rewrite the text of any lesson on the platform, point its video
    somewhere else, or delete it outright. Proven, then closed: the course's
    own edit rule now governs its lessons, because a lesson is not a thing
    somebody owns separately from the course it belongs to.
    """

    permission_classes = [IsAuthenticated]
    serializer_class = LessonDetailSerializer

    def get_queryset(self):
        """The same rule `can_open_lesson` applies, expressed as a filter.

        `retrieve` has always asked `can_open_lesson`. `list` never did — it
        inherited this queryset, and this queryset was every lesson on the
        platform. Since the list serialiser is the detail serialiser, one
        unauthenticated-in-spirit request returned the body, transcript, video
        address and attachments of every lesson the platform hosts, paid or
        draft. The guard existed; it was simply not on this path.

        Writing it as a queryset rather than filtering in Python keeps
        pagination honest and closes `get_object` at the same time, so a
        lesson somebody may not read is not a lesson they can PATCH either.
        """
        user = self.request.user
        base = Lesson.objects.select_related("module__course")
        if user.is_admin:
            return base

        return base.filter(
            # The shop window: free, and only while the course is on sale.
            Q(is_free_preview=True, module__course__status=ModerationStatus.PUBLISHED)
            # Theirs to begin with.
            | Q(module__course__author=user)
            | company_owned(user, "module__course__employer")
            # Bought, or enrolled on.
            | Q(module__course__enrollments__user=user)
        ).distinct()

    def _assert_can_edit_course(self, course) -> None:
        user = self.request.user
        if user.is_admin:
            return
        company = getattr(user, "employer_profile", None)
        if course.author_id == user.id or (company and course.employer_id == company.id):
            return
        raise NotAllowed("You cannot edit this course.")

    def perform_create(self, serializer):
        module = serializer.validated_data.get("module")
        if module is None:
            raise NotAllowed("A lesson must belong to a module.")
        self._assert_can_edit_course(module.course)
        serializer.save()

    def perform_update(self, serializer):
        lesson = self.get_object()
        self._assert_can_edit_course(lesson.module.course)
        # A lesson must not be moved into a course the caller cannot edit —
        # otherwise the check above is a formality anybody can step around.
        target = serializer.validated_data.get("module")
        if target is not None and target.id != lesson.module_id:
            self._assert_can_edit_course(target.course)
        serializer.save()

    def perform_destroy(self, instance):
        self._assert_can_edit_course(instance.module.course)
        instance.delete()

    def retrieve(self, request, *args, **kwargs):
        lesson = self.get_object()
        if not can_open_lesson(request.user, lesson):
            raise NotAllowed("Enrol in the course to open this lesson.", code="not_enrolled")
        # With the request in context: a material's link is signed for the
        # person reading, and without it the link the page gets cannot open.
        return Response(
            LessonDetailSerializer(lesson, context=self.get_serializer_context()).data
        )


    @extend_schema(request=None, responses={200: dict})
    @action(detail=True, methods=["post"])
    def recap(self, request, pk=None):
        """A short revision recap of this lesson.

        Built from the lesson's own text — its body and the transcript an
        author pasted — never from the video itself, which the platform cannot
        hear. When there is no text the answer says so; a model asked to
        summarise a video it never watched writes something plausible, and a
        confident wrong recap of a security lesson is worse than none.

        Cached against a fingerprint of that text, so editing the lesson
        regenerates it and re-reading it does not.
        """
        from django.utils import timezone

        from ..recap import (
            build_recap,
            can_recap,
            recap_source,
            source_fingerprint,
        )

        lesson = self.get_object()
        if not can_open_lesson(request.user, lesson):
            raise NotAllowed(
                "Enrol in the course to open this lesson.", code="not_enrolled"
            )

        allowed, reason = can_recap(lesson)
        if not allowed:
            return Response(
                {"available": False, "reason": reason, "recap": ""},
                status=status.HTTP_200_OK,
            )

        fingerprint = source_fingerprint(recap_source(lesson))
        if lesson.recap and lesson.recap_source_hash == fingerprint:
            return Response(
                {
                    "available": True,
                    "recap": lesson.recap,
                    "cached": True,
                    "generated_at": lesson.recap_generated_at,
                }
            )

        from apps.billing.enums import Feature as BillingFeature
        from apps.billing.services import consume

        # Metered like any other model call, and only when one is actually
        # about to be made — a cached recap costs nobody anything.
        consume(request.user, BillingFeature.AI_CHAT)

        language = {
            "ru": "Russian",
            "en": "English",
            "uz": "Uzbek (latin script)",
        }.get(get_language() or "uz", "Uzbek (latin script)")

        try:
            text = build_recap(lesson, language=language)
        except RuntimeError:
            # No model configured. Honest emptiness, not an invented summary.
            return Response({"available": False, "reason": "no_model", "recap": ""})
        except Exception:
            logger.exception("Recap generation failed for lesson %s", lesson.id)
            raise DomainError(
                "The recap could not be generated. Try again in a minute.",
                code="recap_failed",
            )

        lesson.recap = text
        lesson.recap_source_hash = fingerprint
        lesson.recap_generated_at = timezone.now()
        lesson.save(
            update_fields=[
                "recap",
                "recap_source_hash",
                "recap_generated_at",
                "updated_at",
            ]
        )
        return Response(
            {
                "available": True,
                "recap": text,
                "cached": False,
                "generated_at": lesson.recap_generated_at,
            }
        )


    @extend_schema(request=None, responses={200: dict})
    @action(detail=True, methods=["post"])
    def ask(self, request, pk=None):
        """Answer a learner's question about this lesson, from this lesson.

        The reply is built only out of excerpts of the course's own text, and
        those excerpts come back with it. That is the whole design: a model
        asked a course question with no course attached answers from its own
        memory of the subject, fluently and in the platform's voice, and the
        learner has no way to tell that apart from what they were taught.

        Same gate as the lesson body — enrol, or it is a free preview. The
        question goes through the safety filter before it reaches a provider,
        and the call is metered like any other.
        """
        from apps.ai.safety import check_text

        from ..tutor import QUESTION_MAX_CHARS, build_answer, can_answer

        lesson = self.get_object()
        if not can_open_lesson(request.user, lesson):
            raise NotAllowed(
                "Enrol in the course to open this lesson.", code="not_enrolled"
            )

        question = str(request.data.get("question", "")).strip()
        if not question:
            raise DomainError("Ask a question first.", code="question_required")
        if len(question) > QUESTION_MAX_CHARS:
            raise DomainError(
                "That question is too long — ask it in a sentence or two.",
                code="question_too_long",
            )

        verdict = check_text(question, user=request.user, request=request)
        if not verdict.allowed:
            return Response(
                {
                    "available": False,
                    "reason": "blocked",
                    "answer": verdict.message,
                    "escalate_to": verdict.escalate_to,
                }
            )

        allowed, reason = can_answer(lesson)
        if not allowed:
            # Nothing written down to answer from. Said plainly rather than
            # handed to a model that would answer anyway.
            return Response({"available": False, "reason": reason, "answer": ""})

        from apps.billing.enums import Feature as BillingFeature
        from apps.billing.services import consume

        consume(request.user, BillingFeature.AI_CHAT)

        language = {
            "ru": "Russian",
            "en": "English",
            "uz": "Uzbek (latin script)",
        }.get(get_language() or "uz", "Uzbek (latin script)")

        return Response(
            build_answer(lesson, question, language=language, user=request.user)
        )


    @extend_schema(request=None, responses={200: dict})
    @action(detail=True, methods=["post"])
    def check(self, request, pk=None):
        """The questions for this lesson — without the answers.

        Generated from the lesson's own text, cached against a fingerprint of
        it exactly like the recap, and served with the `answer` key stripped.
        The key stays on the server: a quiz whose answers are in the page
        measures nothing, and the page is the first place anyone will look.
        """
        from django.utils import timezone

        from ..recap import (
            build_check,
            can_recap,
            recap_source,
            source_fingerprint,
        )

        lesson = self.get_object()
        if not can_open_lesson(request.user, lesson):
            raise NotAllowed(
                "Enrol in the course to open this lesson.", code="not_enrolled"
            )

        allowed, reason = can_recap(lesson)
        if not allowed:
            return Response({"available": False, "reason": reason, "questions": []})

        from ..models import LessonQuiz
        from ..quizgen import build_for

        fingerprint = source_fingerprint(recap_source(lesson))

        # 1. This learner's own quiz, if it still matches the lesson.
        mine = LessonQuiz.objects.filter(lesson=lesson, user=request.user).first()
        if mine and mine.source_hash == fingerprint and mine.questions:
            return Response(
                {
                    "available": True,
                    "personal": True,
                    "questions": _questions_without_answers(mine.questions),
                }
            )

        language = {
            "ru": "Russian",
            "en": "English",
            "uz": "Uzbek (latin script)",
        }.get(get_language() or "uz", "Uzbek (latin script)")

        from apps.billing.enums import Feature as BillingFeature
        from apps.billing.services import consume

        # 2. Write them one.
        #
        # Charged before the call, not after: the quota exists to bound spend,
        # and a check that runs after the model has already been paid for
        # bounds nothing.
        consume(request.user, BillingFeature.AI_CHAT)

        attempt = (mine.attempt + 1) if mine else 0
        personal = []
        try:
            personal = build_for(
                lesson, request.user, language=language, attempt=attempt
            )
        except RuntimeError:
            # No model configured. Not an error -- the shared set below is the
            # feature as it was before quizzes were per-learner.
            personal = []
        except Exception:
            logger.exception("Personal quiz failed for lesson %s", lesson.id)
            personal = []

        if personal:
            LessonQuiz.objects.update_or_create(
                lesson=lesson,
                user=request.user,
                defaults={
                    "questions": personal,
                    "source_hash": fingerprint,
                    "attempt": attempt,
                },
            )
            return Response(
                {
                    "available": True,
                    "personal": True,
                    "questions": _questions_without_answers(personal),
                }
            )

        # 3. The shared set. Everyone gets the same three, which is what this
        #    endpoint did before and is still better than no check at all.
        if lesson.check_questions and lesson.check_source_hash == fingerprint:
            return Response(
                {
                    "available": True,
                    "personal": False,
                    "questions": _questions_without_answers(lesson.check_questions),
                }
            )

        try:
            questions = build_check(lesson, language=language)
        except RuntimeError:
            return Response(
                {"available": False, "reason": "no_model", "questions": []}
            )
        except Exception:
            logger.exception("Check generation failed for lesson %s", lesson.id)
            raise DomainError(
                "The questions could not be generated. Try again in a minute.",
                code="check_failed",
            )

        if not questions:
            # The model produced nothing usable. Better to say so than to show
            # a broken widget the learner cannot answer.
            return Response(
                {"available": False, "reason": "no_questions", "questions": []}
            )

        lesson.check_questions = questions
        lesson.check_source_hash = fingerprint
        lesson.save(update_fields=["check_questions", "check_source_hash", "updated_at"])

        return Response(
            {
                "available": True,
                "personal": False,
                "questions": _questions_without_answers(questions),
            }
        )

    @extend_schema(request=dict, responses={200: dict})
    @action(detail=True, methods=["post"], url_path="check/submit")
    def check_submit(self, request, pk=None):
        """Mark the attempt and record the score.

        Answers arrive as {"0": 2, "1": 0, ...}. Grading is done here against
        the stored key, and the feedback returned says which option was right
        and why — a wrong answer with no explanation teaches nothing.
        """
        from django.utils import timezone

        from ..models import Enrollment, LessonProgress
        from ..recap import grade, recap_source, source_fingerprint

        lesson = self.get_object()
        if not can_open_lesson(request.user, lesson):
            raise NotAllowed(
                "Enrol in the course to open this lesson.", code="not_enrolled"
            )

        from ..models import LessonQuiz

        fingerprint = source_fingerprint(recap_source(lesson))

        # Graded against the set this learner was actually shown.
        #
        # Their own quiz first: grading a personal quiz against the shared key
        # would mark a correct answer wrong, and the option order alone
        # guarantees it -- index 2 in their questions is not index 2 in
        # anybody else's.
        mine = LessonQuiz.objects.filter(lesson=lesson, user=request.user).first()
        if mine and mine.questions:
            key, key_hash = mine.questions, mine.source_hash
        elif lesson.check_questions:
            key, key_hash = lesson.check_questions, lesson.check_source_hash
        else:
            raise DomainError("This lesson has no questions.", code="no_questions")

        # The lesson may have been edited between asking and answering, which
        # would grade the learner against questions they never saw.
        if key_hash != fingerprint:
            return Response(
                {"stale": True, "score": None, "results": []},
                status=status.HTTP_409_CONFLICT,
            )

        answers = request.data.get("answers")
        if not isinstance(answers, dict):
            raise DomainError("Send the answers.", code="validation_error")

        score, results = grade(key, answers)

        # Recorded only for someone actually enrolled: an author previewing
        # their own lesson is not a learner, and their attempt would show up in
        # the course's own analytics.
        enrollment = Enrollment.objects.filter(
            user=request.user, course=lesson.module.course
        ).first()
        if enrollment is not None:
            progress, _ = LessonProgress.objects.get_or_create(
                enrollment=enrollment, lesson=lesson
            )
            progress.check_attempts += 1
            # The best attempt stands: the point is whether they understand it
            # now, not whether they understood it the first time.
            progress.check_score = max(progress.check_score or 0, score)
            progress.check_answered_at = timezone.now()
            progress.save(
                update_fields=[
                    "check_attempts",
                    "check_score",
                    "check_answered_at",
                    "updated_at",
                ]
            )

        return Response({"stale": False, "score": score, "results": results})

    @extend_schema(request=dict, responses={200: EnrollmentSerializer})
    @action(detail=True, methods=["post"])
    def complete(self, request, pk=None):
        enrollment = complete_lesson(
            request.user,
            self.get_object(),
            seconds_spent=int(request.data.get("seconds_spent", 0)),
        )
        return Response(EnrollmentSerializer(enrollment).data)


@extend_schema(tags=["learning"])
class MyEnrollmentViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsAuthenticated]
    serializer_class = EnrollmentSerializer
    filterset_fields = ["status"]

    def get_queryset(self):
        return (
            Enrollment.objects.filter(user=self.request.user)
            .select_related("course", "course__employer", "course__category")
            .prefetch_related("lesson_progress", "course__skill_links__skill")
            .order_by("-last_activity_at", "-enrolled_at")
        )


@extend_schema(tags=["learning"])
class MyCertificateViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsAuthenticated]
    serializer_class = CertificateSerializer

    def get_queryset(self):
        return Certificate.objects.filter(user=self.request.user).select_related("course")


@extend_schema(tags=["learning"])
class MyNoteViewSet(viewsets.ModelViewSet):
    """Notes a student writes for themselves while studying.

    Every method reaches its object through `get_queryset`, which is filtered
    to the requesting user. Someone else's note is therefore not forbidden but
    absent — a 404 rather than a 403, so the endpoint cannot be used to learn
    that a given note id exists.
    """

    permission_classes = [IsAuthenticated, IsOwnerOrAdmin]
    serializer_class = LessonNoteSerializer
    filterset_fields = ["course", "lesson"]
    search_fields = ["title", "content"]
    ordering_fields = ["updated_at", "created_at"]

    def get_queryset(self):
        return (
            LessonNote.objects.filter(user=self.request.user)
            .select_related("course", "lesson")
            .order_by("-updated_at")
        )

    def perform_create(self, serializer):
        self._assert_can_study(
            serializer.validated_data["course"], serializer.validated_data.get("lesson")
        )
        serializer.save(user=self.request.user)

    def perform_update(self, serializer):
        # Re-checked on edit: a note can be moved to another lesson, and
        # access is not something to verify once at creation and then trust.
        course = serializer.validated_data.get("course", serializer.instance.course)
        lesson = serializer.validated_data.get("lesson", serializer.instance.lesson)
        self._assert_can_study(course, lesson)
        serializer.save()

    def _assert_can_study(self, course, lesson) -> None:
        """Notes follow the lesson reader's rules, not looser ones.

        Otherwise the note body becomes a side channel: paste a paragraph of a
        course you never enrolled in, save it, read it back forever.
        """
        allowed = (
            can_open_lesson(self.request.user, lesson)
            if lesson is not None
            else can_open_course(self.request.user, course)
        )
        if not allowed:
            raise NotAllowed(
                "Enrol in the course before taking notes on it.", code="not_enrolled"
            )


class CourseAuthoringMixin:
    """One place that answers "may this person change this course?".

    Modules, lessons and materials all hang off a course, and none of them is
    owned separately from it. Three copies of the rule would be three chances
    to write it slightly differently — which is how the lesson endpoints ended
    up with no rule at all.
    """

    def assert_can_edit_course(self, course) -> None:
        user = self.request.user
        if user.is_admin:
            return
        company = getattr(user, "employer_profile", None)
        if course.author_id == user.id or (
            company is not None and course.employer_id == company.id
        ):
            return
        raise NotAllowed("You cannot edit this course.")


@extend_schema(tags=["learning"])
class CourseModuleViewSet(CourseAuthoringMixin, viewsets.ModelViewSet):
    """The sections a course is divided into."""

    permission_classes = [IsAuthenticated]
    serializer_class = CourseModuleWriteSerializer

    def get_queryset(self):
        from ..models import CourseModule

        queryset = CourseModule.objects.select_related("course").prefetch_related(
            "lessons"
        )
        course_id = self.request.query_params.get("course")
        if course_id:
            queryset = queryset.filter(course_id=course_id)

        # Writing here was guarded and reading was not, which left the shape of
        # every unreleased course — its modules and their lesson titles —
        # listable by any signed-in account. A syllabus is public for a course
        # on sale and nobody else's business before that.
        user = self.request.user
        if not user.is_admin:
            queryset = queryset.filter(
                Q(course__status=ModerationStatus.PUBLISHED)
                | Q(course__author=user)
                | company_owned(user, "course__employer")
                | Q(course__enrollments__user=user)
            ).distinct()
        return queryset

    def perform_create(self, serializer):
        course = serializer.validated_data.get("course")
        if course is None:
            raise NotAllowed("A module must belong to a course.")
        self.assert_can_edit_course(course)
        if course.external_url:
            # Its lessons are on the other platform; a module here would be a
            # syllabus learners can see and never open.
            raise DomainError(
                "This course is taken on another platform and has no lessons here.",
                code="course_is_external",
            )
        serializer.save()

    def perform_update(self, serializer):
        self.assert_can_edit_course(self.get_object().course)
        target = serializer.validated_data.get("course")
        if target is not None and target.id != self.get_object().course_id:
            self.assert_can_edit_course(target)
        serializer.save()

    def perform_destroy(self, instance):
        self.assert_can_edit_course(instance.course)
        instance.delete()


@extend_schema(tags=["learning"])
class CourseMaterialViewSet(CourseAuthoringMixin, viewsets.ModelViewSet):
    """Files, links and reading lists attached to a course or a lesson.

    Reading follows the course: whoever may open the course may take its
    materials. Writing follows authorship.
    """

    permission_classes = [IsAuthenticated]
    serializer_class = CourseMaterialSerializer
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def get_queryset(self):
        from ..models import CourseMaterial

        queryset = CourseMaterial.objects.select_related("course", "lesson")
        course_id = self.request.query_params.get("course")
        if course_id:
            queryset = queryset.filter(course_id=course_id)
        lesson_id = self.request.query_params.get("lesson")
        if lesson_id:
            queryset = queryset.filter(lesson_id=lesson_id)

        # `list` and `retrieve` below already ask `can_open_course`, and those
        # checks stay. This is the same rule said a second time in the one place
        # a new action would inherit it for free: the next `@action` added to
        # this class should not have to remember.
        user = self.request.user
        if not user.is_admin:
            queryset = queryset.filter(
                Q(course__author=user)
                | company_owned(user, "course__employer")
                | Q(course__enrollments__user=user)
            ).distinct()
        return queryset

    def list(self, request, *args, **kwargs):
        # Materials are only ever asked for in the context of a course, and
        # answering "every material on the platform" would hand out other
        # companies' worksheets to anybody who asked.
        course_id = request.query_params.get("course")
        if not course_id:
            raise DomainError("Name the course.", code="validation_error")

        course = Course.objects.filter(id=course_id).first()
        if course is None:
            raise DomainError("That course was not found.", code="not_found")
        if not can_open_course(request.user, course):
            raise NotAllowed(
                "Enrol in the course to see its materials.", code="not_enrolled"
            )
        return super().list(request, *args, **kwargs)

    def retrieve(self, request, *args, **kwargs):
        material = self.get_object()
        if not can_open_course(request.user, material.course):
            raise NotAllowed(
                "Enrol in the course to see its materials.", code="not_enrolled"
            )
        return Response(self.get_serializer(material).data)

    def perform_create(self, serializer):
        course = serializer.validated_data.get("course")
        if course is None:
            raise NotAllowed("A material must belong to a course.")
        self.assert_can_edit_course(course)

        lesson = serializer.validated_data.get("lesson")
        if lesson is not None and lesson.module.course_id != course.id:
            raise DomainError(
                "That lesson is not part of this course.", code="validation_error"
            )
        serializer.save(uploaded_by=self.request.user)

    def perform_update(self, serializer):
        self.assert_can_edit_course(self.get_object().course)
        serializer.save()

    def perform_destroy(self, instance):
        self.assert_can_edit_course(instance.course)
        instance.delete()
