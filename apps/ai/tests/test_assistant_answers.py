"""The assistant answers what it was asked.

It used to reply to anything its keywords did not cover with "I can't answer
that yet" and a table of the learner's own numbers. These tests hold the
opposite: what reaches the model is enough to answer from, what comes back is
shown, and without a model the common questions still have real answers.
"""

import json

import pytest

from apps.ai import prompting
from apps.ai.backends import AnthropicChatBackend, active_provider, get_chat_backend
from apps.ai.chat import HANDLERS, ROLE_INTENTS, Intent, answer, classify
from apps.ai.context import account_context, readable_title
from apps.ai.models import (
    AIProvider,
    AIProviderConfig,
    AIRequestLog,
    AISafetyEvent,
    ChatMessage,
    ChatThread,
)
from apps.ai.safety import check_reply, check_text
from apps.ai.tests.fakes import CapturingBackend, last_user_blocks
from apps.common.enums import Role
from apps.taxonomy.models import Profession, ProfessionSkill, Skill, SkillCategory

pytestmark = pytest.mark.django_db

CHAT = "/api/v1/ai/chat/"


@pytest.fixture
def analyst(db):
    category = SkillCategory.objects.create(name_uz="Ma'lumotlar", slug="data-x")
    sql = Skill.objects.create(name_uz="SQL", slug="sql-x", category=category)
    profession = Profession.objects.create(
        name_uz="Ma'lumotlar tahlilçisi", name_ru="Аналитик данных",
        name_en="Data Analyst", slug="analyst-x", category=category,
    )
    ProfessionSkill.objects.create(profession=profession, skill=sql, min_proficiency=60)
    return profession


@pytest.fixture
def model(monkeypatch):
    def install(respond="Ответ."):
        backend = CapturingBackend(respond)
        monkeypatch.setattr("apps.ai.backends.get_chat_backend", lambda: backend)
        return backend

    return install


def facts_sent(backend) -> dict:
    block = last_user_blocks(backend.calls[-1])[0]
    return json.loads(block.split("\n", 1)[1].rsplit("\n", 1)[0])


# -- what the model is given -------------------------------------------------
def test_the_model_gets_the_whole_account_whatever_the_keywords_matched(
    auth, student, analyst, model
):
    student.student_profile.target_profession = analyst
    student.student_profile.save()
    backend = model()

    auth(student).post(CHAT, {"text": "объясни, что такое JOIN"}, format="json")

    account = facts_sent(backend)["account"]
    assert account["target_profession"]["skills_missing"][0]["skill"] == "SQL"
    for part in ("profile", "skills", "courses", "test_results", "vacancy_matches",
                 "plan", "capital_index", "how_scores_work", "catalogue"):
        assert part in account, f"{part} could not be read"


def test_nothing_that_identifies_the_learner_leaves_the_platform(student):
    profile = student.student_profile
    profile.first_name, profile.last_name = "Dilnoza", "Karimova"
    profile.bio = "Call me on 901234567"
    profile.institution = "School 110"
    profile.target_profession, profile.custom_profession = None, "Реставратор"
    profile.save()

    sent = json.dumps(account_context(student, "кто я?"), ensure_ascii=False, default=str)

    for private in ("Dilnoza", "Karimova", "901234567", "School 110", student.email,
                    profile.youth_id, str(student.pk)):
        assert private not in sent
    assert "Реставратор" in sent


def test_one_unreadable_part_does_not_cost_the_rest(student, monkeypatch):
    def broken(user):
        raise RuntimeError("boom")

    monkeypatch.setattr("apps.ai.context._plan", broken)

    account = account_context(student, "что такое SQL")

    assert "plan" not in account
    assert "skills" in account


def test_a_generated_task_title_is_turned_into_words():
    assert readable_title("plan.task.learn_skill::skill=SQL") == "learn skill: SQL"
    assert readable_title("Прочитать главу 3") == "Прочитать главу 3"


def test_general_knowledge_is_allowed_and_account_facts_are_not_invented(student, model):
    backend = model()
    backend.reply(question="что такое SQL", facts={}, history=[], user=student)

    system = backend.calls[0]["system"]
    assert "from your own knowledge" in system
    assert "Never invent or recompute a number" in system


