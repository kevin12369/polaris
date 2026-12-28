# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.3.0] - 2026-12-28

### Added

**2027 holiday data** (issue #18). The State Council notice (国办发明电〔2026〕10号,
published 2026-11-05) is now built in: 7 holiday blocks and 5 make-up workdays. SLA countdowns
correctly pause over the 2027 New Year / Spring Festival / Qingming / Labour Day / Dragon Boat /
Mid-Autumn / National Day holidays. `test_holiday_data_sanity` now asserts the 2027 table too,
and `test_no_holiday_year_falls_back_to_weekdays` picks the first unknown year dynamically
(it previously hard-coded 2027 and broke once 2027 data landed).

**Login rate limiting** (issue #16). `POST /auth/login` now counts failures on two independent
dimensions — client IP and normalized email — and applies exponential backoff: 3 consecutive
failures lock the dimension for 5s, then 10s, 20s, … capped at 15 minutes. Counters reset after
15 minutes of quiet (slow-guessing cannot accumulate) and clear immediately on a successful
login, so an occasional typo never locks a real user out. `429` responses carry `Retry-After`.
The limiter is in-process (no Redis, keeping the zero-external-service promise); multi-worker
deployments should keep the documented Nginx `limit_req` as the second layer.

**Registration anti-enumeration** (issue #17). The register endpoint no longer distinguishes
"duplicate email" from "duplicate company name" — both return the same `409` message, so probing
an email no longer confirms whether it is registered. On top of that, registration is rate-limited
per IP (5 per hour). Without an email service (the offline deployment story), enumeration cannot
be fully eliminated at the status-code level; this raises the cost of doing it in bulk. Upgrade
path to a "send a notice email" flow is documented in the issue.

**Rate-limit test coverage**: `test_rate_limit.py` (12 cases, fake clock — threshold, exponential
growth, cap, window reset, success reset, sweep, window limiter) plus an end-to-end section that
verifies the real HTTP behavior: three `401`s, then `429` with `Retry-After`, and a response
message that does not leak account existence.

### Security

**Login failure counting no longer short-circuits before password verification** — the
unknown-email and wrong-password paths now take the same code path and timing shape, and both
return the same generic `401` (previously true as well; now covered by tests).

### Fixed

**Weekly health check false positive** — the demo page check rejected *any* `href="https://…"`
as an external resource, including the plain navigation link to the GitHub repo in the footer.
Navigation links load nothing, so offline opening was never affected; the check now only flags
resources that actually load (`src=`, stylesheet/icon/preload `<link>`, CSS `url()`). This had
been failing every Monday since 2026-11-09 (#20–#26).

## [1.2.0] - 2026-11-08

### Added

**Ticket attachments** (issue #15). Screenshots and logs can now be uploaded to a ticket from
the detail page — troubleshooting lives on screenshots, and describing them in words is slow.

Security is not just an extension check:

- **Extension *and* file magic number are verified.** Renaming an executable to `.png` is
  rejected — the content has to match the declared type.
- **Storage names are random** (`secrets.token_hex(16)`) and contain no user input at all,
  which rules out path traversal at the root rather than by filtering.
- **Downloads are forced as attachments**, with `X-Content-Type-Options: nosniff` and a
  CSP sandbox — an uploaded HTML or SVG file is never executed by the browser.
- **SVG is excluded** from the allow list: SVG is XML and can embed scripts.
- Size is checked while writing, so an oversized upload is cut off before it fills the disk.
- Every operation filters on `company_id`; cross-tenant access returns 404.

Limits are configurable: `ATTACHMENT_MAX_BYTES` (10 MB), `ATTACHMENT_MAX_FILES_PER_TICKET` (10),
`ATTACHMENT_DIR`.

Also: 20 new assertions in `tests/test_attachments.py` covering the magic-number checks,
path traversal defence, download headers and tenant isolation.

### Fixed

- **Chinese filenames crashed downloads.** HTTP headers are latin-1 only, so a file named
  `截图.png` raised `UnicodeEncodeError` and returned 500. Now uses RFC 5987
  (`filename*=UTF-8''...`) with an ASCII fallback for older browsers.
- The e2e suite failed in any environment with `HTTP_PROXY` set — `urllib` read the proxy
  setting and forwarded local requests to it. It now builds an opener with proxies disabled.
- `await file.read()` returned nothing because the file pointer sat at the end after form
  parsing. Now seeks to the start first.

## [1.1.0] - 2026-11-04

### Added

**Statutory holiday support.** SLA countdowns previously skipped weekends and nights but
kept running through statutory holidays — a ticket created during the National Day week
counted down for all seven days off. Now:

- Chinese statutory holidays are built in (`backend/app/holidays.py`), with the 2026
  arrangement taken from the State Council notice of 2025-11-04
- Make-up working days count normally (e.g. Saturday 10 October, designated a working day
  for the National Day adjustment)
- Workspaces can add their own days off (company shutdowns) and extra working days (on-call)
  via the settings API and the Settings screen
- Years without bundled data fall back to the regular weekday schedule instead of failing

**API reference.** New `docs/API.md` and `docs/API.en.md` documenting every endpoint, with
integration examples for email and chat ingestion. The deployment guide previously linked to
an `docs/API.md` that did not exist.

**Roadmap.** New `docs/ROADMAP.md` and `docs/ROADMAP.en.md` — a living document of what is
planned and why, ordered by how many small businesses actually need each item.

**Community infrastructure.** CONTRIBUTING, CODE_OF_CONDUCT and SECURITY policies; issue
forms for bugs and feature requests; a pull request template; Discussions enabled with 30
bilingual labels.

**Maintenance automation.**
- Dependabot for pip, npm and GitHub Actions dependencies
- Stale bot: flags issues after 60 days of inactivity, closes them 14 days later
- Labeler: applies module/type/area labels based on changed files
- Release drafter: generates release notes and the next version number from merged PRs
- Weekly health check: runs the full test suite and build; opens an issue on failure
- `scripts/release.sh`: test → tag → release → upload source archive in one command

### Fixed

- The custom test runner in `tests/test_sla.py` sat in the middle of the file, so any test
  appended after it never ran. Moved to the end of the file.
- The working-hours endpoint now validates holiday dates as `YYYY-MM-DD` and rejects
  malformed input with a clear message instead of silently accepting it.

## [1.0.0] - 2026-11-02

First public release.

### Added

**Tickets** — submission with AI-assisted classification (category, priority, confidence
and reasoning), SLA countdowns computed over working hours, a strict status machine
(`new → triaged → in_progress → pending → resolved → closed`), and a full event timeline
covering every note, transition and SLA settlement.

**Knowledge base** — manual authoring plus one-click promotion of a resolved ticket.
Promotion captures the source ticket number, category and resolution, and generates a
summary plus generalised troubleshooting steps. Retrieval uses BM25 with Chinese-aware
tokenisation.

**AI troubleshooting assistant** — paste an error, get a diagnosis and 3–6 actionable
steps with the articles each step came from. Three-tier degradation: `llm+kb` when an LLM
endpoint is configured, `kb` when the knowledge base matched, `fallback` to a standard
checklist when it did not — it never invents an answer.

**Dashboard** — ticket volume, average first response, SLA breach rate and knowledge-base
hit rate, plus daily trends and category/status breakdowns rendered as inline SVG.

**Multi-tenancy** — each company is an isolated workspace; every query is tenant-scoped
and cross-tenant access returns 404 without leaking resource existence. Two roles
(`admin`, `agent`), JWT auth with PBKDF2 password hashing.

**Working hours** — per-tenant schedule with configurable workdays and start/end times,
so SLA countdowns reflect an actual rota rather than a fixed Mon–Fri assumption.

**Bilingual UI** — Chinese and English with a one-click switch in the sidebar. The
preference is stored locally and the initial language follows the browser. No
i18n framework dependency; the dictionary lives in `frontend/src/i18n.js`.

**Static demo page** — a zero-dependency single-file HTML demo with mock data,
published to GitHub Pages at <https://kevin12369.github.io/polaris/>.

### Engineering

- 93 assertions across three suites (SLA maths, retrieval relevance, end-to-end flows),
  all passing in CI on Linux with Python 3.12.
- CI covers backend tests, the frontend production build and Docker image builds
  (including `docker compose config` validation).
- Lightweight schema migrations run on startup, so adding a column to an existing
  SQLite database no longer requires a manual step.
- `.gitattributes` pins LF line endings so the Docker build works on Linux hosts.
- MIT licensed.

### Notes

- SQLite suits 5–50 users; move to PostgreSQL beyond that.
- Ticket attachments are not implemented — descriptions and error text only.
- Inbound email/chat ingestion is not implemented; `POST /api/tickets` is the
  integration point.
