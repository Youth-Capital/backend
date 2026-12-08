"""The sign-up intake, Onboarding Intake Spec v2.

Every path is five questions, the answers reach the profile as claims, and the
three options it ends on come from what was picked and nothing else.
"""

import pytest
from django.core.management import call_command

from apps.ai.intake import BY_ID, PATH_LENGTH, QUESTIONS, validate_answer
from apps.ai.intake_result import TASK_PROFESSIONS, build_options
from apps.ai.intake_service import (
    answer_for_jobs,
    complete,
    describe,
    describe_for_jobs,
    get_or_start,
    intake_object,
    skip,
    submit,
)
from apps.ai.models import IntakeSession, IntakeStatus
from apps.common.enums import EvidenceSource, Role
from apps.profiles.models import SkillEvidence, StudentProfile
from apps.taxonomy.models import Profession

pytestmark = pytest.mark.django_db

SPEAKS = {"uz": "fluent", "ru": "conversational", "en": "basic"}
STATUS = {"status": "university", "study_year": "2"}

#: One full set of answers per goal, in the order they are asked.
PATHS = {
    "language": {
        "status": STATUS,
        "primary_goal": {"primary_goal": "language"},
        "target_language": {"target_language": "en", "target_language_level": "basic"},
        "language_purpose": {"language_purpose": "certificate"},
        "hours_per_week": {"hours_per_week": "3_7"},
    },
    "skill": {
        "status": STATUS,
        "primary_goal": {"primary_goal": "skill"},
        "skill_area": {"skill_area": "design"},
        "skill_start_level": {"skill_start_level": "zero"},
        "hours_per_week": {"hours_per_week": "8_15"},
    },
    "job": {
        "status": STATUS,
        "primary_goal": {"primary_goal": "job"},
        "tasks": {"task_preferences": ["support", "sales"]},
        "languages": {"languages": SPEAKS},
        "workplace": {"city": "TAS", "work_types": ["part_time"]},
    },
    "explore": {
        "status": STATUS,
        "primary_goal": {"primary_goal": "explore"},
        "tasks": {"task_preferences": ["numbers"]},
        "languages": {"languages": SPEAKS},
        "hours_per_week": {"hours_per_week": "lt3"},
    },
}


@pytest.fixture
def catalogue(settings):
    """The catalogue that ships, not a convenient one."""
    call_command("seed_taxonomy", verbosity=0)
    call_command("import_external_vacancies", verbosity=0)
    for provider in ("coursera", "pilot"):
        path = settings.BASE_DIR / "apps/learning/catalogues" / f"{provider}.json"
        call_command(
            "import_courses",
            provider=provider,
            file=str(path),
            create_provider=True,
            publish=True,
            verbosity=0,
        )


@pytest.fixture
def student(django_user_model):
    user = django_user_model.objects.create_user(
        email="new@example.com", password="Str0ng!passw0rd", role=Role.STUDENT
    )
    StudentProfile.objects.create(user=user, youth_id="YK-TEST-0001")
    return user


def walk(user, goal, **changes):
    """Answer the way a client does: whatever is asked next, until nothing is."""
    session = get_or_start(user)
    asked = []
    while (question := describe(session)["question"]) is not None:
        assert len(asked) < PATH_LENGTH, f"a sixth question: {question}"
        asked.append(question)
        submit(session, question, (PATHS[goal] | changes)[question])
    return session, asked


def finish(user, goal, **changes):
    session, _ = walk(user, goal, **changes)
    complete(session, build_options(user)[0]["id"])
    user.student_profile.refresh_from_db()
    return user.student_profile


# -- the paths ---------------------------------------------------------------
@pytest.mark.parametrize("goal", PATHS)
def test_every_path_is_five_questions_and_three_options(student, catalogue, goal):
    session, asked = walk(student, goal)
    state = describe(session)

    assert asked == list(PATHS[goal])
    assert (state["answered"], state["total"]) == (5, 5)
    assert len(state["result"]) == 3
    assert all(option["reasons"] for option in state["result"])

    complete(session, state["result"][1]["id"])
    student.student_profile.refresh_from_db()
    assert student.student_profile.intake["pick"]["id"] == state["result"][1]["id"]
    assert student.student_profile.onboarding_completed_at is not None


