"""ATS pollers — one function per supported board.

Each poller takes a slug + an `httpx.Client`, hits the documented public
endpoint, parses the response, and returns a list of `JobRecord`. The
runner wraps these with retries, backoff, and DB upsert.

Endpoints are public JSON APIs the v0.2 audit identified or that the
section 10 of the design adds; URLs are documented inline for the next
person to verify when a vendor changes them.
"""

from __future__ import annotations

import random
import re
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

import httpx

from matchbox.core.text import strip_html
from matchbox.discovery.base import AtsType, JobRecord, PollerBlocked, PollerError

TIMEOUT = httpx.Timeout(15.0, connect=5.0)
USER_AGENT = "Matchbox/0.3 (https://github.com/5h1vmani/matchbox)"


def _get_json(client: httpx.Client, url: str, ats_type: AtsType, slug: str) -> Any:
    try:
        # Follow redirects: vendors like Recruitee 302 the root slug to a
        # demo board, and other vendors occasionally move endpoints.
        r = client.get(
            url,
            timeout=TIMEOUT,
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
        )
    except httpx.RequestError as e:
        raise PollerError(ats_type, slug, f"network error: {e}") from e
    if r.status_code == 404:
        raise PollerError(ats_type, slug, "board not found (404)")
    if r.status_code >= 400:
        raise PollerError(ats_type, slug, f"HTTP {r.status_code}: {r.text[:200]}")
    try:
        return r.json()
    except ValueError as e:
        raise PollerError(ats_type, slug, f"non-JSON response: {e}") from e


# ─── Greenhouse ───────────────────────────────────────────────────────
# https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true
# Public, no auth. Single page response.


def poll_greenhouse(slug: str, company: str, client: httpx.Client) -> list[JobRecord]:
    data = _get_json(
        client,
        f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true",
        "greenhouse",
        slug,
    )
    if not isinstance(data, dict) or "jobs" not in data:
        raise PollerError("greenhouse", slug, "unexpected response shape")
    out: list[JobRecord] = []
    for job in data["jobs"]:
        url = job.get("absolute_url") or ""
        if not url:
            continue
        out.append(
            JobRecord(
                ats_type="greenhouse",
                source_slug=slug,
                company=company,
                title=job.get("title", "").strip(),
                location=(job.get("location") or {}).get("name"),
                url=url,
                apply_url=url,
                jd_text=strip_html(job.get("content", "")),
                posted_at=job.get("updated_at"),
            )
        )
    return out


# ─── Lever ────────────────────────────────────────────────────────────
# https://api.lever.co/v0/postings/{slug}?mode=json
# Public, no auth. Single page response (array at top level).


def poll_lever(slug: str, company: str, client: httpx.Client) -> list[JobRecord]:
    data = _get_json(
        client,
        f"https://api.lever.co/v0/postings/{slug}?mode=json",
        "lever",
        slug,
    )
    if not isinstance(data, list):
        raise PollerError("lever", slug, "unexpected response shape (expected array)")
    out: list[JobRecord] = []
    for job in data:
        url = job.get("hostedUrl") or ""
        if not url:
            continue
        out.append(
            JobRecord(
                ats_type="lever",
                source_slug=slug,
                company=company,
                title=job.get("text", "").strip(),
                location=(job.get("categories") or {}).get("location"),
                url=url,
                apply_url=job.get("applyUrl") or url,
                jd_text=(job.get("descriptionPlain") or strip_html(job.get("description"))),
                posted_at=str(job["createdAt"]) if "createdAt" in job else None,
            )
        )
    return out


# ─── Ashby ────────────────────────────────────────────────────────────
# https://api.ashbyhq.com/posting-api/job-board/{slug}
# Public, no auth. Single response with `jobs` array.


def poll_ashby(slug: str, company: str, client: httpx.Client) -> list[JobRecord]:
    data = _get_json(
        client,
        f"https://api.ashbyhq.com/posting-api/job-board/{slug}",
        "ashby",
        slug,
    )
    if not isinstance(data, dict) or "jobs" not in data:
        raise PollerError("ashby", slug, "unexpected response shape")
    out: list[JobRecord] = []
    for job in data["jobs"]:
        url = job.get("jobUrl") or ""
        if not url:
            continue
        out.append(
            JobRecord(
                ats_type="ashby",
                source_slug=slug,
                company=company,
                title=job.get("title", "").strip(),
                location=job.get("locationName"),
                url=url,
                apply_url=job.get("applyUrl") or url,
                jd_text=strip_html(job.get("descriptionHtml", "")),
                posted_at=job.get("publishedAt"),
            )
        )
    return out


