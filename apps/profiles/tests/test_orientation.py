"""The orientation survey.

What has to hold: a new account is sent to it and an old one is not; every
step is stored on the server, so leaving and coming back resumes on the same
question; it cannot be finished half-answered; and the reading never decides
anything from one answer.
"""

import re
from unittest.mock import patch

import pytest
from django.core import mail

from apps.accounts.models import User
from apps.common.enums import Role
from apps.profiles import orientation
from apps.profiles.models import OrientationStatus, OrientationSurvey, StudentProfile
from apps.taxonomy.models import SkillCategory

pytestmark = pytest.mark.django_db

URL = "/api/v1/me/orientation/"
COMPLETE = "/api/v1/me/orientation/complete/"

FULL = {
    "free_day": "SOLVE",
    "idea_money": "TECH_PRODUCT",
    "hard_task": "ANALYZE",
    "satisfaction": "ANSWER",
    "interests": ["IT", "SCIENCE"],
    "year_goal": "NEW_SKILL",
    "learning_style": "PRACTICE",
}


def register_and_verify(api, email="survey.learner@example.com"):
    """The real path a person takes: register, then type the emailed code."""
    with patch("apps.accounts.email_verification.secrets.randbelow", return_value=112233):
        response = api.post(
            "/api/v1/auth/register/",
            {
                "email": email,
                "password": "TestPass12345",
                "role": "STUDENT",
                "preferred_language": "ru",
                "birth_date": "2005-01-01",
                "first_name": "Aziz",
                "last_name": "Test",
                "consents": ["TERMS", "PRIVACY", "DATA_PROCESSING"],
            },
            format="json",
        )
    assert response.status_code == 201, response.data
    api.credentials(HTTP_AUTHORIZATION=f"Bearer {response.data['access']}")
    code = re.search(r"\b[0-9]{6}\b", mail.outbox[-1].body).group()
    verified = api.post("/api/v1/auth/email/verify/", {"code": code}, format="json")
    assert verified.status_code == 200, verified.data
    return response.data["user"]


def step(api, position, **answers):
    return api.patch(URL, {"answers": answers, "position": position}, format="json")


@pytest.fixture
def learner(api):
    register_and_verify(api)
    return User.objects.get(email="survey.learner@example.com")


# ------------------------------------------------------------------ the flow


def test_new_account_is_sent_to_the_survey(api):
    user = register_and_verify(api)
    assert user["profile"]["orientation_pending"] is True
    me = api.get("/api/v1/auth/me/").data
    assert me["profile"]["orientation_pending"] is True


def test_full_scenario_saves_answers_and_stops_asking(api, learner):
    SkillCategory.objects.create(slug="technology", name_uz="Texnologiya")

    state = api.get(URL).data
    assert state["status"] == "PENDING"
    assert state["position"] == 0
    assert [q["id"] for q in state["questions"]] == orientation.ORDER
    assert state["analysis"] is None

    for index, question_id in enumerate(orientation.ORDER):
        response = step(api, index + 1, **{question_id: FULL[question_id]})
        assert response.status_code == 200, response.data

    finished = api.post(COMPLETE)
    assert finished.status_code == 200, finished.data
    assert finished.data["status"] == "COMPLETED"
    assert finished.data["analysis"]["learning_format"] == "PRACTICE"

    profile = StudentProfile.objects.get(user=learner)
    assert profile.orientation_status == OrientationStatus.COMPLETED
    assert profile.orientation["near_term_goal"] == "NEW_SKILL"
    # IT maps onto a category the taxonomy has, so the profile's own
    # interests pick it up instead of a second list being kept.
    assert list(profile.interests.values_list("slug", flat=True)) == ["technology"]

    assert api.get("/api/v1/auth/me/").data["profile"]["orientation_pending"] is False
    # And the reading is on the profile for anything that recommends.
    assert api.get("/api/v1/me/profile/").data["orientation"]["version"] == 1


def test_position_survives_a_new_session(api, learner):
    step(api, 1, free_day="CREATE")
    step(api, 2, idea_money="BUSINESS")

    # Sign out and back in: a brand-new client with a fresh token.
    from apps.accounts.authentication import issue_tokens
    from rest_framework.test import APIClient

    fresh = APIClient()
    fresh.credentials(HTTP_AUTHORIZATION=f"Bearer {issue_tokens(learner)[0]}")
    state = fresh.get(URL).data
    assert state["position"] == 2
    assert state["answers"] == {"free_day": "CREATE", "idea_money": "BUSINESS"}