def test_only_the_first_two_questions_are_required():
    assert [q.id for q in QUESTIONS if q.required] == ["status", "primary_goal"]


def test_skipping_all_that_can_be_skipped_still_ends_somewhere(student, catalogue):
    for goal in PATHS:
        session = get_or_start(student)
        submit(session, "status", {"status": "school"})
        submit(session, "primary_goal", {"primary_goal": goal})
        while question := describe(session)["question"]:
            skip(session, question)
        assert len(describe(session)["result"]) == 3, goal


def test_required_questions_cannot_be_skipped(student):
    session = get_or_start(student)
    with pytest.raises(ValueError, match="question_required"):
        skip(session, "status")


def test_changing_the_goal_keeps_answers_and_asks_only_what_is_new(student, catalogue):
    session, _ = walk(student, "explore")
    submit(session, "primary_goal", {"primary_goal": "job"})

    assert describe(session)["question"] == "workplace"
    assert session.answers["tasks"] == PATHS["explore"]["tasks"]
    assert session.answers["hours_per_week"] == PATHS["explore"]["hours_per_week"]


def test_a_role_named_for_a_job_is_asked_again_when_exploring(student, catalogue):
    """ "I already know what I want" does not exist on the explore path."""
    role = str(Profession.objects.get(slug="teacher").id)
    session, _ = walk(student, "job", tasks={"target_role": role})
    submit(session, "primary_goal", {"primary_goal": "explore"})

    assert describe(session)["question"] == "tasks"


def test_a_question_from_another_branch_is_refused(student):
    session = get_or_start(student)
    submit(session, "status", {"status": "school"})
    submit(session, "primary_goal", {"primary_goal": "skill"})
    with pytest.raises(ValueError, match="question_not_applicable"):
        submit(session, "workplace", PATHS["job"]["workplace"])


# -- answers -----------------------------------------------------------------
@pytest.mark.parametrize(
    ("question", "value", "code"),
    [
        ("status", "school", "expected_object"),
        ("status", {}, "answer_required"),
        ("status", {"status": "astronaut"}, "invalid_choice"),
        ("status", {"status": "university"}, "answer_required"),
        ("target_language", {"target_language": "en"}, "answer_required"),
        (
            "target_language",
            {"target_language": "other", "target_language_level": "none"},
            "answer_required",
        ),
        ("tasks", {"task_preferences": "sales"}, "expected_list"),
        (
            "tasks",
            {"task_preferences": ["sales", "smm", "it", "design"]},
            "too_many_choices",
        ),
        ("languages", {"languages": {"uz": "fluent"}}, "answer_required"),
        ("languages", {"languages": SPEAKS | {"en": "C9"}}, "invalid_choice"),
        ("languages", {"languages": SPEAKS | {"xx": "basic"}}, "invalid_choice"),
        ("workplace", {"city": "SAM", "work_types": ["remote"]}, "answer_required"),
    ],
)
def test_bad_answers_are_refused(question, value, code):
    with pytest.raises(ValueError, match=code):
        validate_answer(BY_ID[question], value, goal="job")


def test_hidden_fields_are_not_stored():
    assert validate_answer(
        BY_ID["status"], {"status": "school", "study_year": "2"}
    ) == {"status": "school"}
    # Nobody in Tashkent is asked whether they can travel there.
    assert "can_commute_tashkent" not in validate_answer(
        BY_ID["workplace"],
        {"city": "TAS", "can_commute_tashkent": "no", "work_types": ["remote"]},
        goal="job",
    )


@pytest.mark.parametrize("role", ["not-a-uuid", "00000000-0000-0000-0000-000000000000"])
def test_an_unknown_profession_is_refused(student, role):
    session = get_or_start(student)
    submit(session, "status", {"status": "school"})
    submit(session, "primary_goal", {"primary_goal": "job"})
    with pytest.raises(ValueError, match="invalid_choice"):
        submit(session, "tasks", {"target_role": role})