# ─── Workable ─────────────────────────────────────────────────────────
# Deferred from v1: Workable's public no-auth jobs API was removed.
# The endpoint we originally targeted, apply.workable.com/api/v3/
# accounts/{slug}/jobs, now returns 404 for every public slug we
# tried in the live-fire pass on 2026-05-22. The widget endpoint
# the public job board uses requires an account-specific token.
# The poll_workable function is preserved (and exercised by mocked
# tests) so we can re-enable it when Workable surfaces a public no-
# auth endpoint or we add per-source auth token support. Until then
# it is intentionally absent from the POLLERS dispatch.


def poll_workable(slug: str, company: str, client: httpx.Client) -> list[JobRecord]:
    data = _get_json(
        client,
        f"https://apply.workable.com/api/v3/accounts/{slug}/jobs",
        "workable",
        slug,
    )
    results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(results, list):
        raise PollerError("workable", slug, "unexpected response shape (no results array)")
    out: list[JobRecord] = []
    for job in results:
        url = job.get("url") or job.get("shortlink") or ""
        if not url:
            continue
        location = job.get("location") or {}
        loc_str = ", ".join(x for x in (location.get("city"), location.get("country")) if x) or None
        out.append(
            JobRecord(
                ats_type="workable",
                source_slug=slug,
                company=company,
                title=job.get("title", "").strip(),
                location=loc_str,
                url=url,
                apply_url=url,
                jd_text=strip_html(job.get("description") or job.get("full_description") or ""),
                posted_at=job.get("published_on"),
            )
        )
    return out


# ─── SmartRecruiters ──────────────────────────────────────────────────
# https://api.smartrecruiters.com/v1/companies/{slug}/postings
# Public, no auth. Paginated with `offset`/`limit`; we ask for limit=100.


def poll_smartrecruiters(slug: str, company: str, client: httpx.Client) -> list[JobRecord]:
    out: list[JobRecord] = []
    offset = 0
    limit = 100
    while True:
        url = (
            f"https://api.smartrecruiters.com/v1/companies/{slug}/postings"
            f"?limit={limit}&offset={offset}"
        )
        data = _get_json(client, url, "smartrecruiters", slug)
        if not isinstance(data, dict):
            raise PollerError("smartrecruiters", slug, "unexpected response shape")
        content = data.get("content") or []
        for job in content:
            posting_url = job.get("ref") or job.get("postingUrl")
            apply_url = job.get("applyUrl") or posting_url
            if not posting_url:
                continue
            loc = job.get("location") or {}
            loc_str = ", ".join(x for x in (loc.get("city"), loc.get("country")) if x) or None
            # JD text isn't in the listing endpoint; the runner can fetch the
            # detail if/when we need it. For v1, listing-only is acceptable.
            out.append(
                JobRecord(
                    ats_type="smartrecruiters",
                    source_slug=slug,
                    company=company,
                    title=(job.get("name") or "").strip(),
                    location=loc_str,
                    url=str(posting_url),
                    apply_url=str(apply_url) if apply_url else None,
                    jd_text=strip_html(
                        job.get("jobAd", {})
                        .get("sections", {})
                        .get("jobDescription", {})
                        .get("text", "")
                    ),
                    posted_at=job.get("releasedDate") or job.get("createdOn"),
                )
            )
        total = data.get("totalFound", len(content))
        offset += len(content)
        if len(content) < limit or offset >= total:
            break
    return out


# ─── Recruitee ────────────────────────────────────────────────────────
# https://{slug}.recruitee.com/api/offers/
# Public, no auth, single response.


