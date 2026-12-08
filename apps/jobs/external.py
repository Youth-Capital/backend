"""Where an external vacancy may point, and what is stored when it does.

A student is sent to this address from a page carrying the platform's name, so
the address is not free text. Only the hosts in
`settings.EXTERNAL_VACANCY_PLATFORMS` are accepted, and what gets stored is
rebuilt from the parsed URL — scheme, host, path, and for the one board that
needs it, the query — so the tracking parameters a job board hangs off its own
links do not travel to every student who clicks.

The same shape as `apps.learning.external`, which does this for courses, and
for the same reasons. The two lists are separate because the answers differ:
nobody takes a course on OLX, and nobody is hired through Coursera.
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

from django.conf import settings


#: A condition on who the person is — "только девушки", "18–28 лет" — rather
#: than on what they can do. Nobody can work towards being a different age, so
#: such a listing is not recommended and the jobs page leaves it out.
#:
#: Read from the text because that is the only place it is written. Narrow on
#: purpose: an age needs its unit word, and a bare "18+" refuses a currency
#: after it, so "2–8 млн" and "500 тыс – 3 млн" are pay, not people.
_PERSON = re.compile(
    r"\d{2}\s*[-–—]\s*\d{2}\s*(?:лет|год|yosh|yil)|\bдо\s+\d{2}\s+лет"
    r"|\bот\s+\d{2}\s+лет|\bвозраст\b|\byoshdan\b|\byoshgacha\b"
    r"|(?:^|[^\d.,])(?:1[6-9]|[2-5]\d)\s*\+(?!\s*(?:млн|тыс|ming|mln|so|сум|sum))"
    r"|девушк|парн|женщин|мужчин|qizlar|yigitlar|ayollar|erkaklar"
    r"|\bgirls\b|\bboys\b|\bfemale\b|\bmale\b",
    re.IGNORECASE,
)


def restricts_person(*texts: str) -> bool:
    return bool(_PERSON.search(" ".join(text for text in texts if text)))


def _domain(host: str) -> str:
    host = (host or "").lower()
    return host[4:] if host.startswith("www.") else host


def source_for(url: str) -> str:
    """The VacancySource value a link belongs to, or empty if none."""
    if not url:
        return ""
    try:
        host = urlparse(url).hostname or ""
    except ValueError:
        return ""
    return settings.EXTERNAL_VACANCY_PLATFORMS.get(_domain(host), "")


def clean_vacancy_url(raw: str) -> str:
    """The address to store, or ValueError naming what is wrong with it."""
    raw = (raw or "").strip()
    if not raw:
        raise ValueError("not_a_url")
    try:
        parsed = urlparse(raw)
    except ValueError as error:
        raise ValueError("not_a_url") from error

    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("not_a_url")
    if _domain(parsed.hostname) not in settings.EXTERNAL_VACANCY_PLATFORMS:
        raise ValueError("platform_not_allowed")

    path = parsed.path.rstrip("/")
    if not path:
        # A board's front page is not a vacancy. It is also the thing a
        # mistyped link most often collapses to, which is why it is caught
        # here rather than discovered by a student.
        raise ValueError("not_a_vacancy_page")

    return f"https://{parsed.hostname.lower()}{path}"
