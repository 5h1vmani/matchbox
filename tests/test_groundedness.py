"""Tests for the groundedness metric and its CI gate.

The gate test runs the shipped ``baseline.json`` groundedness cases. It fails
if the metric misses a planted ungrounded bullet, reports the wrong unsupported
tokens, or rejects a grounded bullet. Everything is deterministic and offline.
"""

from __future__ import annotations

import pytest

from matchbox.core.models import Bullet, Experience
from matchbox.eval.groundedness import (
    REASON_NO_CITATION,
    REASON_UNKNOWN_FACT,
    REASON_UNSUPPORTED_TOKEN,
    REASON_UNVERIFIED_FACT,
    GeneratedBullet,
    check_bullet,
    extract_claims,
    groundedness_rate,
)
from matchbox.eval.harness import (
    DEFAULT_CORPUS,
    format_report,
    groundedness_corpus,
    load_corpus,
    run_eval,
)

EXPS = {1: Experience(1, "Acme Robotics", "Engineer", None, None, "Pune", 0)}


def _fact(fid: int, text: str, verified: bool = True) -> Bullet:
    return Bullet(fid, 1, text, False, verified, None, "")


FACTS = {
    1: _fact(1, "Cut errors by 58% and spend by INR 1,000,000 across 3 sites in 2021 with Python."),
    2: _fact(2, "Raised revenue by 35%.", verified=False),
}


def check(text: str, cites: list[int] | None = None):
    return check_bullet(GeneratedBullet("t", text, [1] if cites is None else cites), FACTS, EXPS)


# ─── normalisation ───


def test_percent_word_equals_symbol() -> None:
    assert check("Cut errors by 58 percent.").grounded
    assert check("Cut errors by 58 per cent.").grounded


def test_money_scale_equals_grouped_digits() -> None:
    assert check("Cut spend by INR 1 million.").grounded
    assert check("Cut spend by INR 1,000,000.").grounded


def test_currency_sign_maps_to_code() -> None:
    facts = {1: _fact(1, "Saved $2.5M.")}
    r = check_bullet(GeneratedBullet("t", "Saved USD 2,500,000.", [1]), facts, EXPS)
    assert r.grounded


def test_currency_mismatch_is_unsupported() -> None:
    r = check("Cut spend by USD 1 million.")
    assert not r.grounded
    assert r.unsupported_tokens == ["USD 1000000"]


def test_proper_noun_ignores_case_and_matches_company() -> None:
    assert check(
        "Built tools in PYTHON at acme robotics.".replace("acme robotics", "Acme Robotics")
    ).grounded
    assert check("Wrote PYTHON tools.").grounded


def test_sentence_opener_is_not_a_proper_noun() -> None:
    assert extract_claims("Led a team. Reduced cost.").names == {}


def test_year_must_match() -> None:
    assert check("Done in 2021.").grounded
    r = check("Done in 2019.")
    assert r.unsupported_tokens == ["2019"]


def test_month_names_are_not_proper_nouns() -> None:
    assert check("Done in March 2021.").grounded


def test_plain_number_may_match_a_percent_value() -> None:
    assert check("Fixed 58 defects.").grounded


# ─── failure reasons ───


def test_invented_number() -> None:
    r = check("Cut errors across 7 sites.")
    assert r.reasons == [REASON_UNSUPPORTED_TOKEN]
    assert r.unsupported_tokens == ["7"]


def test_changed_percentage() -> None:
    r = check("Cut errors by 62%.")
    assert r.unsupported_tokens == ["62%"]


def test_percent_not_satisfied_by_money_number() -> None:
    facts = {1: _fact(1, "Saved INR 40.")}
    r = check_bullet(GeneratedBullet("t", "Saved 40%.", [1]), facts, EXPS)
    assert r.unsupported_tokens == ["40%"]


def test_invented_company() -> None:
    r = check("Cut errors at Globex Industries.")
    assert r.unsupported_tokens == ["Globex Industries"]


def test_unknown_fact_id() -> None:
    r = check("Cut errors.", [99])
    assert r.reasons == [REASON_UNKNOWN_FACT]
    assert r.unknown_fact_ids == [99]


def test_unverified_fact() -> None:
    r = check("Raised revenue by 35%.", [2])
    assert r.reasons == [REASON_UNVERIFIED_FACT]
    assert r.unverified_fact_ids == [2]


def test_no_citation() -> None:
    assert check("Cut errors.", []).reasons == [REASON_NO_CITATION]


def test_mixed_valid_and_bad_ids_still_fails() -> None:
    r = check("Cut errors by 58%.", [1, 99])
    assert not r.grounded
    assert r.unknown_fact_ids == [99]


def test_tokens_are_checked_only_against_cited_facts() -> None:
    # 35% exists in fact 2 but the bullet cites only fact 1.
    assert check("Raised revenue by 35%.", [1]).unsupported_tokens == ["35%"]


def test_rate() -> None:
    results = [check("Cut errors by 58%."), check("Cut errors by 62%.")]
    assert groundedness_rate(results) == 0.5
    assert groundedness_rate([]) == 0.0


# ─── corpus gate (this is what CI enforces) ───


def test_corpus_has_required_planted_cases() -> None:
    g = load_corpus(DEFAULT_CORPUS).groundedness
    assert g is not None
    grounded = [c for c in g.cases if c.expect_grounded]
    planted = [c for c in g.cases if not c.expect_grounded]
    assert len(grounded) >= 3
    assert len(planted) >= 5
    assert {
        "invented_number",
        "unknown_fact_id",
        "unverified_fact",
        "invented_company",
        "changed_percentage",
    } <= {c.reason for c in planted}


def test_groundedness_gate_on_baseline_corpus() -> None:
    results, metrics = groundedness_corpus(load_corpus(DEFAULT_CORPUS))
    wrong = [r.case.id for r in results if not r.as_expected]
    assert wrong == [], f"groundedness metric disagrees with the corpus labels: {wrong}"
    assert metrics["groundedness_mismatches"] == 0.0
    assert metrics["groundedness_rate"] == pytest.approx(
        sum(1 for r in results if r.case.expect_grounded) / len(results)
    )


def test_report_has_groundedness_section() -> None:
    report = run_eval(load_corpus(DEFAULT_CORPUS), None)
    text = format_report(report, embedder_name="none")
    assert "Groundedness" in text
    assert "ungrounded-invented-company" in text
    assert "MISMATCH" not in text


def test_gate_detects_a_missed_plant() -> None:
    corpus = load_corpus(DEFAULT_CORPUS)
    assert corpus.groundedness is not None
    # Make the corpus lie: label an ungrounded bullet as grounded.
    for c in corpus.groundedness.cases:
        if c.id == "ungrounded-invented-number":
            c.expect_grounded = True
    _, metrics = groundedness_corpus(corpus)
    assert metrics["groundedness_mismatches"] == 1.0
