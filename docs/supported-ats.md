# Supported ATS sources

Status as of the v0.3 live-fire pass (2026-05-22). Each row was verified
against a real public job board with no auth header.

| ATS | Status | Endpoint | Verified slug | Jobs seen |
|---|---|---|---|---|
| Greenhouse | ✅ live | `boards-api.greenhouse.io/v1/boards/{slug}/jobs` | `anthropic` | 392 |
| Lever | ✅ live | `api.lever.co/v0/postings/{slug}?mode=json` | `palantir` | 222 |
| Ashby | ✅ live | `api.ashbyhq.com/posting-api/job-board/{slug}` | `linear` | 23 |
| SmartRecruiters | ✅ live | `api.smartrecruiters.com/v1/companies/{slug}/postings` | `Visa` | 20 |
| Recruitee | ✅ live | `{slug}.recruitee.com/api/offers/` | `bunq` | 34 |
| Workday | ✅ live (library only) | `{tenant}.wd{N}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs` | `astrazeneca.wd3/Careers` | 3 for one search |
| Workable | ⏸ deferred | (vendor removed public no-auth API) | — | — |

## Notes per vendor

### Greenhouse

Slugs are lowercase company names. Anthropic, Stripe, GitLab, Figma all
use Greenhouse boards. A scan against `anthropic` returns hundreds of
jobs; the JD body comes through cleanly after HTML stripping.

### Lever

Slug case matters less but use what the company's job board URL shows.
Many companies have moved off Lever in the last two years; check the
company's careers page before guessing. `palantir` works; companies like
`loom`, `mercury`, `ramp`, `benchling` are not on Lever anymore.

### Ashby

The fastest-growing ATS in the YC-startup tier. Linear, Vercel, and a
lot of newer companies. `linear` returned 23 jobs in the live-fire.

### SmartRecruiters

Slugs are **case-sensitive** and often title-cased (`Visa`, not `visa`).
Enterprise-heavy. Pagination uses `offset`/`limit`; the poller iterates
until it has fetched `totalFound`.

### Recruitee

Subdomain-per-company pattern (`<slug>.recruitee.com`). Popular among
EU-headquartered companies (Dutch, German, Nordic). `bunq` and
`bridgefund` both worked. Some slugs 302 to the live board (`recruitee`
itself redirects to a demo); the poller now follows redirects.

### Workday

Most large non-AI companies use Workday. The career site has a public JSON
endpoint: `POST .../jobs` with `searchText`, `limit` (the server caps it
at 20) and `offset` returns the job list. The list has no description, so
each kept job costs one `GET` for the detail. The poller takes a search
text, a location filter and an `include(title, location)` callback, so
unwanted jobs cost no detail request.

The slug is `{tenant}.wd{N}/{site}`. `workday_slug_from_url` builds it from a
careers URL such as `https://astrazeneca.wd3.myworkdayjobs.com/Careers`.

Workday rate-limits fast callers with HTTP 429. `poll_workday` waits 3
seconds plus up to 1.5 seconds of random jitter between requests, stops
after 40 requests, and raises `PollerBlocked` at the first 429 or 403. The
caller must stop that host for the run and must not retry in a loop.

Workday tenants sit behind Cloudflare. On 1 December 2026 a Python
`httpx` client (HTTP/1.1 and HTTP/2) received HTTP 429 with a Cloudflare
challenge page on the first request to a tenant, while `curl` received
HTTP 200 from the same URL a minute earlier. The poller treats this as a
block and stops. If that happens to you, do not try to get around it.

`poll_workday` is a library function. It is not in `POLLERS`, because the
`ats_source` table does not accept the `workday` type yet and the generic
runner cannot pass a search text. Add a migration before adding it to the
dispatch.

### Workable (deferred)

Workable removed their public no-auth jobs API. The endpoint we
originally targeted (`apply.workable.com/api/v3/accounts/{slug}/jobs`)
now returns 404 for every public slug; the widget endpoint the public
job board uses requires an account-specific token. The
`poll_workable` function in `src/matchbox/discovery/pollers.py` is
preserved (and exercised by mocked tests) so we can re-enable it
when Workable surfaces a no-auth endpoint or when we add a per-source
`auth_token` field on `ats_source`. Until then it is intentionally
absent from the `POLLERS` dispatch and from the `/sources` add-form.

## Adding more

If you find another ATS with a stable public JSON API, add a poller in
`src/matchbox/discovery/pollers.py` following the same pattern (one
function returning `list[JobRecord]`, registered in `POLLERS`), and add
a row here documenting the verified slug. The schema's `ats_type`
CHECK constraint already includes Teamtailor, Personio, Breezy HR, and
JazzHR — the design called them out as stretch candidates. Pick one,
verify against a real public slug, ship the poller.
