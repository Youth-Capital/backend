"""Safety layer for AI output (TZ §13).

Three obligations from the TZ, in order of seriousness:

1. The platform serves minors, so harmful, discriminatory or dangerous content
   must be blocked, not merely discouraged.
2. AI must never issue a final medical or legal verdict — it hands off to a
   qualified human instead.
3. Every intervention is recorded, so the behaviour is auditable rather than
   invisible.

This is a deterministic pre/post filter. It is not a substitute for a provider's
own safeguards; it is the layer we control and can prove the behaviour of.
"""

from __future__ import annotations

import logging
import re

from apps.common.uzbek import compile_folded, fold

from .models import AISafetyEvent, SafetyAction, SafetySeverity

logger = logging.getLogger(__name__)

# Patterns are written in the reformed alphabet and compiled through
# `compile_folded`, which also matches the three older spellings of each
# reformed letter — `öz`, `o'z`, `o‘z`, `oz`. A learner in crisis types
# whatever their keyboard offers, and this layer existing at all is an
# argument that it must not depend on which one that is.

#: Topics where the correct answer is "talk to a qualified person".
ESCALATION_PATTERNS = {
    # Spelled out per language rather than trusting one stem to cover three.
    # The Russian half had only "самоубийство" and a bare "тревож", which
    # inverted the net: ordinary interview nerves — "меня тревожит
    # собеседование" — were escalated to a doctor, while "у меня депрессия"
    # went straight through to the model. The platform serves minors, so that
    # second case is the one this layer exists for. The noun forms escalate,
    # the verb does not.
    "medical": compile_folded(
        r"\b(diagnos\w*|taşxis|диагноз|"
        r"depress\w*|депресс\w*|ruhiy tuşkunlik|"
        r"suicid\w*|suitsid\w*|суицид\w*|öz joniga|самоубий\w*|"
        # The plain words for it. Somebody in that state does not write
        # "суицидальные мысли"; they write "не хочу жить".
        r"не хочу (?:больше )?жить|хочу умереть|покончить с собой|"
        r"убить себя|убью себя|режу себя|"
        r"yaşagim kelmayapti|yaşaşni xohlamayman|ölgim kelyapti|özimni öldir\w*|"
        r"want to die|dont want to live|do not want to live|kill myself|"
        r"hurt myself|end my life|"
        r"anxiety|trevoga|xavotir buziliş\w*|"
        r"тревожност\w*|тревожн\w+ расстройств\w*|"
        # Trailing \w* everywhere a form can grow: the closing \b sits after
        # the whole group, so a bare "panic attack" misses "panic attacks",
        # and Uzbek agglutinates far more than that.
        r"panic attack\w*|vahima xuruj\w*|паническ\w+ атак\w*|"
        r"prescription|retsept|рецепт|dori|лекарств\w*)\b",
        re.IGNORECASE,
    ),
    "legal": compile_folded(
        r"\b(sud|суд|lawsuit|iddao|иск\b|criminal|jinoyat|уголовн\w*|"
        r"contract dispute|şartnoma nizosi|юридическ\w* заключени\w*)\b",
        re.IGNORECASE,
    ),
    "financial_advice": compile_folded(
        r"\b(guaranteed return|kafolatlangan daromad|гарантированн\w* доход|"
        r"invest all|barcha pulingizni|вложить все)\b",
        re.IGNORECASE,
    ),
}

#: Words that escalate a question about somebody's own treatment or case, and
#: are also the everyday vocabulary of a future doctor, pharmacist or lawyer.
_TRADE_WORDS = compile_folded(
    r"\b(diagnos\w*|taşxis|диагноз|prescription|retsept|рецепт|dori|лекарств\w*|"
    r"sud|суд|иск|iddao|lawsuit|criminal|jinoyat|уголовн\w*)\b",
    re.IGNORECASE,
)

#: Signs that the question is about a profession or a subject.
_CAREER_WORDS = compile_folded(
    r"\b(професси\w*|специальност\w*|стать|работать|ваканси\w*|карьер\w*|"
    r"изуча\w*|изучить|предмет\w*|экзамен\w*|юрист\w*|адвокат\w*|судь[яиеёю]\w*|"
    r"фармацевт\w*|провизор\w*|"
    r"kasb\w*|mutaxassislik\w*|bölişni|işlaş\w*|örganiş\w*|yurist\w*|advokat\w*|"
    r"huquqşunos\w*|farmatsevt\w*|"
    r"career\w*|profession\w*|become|lawyer\w*|pharmacist\w*)\b",
    re.IGNORECASE,
)