def poll_recruitee(slug: str, company: str, client: httpx.Client) -> list[JobRecord]:
    data = _get_json(
        client,
        f"https://{slug}.recruitee.com/api/offers/",
        "recruitee",
        slug,
    )
    offers = data.get("offers") if isinstance(data, dict) else None
    if not isinstance(offers, list):
        raise PollerError("recruitee", slug, "unexpected response shape (no offers array)")
    out: list[JobRecord] = []
    for job in offers:
        url = job.get("careers_apply_url") or job.get("careers_url") or ""
        if not url:
            continue
        loc = ", ".join(x for x in (job.get("city"), job.get("country")) if x) or None
        out.append(
            JobRecord(
                ats_type="recruitee",
                source_slug=slug,
                company=company,
                title=(job.get("title") or "").strip(),
                location=loc,
                url=url,
                apply_url=job.get("careers_apply_url") or url,
                jd_text=strip_html(job.get("description") or ""),
                posted_at=job.get("published_at"),
            )
        )
    return out


# ─── Workday ──────────────────────────────────────────────────────────
# List:   POST https://{tenant}.wd{N}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs
#         body {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": "..."}
# Detail: GET  https://{tenant}.wd{N}.myworkdayjobs.com/wday/cxs/{tenant}/{site}{externalPath}
# Public, no auth. The list holds no description, so each kept job costs one
# detail request. The server caps `limit` at 20. Workday rate-limits fast
# callers (HTTP 429), so this poller waits between requests, caps the total
# request count, and raises PollerBlocked on the first 429 or 403.
#
# Slug format: "{tenant}.wd{N}/{site}", for example "astrazeneca.wd3/Careers".
# It is not registered in POLLERS: the ats_source table does not accept
# "workday" yet, and the slug needs a search text that the generic runner
# cannot pass.

WORKDAY_PAGE = 20
WORKDAY_PAUSE = 3.0  # seconds between requests to one host
WORKDAY_JITTER = 1.5  # random seconds added to the pause
WORKDAY_MAX_REQUESTS = 40  # list and detail requests per poll_workday call

_WORKDAY_HOST_RE = re.compile(r"^([a-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com$", re.IGNORECASE)
_LOCALE_RE = re.compile(r"^[a-z]{2}-[A-Z]{2}$")


def workday_slug_from_url(url: str) -> str:
    """Turn a careers URL such as https://gsk.wd5.myworkdayjobs.com/en-US/GSKCareers
    into the slug "gsk.wd5/GSKCareers". Raises ValueError for any other URL."""
    parsed = urlparse(url.strip())
    m = _WORKDAY_HOST_RE.match(parsed.netloc)
    if not m:
        raise ValueError(f"not a Workday careers URL: {url!r}")
    parts = [p for p in parsed.path.split("/") if p]
    if parts and _LOCALE_RE.match(parts[0]):
        parts = parts[1:]
    if not parts:
        raise ValueError(f"no site name in Workday URL: {url!r}")
    return f"{m.group(1).lower()}.{m.group(2).lower()}/{parts[0]}"


def _workday_parts(slug: str) -> tuple[str, str, str]:
    try:
        host_part, site = slug.split("/", 1)
        tenant, wd = host_part.split(".", 1)
    except ValueError as e:
        raise PollerError("workday", slug, 'slug must look like "tenant.wd3/Site"') from e
    if not tenant or not re.fullmatch(r"wd\d+", wd) or not site:
        raise PollerError("workday", slug, 'slug must look like "tenant.wd3/Site"')
    return tenant, wd, site


class _WorkdayBudget(Exception):
    """Internal: the per-call request budget is spent."""


