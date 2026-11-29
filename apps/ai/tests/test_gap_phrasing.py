"""The gap question in the words learners actually use.

"Что мне ещё требуется подучить" matched no keyword and fell through to the
briefing, which opened by saying it could not answer — a question the
platform answers better than any other, refused.
"""

import pytest

from apps.ai.chat import Intent, classify
from apps.common.enums import Role


@pytest.mark.parametrize(
    "question",
    [
        "что мне еще требуется подучить",
        "Что мне ещё подтянуть?",
        "чему мне учиться дальше",
        "что изучить для работы",
        "какие у меня слабые места",
        "Nimani o'rganishim kerak?",
        "nimani organishim kerak",
        "What should I learn next?",
        "what else to learn for this job",
    ],
)
def test_learning_questions_reach_the_gap_answer(question):
    assert classify(question, Role.STUDENT) == Intent.GAP


@pytest.mark.parametrize(
    "question, intent",
    [
        ("какие курсы есть", Intent.COURSES),
        ("что дальше", Intent.NEXT_STEP),
    ],
)
def test_neighbouring_questions_keep_their_answers(question, intent):
    assert classify(question, Role.STUDENT) == intent