# -- the result --------------------------------------------------------------
def test_professions_come_only_from_the_picked_tasks(student, catalogue):
    """Picking sales must never be answered with UX design."""
    allowed = set(TASK_PROFESSIONS["sales"]) | set(TASK_PROFESSIONS["support"])
    session, _ = walk(student, "job")
    result = describe(session)["result"]
    slugs = [Profession.objects.get(id=option["id"]).slug for option in result]

    assert set(slugs) <= allowed
    assert set(slugs[:2]) == {"sales-manager", "customer-support-specialist"}


def test_every_task_card_leads_to_three_seeded_professions(catalogue):
    known = set(Profession.objects.values_list("slug", flat=True))
    for task, slugs in TASK_PROFESSIONS.items():
        assert len(set(slugs) & known) == 3, task


def test_a_named_profession_comes_first(student, catalogue):
    role = Profession.objects.get(slug="teacher")
    session, _ = walk(student, "job", tasks={"target_role": str(role.id)})
    first = describe(session)["result"][0]

    assert first["id"] == str(role.id)
    assert first["reasons"][0] == {"code": "your_choice"}


@pytest.mark.parametrize("language", ["en", "ru", "ko", "de", "tr", "other"])
def test_every_language_has_three_courses(student, catalogue, language):
    answer = {
        "target_language": language,
        "target_language_other": "Esperanto",
        "target_language_level": "none",
    }
    session, _ = walk(student, "language", target_language=answer)
    assert len(describe(session)["result"]) == 3


@pytest.mark.parametrize(
    "area",
    [
        "office_tools",
        "programming",
        "design",
        "marketing_smm",
        "finance_accounting",
        "sales_communication",
        "other",
    ],
)
def test_every_skill_area_has_three_courses(student, catalogue, area):
    answer = {"skill_area": area, "skill_area_other": "Robot"}
    session, _ = walk(student, "skill", skill_area=answer)
    assert len(describe(session)["result"]) == 3


def test_an_option_has_to_be_picked_and_has_to_be_offered(student, catalogue):
    session, _ = walk(student, "job")
    with pytest.raises(ValueError, match="pick_required"):
        complete(session)
    with pytest.raises(ValueError, match="invalid_choice"):
        complete(session, str(Profession.objects.get(slug="accountant").id))
    assert student.student_profile.onboarding_completed_at is None


def test_an_unfinished_intake_cannot_be_completed(student):
    with pytest.raises(ValueError, match="interview_incomplete"):
        complete(get_or_start(student), "anything")


def test_an_empty_catalogue_does_not_lock_anybody_out(student):
    session, _ = walk(student, "skill")
    complete(session)
    student.student_profile.refresh_from_db()
    assert student.student_profile.onboarding_completed_at is not None


# -- the profile -------------------------------------------------------------
def test_a_job_seekers_answers_reach_the_profile(student, catalogue):
    profile = finish(student, "job")

    assert profile.education_status == "UNIVERSITY"
    assert profile.study_year == 2
    assert profile.employment_status == "LOOKING"
    assert profile.goals == ["FIND_JOB"]
    assert profile.region.code == "TAS"
    assert str(profile.target_profession_id) == profile.intake["pick"]["id"]

    sent = intake_object(profile)
    assert sent["status"] == "university"
    assert sent["languages"] == SPEAKS
    assert sent["task_preferences"] == ["support", "sales"]
    assert sent["work_types"] == ["part_time"]
    assert sent["intake_version"] == "v2"
    assert sent["intake_seconds"] is not None
    assert sent["intake_completed_at"]


def test_languages_are_claims_not_proof(student, catalogue):
    finish(student, "job")
    evidence = SkillEvidence.objects.filter(user_skill__user=student)

    assert evidence.count() == 3
    assert {row.source for row in evidence} == {EvidenceSource.SELF}


def test_a_more_precise_level_already_on_the_profile_survives(student, catalogue):
    profile = student.student_profile
    profile.languages = [{"code": "ru", "level": "B2"}, {"code": "tr", "level": "A1"}]
    profile.save()

    profile = finish(student, "job", languages={"languages": SPEAKS})
    levels = {entry["code"]: entry["level"] for entry in profile.languages}

    assert levels["ru"] == "B2"
    assert levels["tr"] == "A1"