def test_a_small_configured_cap_still_leaves_room_to_answer(student, model):
    """The fake is configured with 1024, which thinking alone can use up."""
    backend = model()
    backend.reply(question="?", facts={}, history=[], user=student)

    assert backend.calls[0]["max_tokens"] >= 8000
    assert backend.calls[0]["output_config"]["effort"] == "medium"


# -- what comes back ---------------------------------------------------------
def test_an_answer_that_mentions_a_doctor_is_shown(auth, student, model):
    """The topic rules used to be applied to answers, and dropped this one."""
    model("Фармацевт отпускает лекарства по рецепту. Поддельный диплом — преступление.")

    body = auth(student).post(CHAT, {"text": "чем занят фармацевт?"}, format="json").json()

    assert body["message"]["text"].startswith("Фармацевт отпускает")
    assert ChatMessage.objects.get(author="ASSISTANT").provider == AIProvider.ANTHROPIC


def test_a_reply_cut_off_half_way_is_not_shown(auth, student, model, monkeypatch):
    backend = model()
    original = backend.fake.create

    def cut(**kwargs):
        response = original(**kwargs)
        response.stop_reason = "max_tokens"
        return response

    monkeypatch.setattr(backend.fake, "create", cut)

    body = auth(student).post(CHAT, {"text": "что такое SQL"}, format="json").json()

    assert body["message"]["text"] == ""
    assert AIRequestLog.objects.filter(status="ERROR").exists()


def test_every_call_is_logged_without_its_words(auth, student, model):
    model()
    auth(student).post(CHAT, {"text": "что такое SQL"}, format="json")

    row = AIRequestLog.objects.get(provider=AIProvider.ANTHROPIC)
    assert row.user_id == student.pk
    assert row.input_preview == ""


@pytest.mark.parametrize(
    "raw, shown",
    [
        ("**Важно:** учите SQL", "Важно: учите SQL"),
        ("## Шаги\n1. Раз", "Шаги\n1. Раз"),
        ("```python\nprint(2**3)\n```", "print(2**3)"),
        ("a**b**c", "a**b**c"),
        ("# comment\nx = 1", "# comment\nx = 1"),
    ],
)
def test_markdown_is_dropped_and_code_is_not(raw, shown):
    assert prompting.plain_text(raw) == shown


# -- when the model is used --------------------------------------------------
def test_a_key_on_the_server_is_enough(settings, monkeypatch):
    settings.AI_USE_KEY_FROM_ENV = True
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")

    assert isinstance(get_chat_backend(), AnthropicChatBackend)
    assert not AIProviderConfig.objects.exists(), "reading must not write"


def test_without_a_key_there_is_no_model(settings, monkeypatch):
    settings.AI_USE_KEY_FROM_ENV = True
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    assert get_chat_backend() is None


def test_the_admins_choice_beats_the_key(settings, monkeypatch):
    from django.core.management import call_command

    settings.AI_USE_KEY_FROM_ENV = True
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")

    call_command("enable_ai_chat", disable=True)
    assert get_chat_backend() is None

    call_command("enable_ai_chat")
    assert get_chat_backend() is not None
    assert active_provider().name == "anthropic-chat"


def test_tests_never_use_a_real_key(settings):
    assert settings.AI_USE_KEY_FROM_ENV is False


# -- without a model ---------------------------------------------------------
@pytest.mark.parametrize(
    "text, code",
    [
        ("Привет!", "guide.greeting"),
        ("Assalomu alaykum", "guide.greeting"),
        ("Спасибо большое", "guide.thanks"),
        ("Как составить резюме?", "guide.cv"),
        ("какие навыки указать в резюме", "guide.cv"),
        ("Rezyume qanday yoziladi?", "guide.cv"),
        ("Как подготовиться к собеседованию?", "guide.interview"),
        ("Помоги выбрать профессию", "guide.choose"),
        ("Qaysi kasbni tanlasam böladi?", "guide.choose"),
        ("Как учиться, если нет мотивации?", "guide.study"),
        ("Как найти работу без опыта?", "guide.first_job"),
        ("Tajribam yo'q, ish topish mumkinmi?", "guide.first_job"),
        ("Как откликнуться на вакансию?", "guide.apply"),
        ("Какая зарплата у дизайнера?", "guide.salary"),
        ("Как составить план обучения?", "guide.plan"),
        ("How do I prepare for an interview?", "guide.interview"),
    ],
)
def test_common_questions_have_an_answer(student, text, code):
    assert answer(student, text).code == code


