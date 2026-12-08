"""A target profession the learner writes in instead of choosing."""

import pytest

from apps.common.enums import ModerationStatus
from apps.learning.models import Course
from apps.taxonomy.models import Profession

pytestmark = pytest.mark.django_db

PROFILE = "/api/v1/me/profile/"
PATH = "/api/v1/me/career-path/"


@pytest.fixture
def accountant():
    return Profession.objects.create(
        slug="accountant-x", name_uz="Buxgalter X", name_ru="Бухгалтер Икс"
    )


def write(client, name):
    return client.patch(PROFILE, {"custom_profession": name}, format="json")


def test_a_written_profession_replaces_the_chosen_one(auth, student, accountant):
    client = auth(student)
    client.patch(PROFILE, {"target_profession": str(accountant.id)}, format="json")

    body = write(client, "  Врач   терапевт ").json()
    assert body["custom_profession"] == "Врач терапевт"
    assert body["target_profession"] is None

    target = client.get("/api/v1/me/dashboard/").json()["target_profession"]
    assert target == {"id": None, "name": "Врач терапевт"}


def test_a_name_the_catalogue_has_becomes_that_entry(auth, student, accountant):
    body = write(auth(student), "бухгалтер  икс").json()
    assert body["target_profession"] == str(accountant.id)
    assert body["custom_profession"] == ""


def test_choosing_or_clearing_drops_the_written_one(auth, student, accountant):
    client = auth(student)
    for choice in (str(accountant.id), None):
        write(client, "Врач")
        body = client.patch(PROFILE, {"target_profession": choice}, format="json").json()
        assert body["custom_profession"] == ""
        assert body["target_profession"] == choice


def test_other_profile_edits_leave_it_alone(auth, student):
    client = auth(student)
    write(client, "Врач")
    body = client.patch(PROFILE, {"city": "Buxoro"}, format="json").json()
    assert body["custom_profession"] == "Врач"


@pytest.mark.parametrize("name", ["123", "!", "я" * 121])
def test_nonsense_is_refused(auth, student, name):
    assert write(auth(student), name).status_code == 400


def test_the_path_finds_courses_by_every_word_of_the_title(auth, student):
    for slug, title, state in [
        ("sales", "Основы продаж для менеджера", ModerationStatus.PUBLISHED),
        ("projects", "Менеджер проектов", ModerationStatus.PUBLISHED),
        ("draft", "Продажи: менеджер, черновик", ModerationStatus.DRAFT),
    ]:
        Course.objects.create(slug=slug, title=title, status=state)
    client = auth(student)
    write(client, "Менеджер по продажам")

    body = client.get(PATH).json()
    assert body["profession"] == "Менеджер по продажам"
    assert [c["title"] for c in body["recommended_courses"]] == ["Основы продаж для менеджера"]
    assert body["related_vacancies"] == []


def test_a_plan_says_why_it_cannot_be_built(auth, student):
    from apps.common.exceptions import DomainError
    from apps.idp.services import create_plan_from_gap

    write(auth(student), "Врач")
    with pytest.raises(DomainError) as error:
        create_plan_from_gap(user=type(student).objects.get(pk=student.pk))
    assert error.value.code == "custom_profession_no_plan"