def test_a_second_intake_changes_the_goal_and_not_the_first_date(student, catalogue):
    first = finish(student, "job").onboarding_completed_at
    session = get_or_start(student)
    assert session.answers["tasks"] == PATHS["job"]["tasks"]

    submit(session, "primary_goal", {"primary_goal": "language"})
    student.student_profile.refresh_from_db()
    for question in ("target_language", "language_purpose", "hours_per_week"):
        submit(session, question, PATHS["language"][question])
    complete(session, build_options(student)[0]["id"])
    profile = StudentProfile.objects.get(user=student)

    assert profile.onboarding_completed_at == first
    assert profile.intake["pick"]["kind"] == "course"
    # Learned on the job path, still true.
    assert profile.intake["work_types"] == ["part_time"]


# -- never re-ask ------------------------------------------------------------
def test_an_old_half_finished_interview_is_carried_over(student):
    session = IntakeSession.objects.create(
        user=student,
        version="",
        answers={
            "about": "Salom",
            "education_status": "SCHOOL",
            "goals": ["FIND_JOB"],
            "languages": [{"code": "en", "level": "B2"}],
        },
    )
    carried = get_or_start(student)

    assert carried.id == session.id
    assert carried.version == "v2"
    assert describe(carried)["question"] == "tasks"
    assert carried.answers["languages"]["languages"] == {
        "uz": "none",
        "ru": "none",
        "en": "conversational",
    }


def test_an_ambiguous_old_goal_is_asked_again(student):
    IntakeSession.objects.create(
        user=student,
        version="",
        answers={"education_status": "SCHOOL", "goals": ["FIND_JOB", "LEARN_NEW"]},
    )
    assert describe(get_or_start(student))["question"] == "primary_goal"


def test_jobs_ask_a_language_learner_what_sign_up_did_not(student, catalogue):
    profile = finish(student, "language")
    pending = describe_for_jobs(profile)

    assert [q["id"] for q in pending["questions"]] == ["languages", "workplace"]
    # English was answered at sign-up, so its row arrives filled in.
    assert pending["answers"]["languages"] == {"languages": {"en": "basic"}}

    answer_for_jobs(student, "languages", {"languages": SPEAKS})
    answer_for_jobs(
        student,
        "workplace",
        {"city": "SAM", "can_commute_tashkent": "no", "work_types": ["remote"]},
    )
    profile = StudentProfile.objects.get(user=student)
    assert describe_for_jobs(profile)["questions"] == []
    assert profile.intake["primary_goal"] == "language"


def test_jobs_ask_a_job_seeker_nothing(student, catalogue):
    assert describe_for_jobs(finish(student, "job"))["questions"] == []


# -- the log -----------------------------------------------------------------
def test_where_people_stop_is_logged(student):
    session = get_or_start(student)
    describe(session)
    submit(session, "status", {"status": "school"})
    describe(session)
    session.refresh_from_db()

    assert {"shown", "answered"} <= set(session.timings["status"])
    assert "answered" not in session.timings["primary_goal"]
    assert session.seconds is None


# -- over HTTP ---------------------------------------------------------------
def test_the_api_walks_the_whole_thing(api, student, catalogue):
    api.force_authenticate(user=student)
    url = "/api/v1/ai/intake/"
    body = api.get(url).json()
    assert [q["id"] for q in body["path"]] == ["status", "primary_goal"]

    while body["question"]:
        body = api.post(
            url,
            {
                "action": "answer",
                "question": body["question"],
                "value": PATHS["job"][body["question"]],
            },
            format="json",
        ).json()
    pick = body["result"][0]
    body = api.post(url, {"action": "complete", "pick": pick["id"]}, format="json").json()
    assert body["status"] == IntakeStatus.COMPLETED

    api.force_authenticate(user=type(student).objects.get(pk=student.pk))
    dashboard = api.get("/api/v1/me/dashboard/").json()
    assert dashboard["goal"] == "job"
    assert dashboard["path"]["title"] == pick["title"]
    assert dashboard["openings"]
    assert api.get("/api/v1/me/match-scores/").json() == {"ready": False}


def test_a_bad_answer_is_a_400_with_a_code(api, student):
    api.force_authenticate(user=student)
    response = api.post(
        "/api/v1/ai/intake/",
        {"action": "answer", "question": "status", "value": {"status": "x"}},
        format="json",
    )
    assert response.status_code == 400
    assert "invalid_choice" in response.content.decode()
