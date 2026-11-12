"""Groundedness metric: is every claim in a generated CV bullet backed by a fact?

A generated bullet is *grounded* when both hold:

(a) every fact ID it cites exists in the library and is verified, and
(b) every number, percentage, money amount, date or year, and capitalised
    proper noun in the bullet text also appears in the text of the facts it
    cites.

The check is deterministic: no network, no model, no API key. It reuses the
library row types in ``matchbox.core.models`` (``Bullet``, ``Experience``). The
text of a cited fact is the bullet text plus the company, role and location of
its experience, so a bullet may name the employer of the fact it cites.

Normalisation: ``58%`` equals ``58 percent``; ``INR 1 million`` equals
``INR 1,000,000``; ``$``, ``USD`` and the other currency signs map to one code
per currency; proper nouns ignore case.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from matchbox.core.models import Bullet, Experience

REASON_NO_CITATION = "no_citation"
REASON_UNKNOWN_FACT = "unknown_fact_id"
REASON_UNVERIFIED_FACT = "unverified_fact"
REASON_UNSUPPORTED_TOKEN = "unsupported_token"

_CURRENCY = {
    "inr": "INR",
    "rs": "INR",
    "₹": "INR",
    "usd": "USD",
    "$": "USD",
    "eur": "EUR",
    "€": "EUR",
    "gbp": "GBP",
    "£": "GBP",
}
_CUR_RE = r"(?:INR|USD|EUR|GBP|Rs\.?|₹|\$|€|£)"
_NUM_RE = r"\d+(?:,\d+)*(?:\.\d+)?"
_SCALE_RE = r"(?:\s?(?:million|billion|thousand|lakh|crore|mn|bn)\b|[kmb]\b)"
_SCALES = {
    "thousand": Decimal(10) ** 3,
    "k": Decimal(10) ** 3,
    "lakh": Decimal(10) ** 5,
    "million": Decimal(10) ** 6,
    "mn": Decimal(10) ** 6,
    "m": Decimal(10) ** 6,
    "crore": Decimal(10) ** 7,
    "billion": Decimal(10) ** 9,
    "bn": Decimal(10) ** 9,
    "b": Decimal(10) ** 9,
}

_PCT = re.compile(rf"(?P<num>{_NUM_RE})\s?(?:%|percent\b|per cent\b|pct\b)", re.IGNORECASE)
_MONEY = re.compile(
    rf"(?P<cur>{_CUR_RE})\s?(?P<num>{_NUM_RE})(?P<scale>{_SCALE_RE})?", re.IGNORECASE
)
_PLAIN = re.compile(rf"(?<![A-Za-z0-9.,])(?P<num>{_NUM_RE})(?P<scale>{_SCALE_RE})?", re.IGNORECASE)
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9+#]*")

# Capitalised words that are not proper nouns for this check.
_NOT_NAMES = frozenset(
    {
        "i",
        "a",
        "an",
        "the",
        "january",
        "february",
        "march",
        "april",
        "may",
        "june",
        "july",
        "august",
        "september",
        "october",
        "november",
        "december",
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "saturday",
        "sunday",
        "inr",
        "usd",
        "eur",
        "gbp",
        "rs",
    }
)


@dataclass(slots=True)
class GeneratedBullet:
    """A generated CV bullet and the library fact IDs it cites."""

    id: str
    text: str
    cited_fact_ids: list[int]


@dataclass(slots=True)
class GroundednessResult:
    id: str
    grounded: bool
    reasons: list[str] = field(default_factory=list)
    unknown_fact_ids: list[int] = field(default_factory=list)
    unverified_fact_ids: list[int] = field(default_factory=list)
    unsupported_tokens: list[str] = field(default_factory=list)


@dataclass(slots=True)
class _Claims:
    """Normalised claims found in one text."""

    percents: set[Decimal] = field(default_factory=set)
    money: set[tuple[str, Decimal]] = field(default_factory=set)
    numbers: set[Decimal] = field(default_factory=set)  # every numeric value, any kind
    plain: dict[Decimal, str] = field(default_factory=dict)  # bullet-side plain numbers
    names: dict[str, str] = field(default_factory=dict)  # lowercase phrase -> as written


def _dec(raw: str, scale: str | None) -> Decimal | None:
    try:
        value = Decimal(raw.replace(",", ""))
    except InvalidOperation:  # pragma: no cover - the regex only yields digits
        return None
    if scale:
        value *= _SCALES[scale.strip().lower()]
    return value.normalize() + 0  # +0 drops a trailing exponent form


def _fmt(value: Decimal) -> str:
    return format(value.normalize(), "f")


def _blank(text: str, span: tuple[int, int]) -> str:
    return text[: span[0]] + " " * (span[1] - span[0]) + text[span[1] :]


def extract_claims(text: str) -> _Claims:
    """Pull the normalised numbers and proper nouns out of ``text``."""
    claims = _Claims()
    work = text
    for m in _PCT.finditer(text):
        v = _dec(m.group("num"), None)
        if v is not None:
            claims.percents.add(v)
            claims.numbers.add(v)
        work = _blank(work, m.span())
    for m in _MONEY.finditer(work):
        v = _dec(m.group("num"), m.group("scale"))
        if v is not None:
            cur = _CURRENCY[m.group("cur").lower().rstrip(".")]
            claims.money.add((cur, v))
            claims.numbers.add(v)
        work = _blank(work, m.span())
    for m in _PLAIN.finditer(work):
        v = _dec(m.group("num"), m.group("scale"))
        if v is not None:
            claims.numbers.add(v)
            claims.plain.setdefault(v, m.group(0).strip())
    _collect_names(text, claims)
    return claims


def _collect_names(text: str, claims: _Claims) -> None:
    """Record runs of capitalised words. A run that starts a sentence loses its
    first word, because a sentence opener such as "Led" is capitalised anyway."""
    phrase: list[re.Match[str]] = []

    def flush() -> None:
        if phrase:
            first = phrase[0]
            before = text[: first.start()].rstrip()
            if not before or before[-1] in ".!?:;\n•*-–":
                del phrase[0]
        if phrase:
            written = " ".join(w.group(0) for w in phrase)
            claims.names.setdefault(written.lower(), written)
        phrase.clear()

    for w in _WORD.finditer(text):
        word = w.group(0)
        is_name_word = word[0].isupper() and word.lower() not in _NOT_NAMES
        contiguous = bool(phrase) and text[phrase[-1].end() : w.start()] == " "
        if is_name_word and (contiguous or not phrase):
            phrase.append(w)
            continue
        flush()
        if is_name_word:
            phrase.append(w)
    flush()


def _fact_text(bullet: Bullet, experiences: Mapping[int, Experience]) -> str:
    parts = [bullet.text]
    exp = experiences.get(bullet.experience_id)
    if exp is not None:
        parts += [exp.company, exp.role, exp.location or ""]
    return " ".join(parts)


def _name_supported(lower_name: str, fact_lower: str, fact_words: set[str]) -> bool:
    if re.search(rf"(?<![a-z0-9]){re.escape(lower_name)}(?![a-z0-9])", fact_lower):
        return True
    return all(w in fact_words for w in lower_name.split())


def check_bullet(
    bullet: GeneratedBullet,
    bullets: Mapping[int, Bullet],
    experiences: Mapping[int, Experience],
) -> GroundednessResult:
    """Decide whether one generated bullet is grounded in the cited facts."""
    result = GroundednessResult(id=bullet.id, grounded=False)
    if not bullet.cited_fact_ids:
        result.reasons.append(REASON_NO_CITATION)
        return result

    valid: list[Bullet] = []
    for fid in bullet.cited_fact_ids:
        fact = bullets.get(fid)
        if fact is None:
            result.unknown_fact_ids.append(fid)
        elif not fact.facts_verified:
            result.unverified_fact_ids.append(fid)
        else:
            valid.append(fact)
    if result.unknown_fact_ids:
        result.reasons.append(REASON_UNKNOWN_FACT)
    if result.unverified_fact_ids:
        result.reasons.append(REASON_UNVERIFIED_FACT)

    # With no usable fact there is nothing to compare the tokens against.
    if valid:
        support = extract_claims(" ".join(_fact_text(b, experiences) for b in valid))
        fact_lower = " ".join(_fact_text(b, experiences) for b in valid).lower()
        fact_words = set(re.findall(r"[a-z0-9+#]+", fact_lower))
        claim = extract_claims(bullet.text)
        bad: list[str] = []
        bad += [f"{_fmt(v)}%" for v in sorted(claim.percents - support.percents)]
        bad += [f"{c} {_fmt(v)}" for c, v in sorted(claim.money - support.money)]
        bad += [claim.plain[v] for v in sorted(claim.plain) if v not in support.numbers]
        bad += [
            written
            for lower, written in claim.names.items()
            if not _name_supported(lower, fact_lower, fact_words)
        ]
        if bad:
            result.unsupported_tokens = bad
            result.reasons.append(REASON_UNSUPPORTED_TOKEN)

    result.grounded = not result.reasons
    return result


def groundedness_rate(results: list[GroundednessResult]) -> float:
    """Grounded bullets divided by all bullets; 0.0 for an empty list."""
    if not results:
        return 0.0
    return sum(1 for r in results if r.grounded) / len(results)