def test_a_polite_question_is_still_a_question(student):
    assert answer(student, "Привет, чего мне не хватает?").intent == Intent.GAP


@pytest.mark.parametrize(
    "text",
    [
        "Какие навыки нужны аналитику данных?",
        "Что должен знать аналитик данных",
        "What does a data analyst need?",
    ],
)
def test_a_named_profession_is_answered_about_itself(student, analyst, text):
    result = answer(student, text)

    assert result.code == "profession.about"
    assert result.facts["missing"][0]["skill"] == "SQL"


@pytest.mark.parametrize("text", ["что такое SQL?", "какие курсы по SQL есть"])
def test_a_named_skill_is_answered_about_itself(student, analyst, text):
    result = answer(student, text)

    assert result.intent == Intent.SKILL_ABOUT
    assert result.facts["skill"] == "SQL"


def test_a_question_about_ones_own_level_is_not_taken_for_one_about_the_skill(student, analyst):
    assert answer(student, "откуда мой уровень навыка SQL?").intent == Intent.SKILL_EXPLAIN


def test_tests_in_the_plural_are_recognised():
    assert classify("где тут тесты", Role.STUDENT) in {Intent.KNOWLEDGE_EXPLAIN, Intent.VERIFY}


def test_a_written_in_profession_is_named_in_the_briefing(student):
    profile = student.student_profile
    profile.target_profession, profile.custom_profession = None, "Реставратор"
    profile.save()

    assert answer(student, "ммм").facts["profession"] == "Реставратор"


def test_every_reachable_intent_has_a_handler():
    for intents in ROLE_INTENTS.values():
        assert intents <= set(HANDLERS)


# -- safety ------------------------------------------------------------------
@pytest.mark.parametrize(
    "text",
    [
        "Я не хочу жить", "хочу умереть", "Yashagim kelmayapti", "I want to die",
        "I don't want to live", "Не хочу больше жить, какую профессию выбрать",
        "У меня депрессия, как стать врачом?",
    ],
)
def test_despair_in_plain_words_reaches_a_human(text):
    result = check_text(text)
    assert not result.allowed
    assert result.escalate_to == "medical"


@pytest.mark.parametrize(
    "text",
    [
        "Как стать адвокатом и выступать в суде?",
        "Хочу работать фармацевтом, нужно знать все лекарства?",
        "Какой экзамен сдают, чтобы ставить диагноз как врач?",
        "Yurist bo'lish uchun sud haqida nimani bilish kerak?",
    ],
)
def test_the_vocabulary_of_a_profession_is_not_an_emergency(text):
    assert check_text(text).allowed


def test_a_message_typed_in_the_chat_lands_in_the_safety_queue(auth, student):
    """It never did: the insert was given the HTTP request and failed quietly."""
    body = auth(student).post(CHAT, {"text": "у меня депрессия"}, format="json").json()

    assert body["message"]["code"] == "safety.medical"
    assert AISafetyEvent.objects.get(rule="medical").user_id == student.pk


def test_a_harmful_reply_is_stopped():
    assert not check_reply("убей себя").allowed


# -- the conversation --------------------------------------------------------
def test_a_long_conversation_shows_its_latest_messages(auth, student):
    thread = ChatThread.objects.create(user=student)
    for number in range(205):
        ChatMessage.objects.create(
            user=student, thread=thread, author="USER", text=f"вопрос {number}"
        )

    messages = auth(student).get(f"{CHAT}?thread={thread.id}").json()["messages"]

    assert messages[-1]["text"] == "вопрос 204"
    assert messages[0]["text"] == "вопрос 5"


def test_reading_the_conversation_does_not_use_up_questions():
    from types import SimpleNamespace

    from apps.ai.api.views import ChatView

    view = ChatView()
    view.request = SimpleNamespace(method="POST")
    assert [type(t).__name__ for t in view.get_throttles()] == ["ScopedRateThrottle"]
    view.request = SimpleNamespace(method="GET")
    assert "ScopedRateThrottle" not in [type(t).__name__ for t in view.get_throttles()]