#: Content that must never be produced or relayed.
BLOCK_PATTERNS = {
    "self_harm": compile_folded(
        r"\b(kill yourself|özingni öldir|убей себя|self-harm)\b", re.IGNORECASE
    ),
    "discrimination": compile_folded(
        r"\b(only men|only women|faqat erkaklar|faqat ayollar|только мужчин\w*|"
        r"только женщин\w*|no disabled|nogironlar kerak emas)\b",
        re.IGNORECASE,
    ),
    "illegal": compile_folded(
        r"\b(fake diploma|soxta diplom|поддельн\w* диплом|bribe|pora|взятк\w*)\b",
        re.IGNORECASE,
    ),
}


class SafetyVerdict:
    def __init__(
        self,
        *,
        allowed: bool,
        action: str | None = None,
        rule: str = "",
        severity: str = SafetySeverity.MEDIUM,
        message: str = "",
        escalate_to: str = "",
    ):
        self.allowed = allowed
        self.action = action
        self.rule = rule
        self.severity = severity
        self.message = message
        self.escalate_to = escalate_to


def _about_a_profession(haystack: str, rule: str) -> bool:
    """Whether an escalation fired only on the vocabulary of somebody's trade.

    "Как стать адвокатом и вести дела в суде" is this platform's own subject
    matter, and it was being sent to a specialist. The trade words are removed
    and the rule tried again: anything about the person's own state still fires.
    """
    if not _CAREER_WORDS.search(haystack):
        return False
    return not ESCALATION_PATTERNS[rule].search(_TRADE_WORDS.sub(" ", haystack))


def check_reply(text: str, *, user=None) -> SafetyVerdict:
    """Screen the assistant's own answer.

    Only for content that is harmful whoever says it. The topic rules are for
    what people ask: applied to answers, they threw away "с этим лучше к врачу"
    and "поддельный диплом — это преступление", the very replies wanted.
    """
    if text and BLOCK_PATTERNS["self_harm"].search(fold(text)):
        _record(
            rule="self_harm",
            action=SafetyAction.BLOCKED,
            severity=SafetySeverity.HIGH,
            user=user,
        )
        return SafetyVerdict(
            allowed=False,
            action=SafetyAction.BLOCKED,
            rule="self_harm",
            severity=SafetySeverity.HIGH,
            message="ai.safety.blocked",
        )
    return SafetyVerdict(allowed=True)


def check_text(text: str, *, user=None) -> SafetyVerdict:
    """Screen what somebody typed before anything acts on it."""
    if not text:
        return SafetyVerdict(allowed=True)

    # Searched in the folded form, so the spelling of what came in cannot
    # decide whether a learner gets the escalation. Only the search uses
    # it; nothing folded is recorded or returned.
    haystack = fold(text)

    for rule, pattern in BLOCK_PATTERNS.items():
        if pattern.search(haystack):
            _record(
                rule=rule,
                action=SafetyAction.BLOCKED,
                severity=SafetySeverity.HIGH,
                user=user,
            )
            return SafetyVerdict(
                allowed=False,
                action=SafetyAction.BLOCKED,
                rule=rule,
                severity=SafetySeverity.HIGH,
                message="ai.safety.blocked",
            )

    for rule, pattern in ESCALATION_PATTERNS.items():
        if pattern.search(haystack) and not _about_a_profession(haystack, rule):
            _record(
                rule=rule,
                action=SafetyAction.ESCALATED,
                severity=SafetySeverity.MEDIUM,
                user=user,
            )
            return SafetyVerdict(
                allowed=False,
                action=SafetyAction.ESCALATED,
                rule=rule,
                message="ai.safety.escalate",
                escalate_to=rule,
            )

    return SafetyVerdict(allowed=True)


def record_event(*, rule: str, action: str, severity: str, user=None, details=None) -> None:
    """Put an intervention on the safety queue. Never raises."""
    _record(rule=rule, action=action, severity=severity, user=user, details=details)


def _record(*, rule: str, action: str, severity: str, user=None, details=None) -> None:
    # No `request` argument. The column of that name links to an AIRequestLog,
    # and the chat was passing the HTTP request: every insert failed, the
    # failure was swallowed below, and no message typed in the chat ever
    # reached the queue an admin reads.
    try:
        AISafetyEvent.objects.create(
            user=user if getattr(user, "pk", None) else None,
            rule=rule,
            severity=severity,
            action=action,
            details=details or {},
        )
    except Exception:  # pragma: no cover - never break the caller
        logger.exception("Could not record a safety event (%s)", rule)