def test_going_back_keeps_answers_and_allows_changing_them(api, learner):
    step(api, 1, free_day="CREATE")
    step(api, 2, idea_money="BUSINESS")
    back = step(api, 0)
    assert back.data["position"] == 0
    assert back.data["answers"]["idea_money"] == "BUSINESS"

    changed = step(api, 1, free_day="HANDS_ON")
    assert changed.data["answers"]["free_day"] == "HANDS_ON"


def test_position_cannot_jump_past_an_unanswered_question(api, learner):
    response = step(api, 6, free_day="CREATE")
    assert response.data["position"] == 1


def test_cannot_finish_half_answered(api, learner):
    step(api, 1, free_day="CREATE")
    response = api.post(COMPLETE)
    assert response.status_code == 400
    assert response.data["error"]["code"] == "orientation_incomplete"


def test_invalid_answers_are_refused(api, learner):
    assert step(api, 0, free_day="NOPE").data["error"]["code"] == "invalid_choice"
    assert step(api, 0, interests="IT").data["error"]["code"] == "expected_list"
    assert step(api, 0, interests=[]).data["error"]["code"] == "answer_required"
    assert step(api, 0, unknown="X").data["error"]["code"] == "unknown_question"


def test_finished_survey_is_closed_and_finish_is_idempotent(api, learner):
    api.patch(URL, {"answers": FULL, "position": 6}, format="json")
    assert api.post(COMPLETE).status_code == 200
    assert api.post(COMPLETE).status_code == 200
    assert step(api, 0, free_day="CREATE").status_code == 409


def test_existing_accounts_are_not_sent_to_it(django_user_model):
    """The migration marks profiles that predate the survey NOT_REQUIRED.

    Created here with that status explicitly, as the migration leaves them.
    """
    user = django_user_model.objects.create_user(
        email="old@example.com", password="Str0ng!passw0rd", role=Role.STUDENT
    )
    StudentProfile.objects.create(
        user=user, youth_id="YK-OLD-0001", orientation_status=OrientationStatus.NOT_REQUIRED
    )
    from apps.accounts.api.serializers import UserSerializer

    assert UserSerializer(user).data["profile"]["orientation_pending"] is False
    assert not OrientationSurvey.objects.filter(user=user).exists()


def test_employers_cannot_use_it(api, django_user_model):
    from apps.accounts.authentication import issue_tokens

    employer = django_user_model.objects.create_user(
        email="hr@example.com", password="Str0ng!passw0rd", role=Role.EMPLOYER,
        email_verified=True,
    )
    api.credentials(HTTP_AUTHORIZATION=f"Bearer {issue_tokens(employer)[0]}")
    assert api.get(URL).status_code == 403


# -------------------------------------------------------------- the reading


def test_exclusive_option_drops_when_topics_are_chosen():
    assert orientation.validate_answer("interests", ["UNDECIDED", "IT"]) == ["IT"]
    assert orientation.validate_answer("interests", ["UNDECIDED"]) == ["UNDECIDED"]


def test_analysis_reads_the_whole_set():
    result = orientation.analyse(FULL)
    assert result["basis"] == "SELF_REPORTED"
    assert result["thinking"]["leading"][0] == "ANALYTICAL"
    assert result["problem_solving"] == "ANALYSIS"
    assert result["motivation"]["primary"] == "UNDERSTANDING"
    areas = [row["area"] for row in result["directions"]]
    assert areas[0] in {"IT", "SCIENCE"}
    assert set(areas[:2]) == {"IT", "SCIENCE"}
    assert result["directions"][0]["strength"] == "CLEAR"


def test_one_answer_never_makes_a_direction():
    """A topic chosen in Q5 with nothing else agreeing is not a direction."""
    answers = dict(FULL, interests=["MEDICINE"])
    areas = {row["area"]: row for row in orientation.analyse(answers)["directions"]}
    assert "MEDICINE" not in areas
    for row in areas.values():
        support = [e for e in row["evidence"] if e != "thinking_style"]
        assert len(support) >= orientation.MIN_DIRECTION_SUPPORT


def test_no_percentages_anywhere():
    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                assert "percent" not in key
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, float):
            raise AssertionError("fractional score in the reading")

    walk(orientation.analyse(FULL))


def test_undecided_person_is_marked_for_exploration():
    answers = dict(FULL, interests=["UNDECIDED"], year_goal="FIND_DIRECTION", idea_money="UNSURE")
    result = orientation.analyse(answers)
    assert result["interests_undecided"] is True
    assert result["needs_exploration"] is True


def test_same_answers_same_reading():
    assert orientation.analyse(FULL) == orientation.analyse(dict(FULL))
