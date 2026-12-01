"""Workday poller tests. Recorded fixtures only; no live requests."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from matchbox.discovery import pollers
from matchbox.discovery.base import PollerBlocked, PollerError

FIX = Path(__file__).parent / "fixtures" / "workday"
SLUG = "astrazeneca.wd3/Careers"
LIST_URL = "https://astrazeneca.wd3.myworkdayjobs.com/wday/cxs/astrazeneca/Careers/jobs"
DETAIL_URL = (
    "https://astrazeneca.wd3.myworkdayjobs.com/wday/cxs/astrazeneca/Careers"
    "/job/India-Mumbai/Risk-Lead_R-1"
)


def _load(name: str) -> dict:
    return json.loads((FIX / name).read_text())


class _Recorder:
    """Mock Workday host that records every request."""

    def __init__(self, status: int = 200) -> None:
        self.calls: list[tuple[str, str, dict | None]] = []
        self.status = status
        self.sleeps: list[float] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, str(request.url), body))
        if self.status != 200:
            return httpx.Response(self.status, text="limited")
        if request.method == "POST" and str(request.url) == LIST_URL:
            return httpx.Response(200, json=_load("list_page.json"))
        if request.method == "GET" and str(request.url) == DETAIL_URL:
            return httpx.Response(200, json=_load("detail.json"))
        return httpx.Response(500, text=f"unexpected: {request.method} {request.url}")

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler))


def test_slug_from_url() -> None:
    assert pollers.workday_slug_from_url("https://gsk.wd5.myworkdayjobs.com/GSKCareers") == (
        "gsk.wd5/GSKCareers"
    )
    assert pollers.workday_slug_from_url(
        "https://Sanofi.wd3.myworkdayjobs.com/en-US/SanofiCareers/job/x"
    ) == ("sanofi.wd3/SanofiCareers")
    with pytest.raises(ValueError):
        pollers.workday_slug_from_url("https://careers.example.com/jobs")
    with pytest.raises(ValueError):
        pollers.workday_slug_from_url("https://gsk.wd5.myworkdayjobs.com/")


def test_bad_slug() -> None:
    with pytest.raises(PollerError):
        pollers.poll_workday("nonsense", "X", _Recorder().client())


def test_poll_keeps_only_india_and_fetches_detail() -> None:
    rec = _Recorder()
    rows = pollers.poll_workday(
        SLUG,
        "AstraZeneca",
        rec.client(),
        search_text="AI India",
        location_contains="India",
        pause=0,
        jitter=0,
        sleep=rec.sleeps.append,
    )
    assert len(rows) == 1
    job = rows[0]
    assert job.ats_type == "workday"
    assert job.company == "AstraZeneca"
    assert job.title == "Risk Assessment Lead"
    assert job.location == "India – Mumbai Commerz"
    assert job.country == "India"
    assert job.employment_type == "full_time"
    assert job.posted_at == "2026-11-27"
    assert job.url == (
        "https://astrazeneca.wd3.myworkdayjobs.com/Careers/job/India-Mumbai/Risk-Lead_R-1"
    )
    assert "<" not in job.jd_text and "Role Purpose" in job.jd_text
    # One list request, one detail request: Indonesia and Spain cost nothing.
    assert [c[0] for c in rec.calls] == ["POST", "GET"]
    assert rec.calls[0][2]["searchText"] == "AI India"
    assert rec.calls[0][2]["limit"] == 20
    assert rec.calls[0][2]["offset"] == 0


def test_waits_between_requests() -> None:
    rec = _Recorder()
    pollers.poll_workday(
        SLUG,
        "AZ",
        rec.client(),
        location_contains="India",
        pause=3.0,
        jitter=0,
        sleep=rec.sleeps.append,
    )
    # Two requests, so one wait of at least 3 seconds.
    assert rec.sleeps == [3.0]


def test_include_callback_skips_detail_request() -> None:
    rec = _Recorder()
    rows = pollers.poll_workday(
        SLUG,
        "AZ",
        rec.client(),
        include=lambda title, loc: False,
        pause=0,
        jitter=0,
        sleep=rec.sleeps.append,
    )
    assert rows == []
    assert [c[0] for c in rec.calls] == ["POST"]


def test_request_budget_is_respected() -> None:
    rec = _Recorder()
    # Budget of 1 allows the list request only.
    rows = pollers.poll_workday(
        SLUG, "AZ", rec.client(), location_contains="India", max_requests=1, pause=0, jitter=0
    )
    assert rows == []
    assert len(rec.calls) == 1


@pytest.mark.parametrize("status", [429, 403])
def test_block_status_raises_and_stops(status: int) -> None:
    rec = _Recorder(status=status)
    with pytest.raises(PollerBlocked):
        pollers.poll_workday(SLUG, "AZ", rec.client(), pause=0, jitter=0)
    assert len(rec.calls) == 1  # no retry


def test_404_is_a_poller_error() -> None:
    rec = _Recorder(status=404)
    with pytest.raises(PollerError) as err:
        pollers.poll_workday(SLUG, "AZ", rec.client(), pause=0, jitter=0)
    assert not isinstance(err.value, PollerBlocked)


def test_workday_not_in_generic_dispatch() -> None:
    """The ats_source table does not accept 'workday' yet, so the add-form
    must not offer it."""
    assert "workday" not in pollers.POLLERS