def poll_workday(
    slug: str,
    company: str,
    client: httpx.Client,
    *,
    search_text: str = "",
    location_contains: str | None = None,
    include: Callable[[str, str], bool] | None = None,
    max_jobs: int = 60,
    max_requests: int = WORKDAY_MAX_REQUESTS,
    pause: float = WORKDAY_PAUSE,
    jitter: float = WORKDAY_JITTER,
    sleep: Callable[[float], None] = time.sleep,
) -> list[JobRecord]:
    """Read one Workday career site.

    `search_text` filters on the server. `location_contains` keeps a job only
    when its location text contains that string (case-insensitive) or says
    "N Locations", which hides the real places until the detail request.
    `include(title, location)` is a cheap check made before the detail
    request, so unwanted jobs cost no extra request. `max_jobs` caps how many
    jobs are returned. Total requests never exceed `max_requests`.
    Raises PollerBlocked on HTTP 429 or 403.
    """
    tenant, wd, site = _workday_parts(slug)
    base = f"https://{tenant}.{wd}.myworkdayjobs.com"
    api = f"{base}/wday/cxs/{tenant}/{site}"
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    requests_made = 0

    def call(method: str, url: str, **kw: Any) -> Any:
        nonlocal requests_made
        if requests_made >= max_requests:
            raise _WorkdayBudget
        if requests_made:
            sleep(pause + random.uniform(0, jitter))
        requests_made += 1
        try:
            r = client.request(
                method, url, timeout=TIMEOUT, headers=headers, follow_redirects=True, **kw
            )
        except httpx.RequestError as e:
            raise PollerError("workday", slug, f"network error: {e}") from e
        if r.status_code in (429, 403):
            raise PollerBlocked("workday", slug, f"HTTP {r.status_code}: host is limiting us")
        if r.status_code == 404:
            raise PollerError("workday", slug, "career site not found (404)")
        if r.status_code >= 400:
            raise PollerError("workday", slug, f"HTTP {r.status_code}: {r.text[:200]}")
        try:
            return r.json()
        except ValueError as e:
            raise PollerError("workday", slug, f"non-JSON response: {e}") from e

    wanted = (location_contains or "").lower()
    out: list[JobRecord] = []
    offset = 0
    try:
        while len(out) < max_jobs:
            body = {
                "appliedFacets": {},
                "limit": WORKDAY_PAGE,
                "offset": offset,
                "searchText": search_text,
            }
            data = call("POST", f"{api}/jobs", json=body)
            if not isinstance(data, dict) or not isinstance(data.get("jobPostings"), list):
                raise PollerError("workday", slug, "unexpected response shape (no jobPostings)")
            postings = data["jobPostings"]
            for p in postings:
                path = p.get("externalPath") or ""
                title = (p.get("title") or "").strip()
                loc = p.get("locationsText") or ""
                if not path or not title:
                    continue
                multi = bool(re.match(r"^\d+ locations?$", loc.strip(), re.IGNORECASE))
                if wanted and wanted not in loc.lower() and not multi:
                    continue
                if include is not None and not include(title, loc):
                    continue
                detail = call("GET", f"{api}{path}")
                info = detail.get("jobPostingInfo") if isinstance(detail, dict) else None
                if not isinstance(info, dict):
                    raise PollerError("workday", slug, "unexpected detail shape")
                place = info.get("location") or loc
                country = (info.get("country") or {}).get("descriptor")
                if wanted and wanted not in f"{place} {country or ''}".lower():
                    continue
                url = info.get("externalUrl") or f"{base}/{site}{path}"
                remote = str(info.get("remoteType") or "").lower() == "remote"
                out.append(
                    JobRecord(
                        ats_type="workday",
                        source_slug=slug,
                        company=company,
                        title=title,
                        location=place or None,
                        url=url,
                        apply_url=url,
                        jd_text=strip_html(info.get("jobDescription") or ""),
                        posted_at=info.get("startDate"),
                        country=country,
                        remote=remote,
                        employment_type=_workday_employment(info.get("timeType")),
                    )
                )
                if len(out) >= max_jobs:
                    break
            offset += WORKDAY_PAGE
            total = data.get("total")
            if len(postings) < WORKDAY_PAGE or (isinstance(total, int) and offset >= total):
                break
    except _WorkdayBudget:
        pass  # request budget spent: return what we have
    return out


def _workday_employment(time_type: str | None) -> str | None:
    t = (time_type or "").lower()
    if t.startswith("full"):
        return "full_time"
    if t.startswith("part"):
        return "part_time"
    return None


# ─── dispatch ─────────────────────────────────────────────────────────


POLLERS = {
    # Live-fire verified 2026-05-22 against real public slugs.
    # See docs/supported-ats.md for the verified-slug list.
    "greenhouse": poll_greenhouse,
    "lever": poll_lever,
    "ashby": poll_ashby,
    # Workable deferred: vendor removed the public no-auth API. See the
    # comment block above poll_workable for the re-enable conditions.
    "smartrecruiters": poll_smartrecruiters,
    "recruitee": poll_recruitee,
}
