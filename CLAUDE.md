# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Google Trends Monitor - A system that scrapes Google Trends data (Related Queries, Related Topics, Interest Over Time) and exports to Google Sheets automatically via GitHub Actions.

## Commands

```bash
# Install dependencies
pip install -r requirements.txt

# Run full scraping (queries + topics)
python main.py --full

# Run with Interest Over Time
python main.py --full --interest

# Run for specific country group
python main.py --full --group group_1

# Test scraper without exporting
python main.py --test-scraper

# Health check (verify connectivity)
python main.py --health

# Setup Google Sheets tabs
python main.py --setup
```

## Architecture

### Data Flow
1. `TrendsScraper` (trends_scraper.py) fetches data from Google Trends via PyTrends
2. Data is deduplicated (case-insensitive, Unicode-aware) and stored as `TrendData` dataclass objects
3. `backup.py` saves JSON backup locally before export
4. `GoogleSheetsExporter` (google_sheets_exporter.py) appends data to Google Sheets incrementally
5. `ReportGenerator` (report_generator.py) generates content team reports, exported to Sheets and logs

### Key Components

**config.py** - Central configuration:
- `CURRENT_TERMS` = `TERMS_REDUCED` (3 base terms: apk, download apk, app download)
- `SCAN_PLAN` - What to search in each country and with which window. Only terms that yield there
- `CURRENT_REGIONS` = `REGIONS_FULL` (20 regions across 5 groups, CO replaced CN since Mar 6)
- `COUNTRY_GROUPS` - 5 groups of 4 regions each, staggered ~2h25min apart
- `TIMEFRAME` = `"now 4-H"` — high-volume terms, both runs
- `TIMEFRAME_DAY` = `"now 1-d"` — once a day. A 4h window returns almost nothing for smaller countries (that, plus scanning them less because they returned little, left 9 countries blind Aug-Nov 2026)
- `RATE_LIMIT_SECONDS` = 200s between requests
- `MAX_RETRIES` = 2, `MAX_BACKOFF_SECONDS` = 180
- `SHEET_NAMES` - Google Sheets tab names

**trends_scraper.py** - Core scraping logic:
- `TrendData` dataclass - Standard data structure for all scraped items
- `_build_payload()` - Accepts optional `timeframe` override (default: `config.TIMEFRAME`)
- `scrape_related_queries()` - Accepts optional `timeframe` parameter for per-term timeframe control
- `_fetch_with_retry()` - Handles 429 rate limits with exponential backoff (capped at 180s)
- `_deduplicate()` - Case-insensitive, Unicode-aware deduplication
- `ErrorType` enum - Classifies errors (RATE_LIMIT, NO_DATA, AUTH_ERROR, NETWORK_ERROR, UNKNOWN)
- Supports rotating proxies via `config.PROXIES`
- User-agent rotation (20 different browsers/OS combinations) with random jitter

**google_sheets_exporter.py** - Export logic:
- Append-only mode (preserves historical data)
- Incremental export per term/region combination
- Auto-creates sheets if missing
- Maps `data_type` to sheet names
- Exports content reports to dedicated tabs (`Inf_YYYY-MM-DD_HH:MM`)
- Auto-cleanup of report tabs older than 7 days (runs after each export)

**report_generator.py** - Content team reports:
- Detects potential apps and watchlist terms from scraped data
- Generates rich-format reports exported to Google Sheets tabs
- Plain text format for logs, Slack format for notifications
- Novelty detection (new/resurgent apps) and trend velocity via Turso DB
- Cross-region correlation analysis
- Unicode-aware normalization (diacritics removal) consistent with database.py

**database.py** - Turso (SQLite cloud) integration:
- Tables: `trends` (all scraped data), `apps_seen` (novelty tracking), `run_metrics`, `app_registry` (identities), `opportunity_history`, `term_history` (these last three never expire)
- `_normalize_title()` - Unicode-aware normalization with diacritics removal, suffix stripping
- Novelty detection: tracks first-seen apps, resurgent detection (>7 days gap)
- Velocity tracking: prefix-match LIKE queries to avoid false positives
- Weekly queries: top by country, new apps, cross-market (3+ countries), week comparison
- Optional — system continues working without Turso (Google Sheets only)
- ALWAYS connect with `remote_only=True` from GitHub Actions flows (main, digest, weekly). The embedded replica downloads the whole DB on every run and exhausts the free plan's 3 GB/month of syncs by day ~9, which blocks Turso until next month. Idle remote connections are reopened automatically (`conn` property)

**digest.py** - Daily digest (07:00 UTC cron, ~9h Madrid):
- Consolidates the full PREVIOUS UTC day's runs (default date = yesterday, not today — the day is only fully closed by 07:00 UTC the next morning)
- Outputs three formats from one `fetch_digest_data()` call: HTML (`logs/digest_YYYY-MM-DD.html`, ephemeral artifact), Markdown (`reports/digest_YYYY-MM-DD.md`, private archive only), and Slack Block Kit (`build_slack_digest_blocks()`, sent via `notify_slack_success()` to a private channel — never the public repo)
- Sections: volume comparison (vs day before), top apps (up to 25, capped per-format for display), new apps, region activity, casino/betting demoted to its own section (reuses `report_generator.CASINO_PATTERNS`)
- `get_today_top_apps()` (database.py) deduplicates space-collapsed name variants ("789 Bingo" == "789bingo") after over-fetching from SQL, mirroring `report_generator._get_base_app_name`
- `country_health()`: countries with no data or under a quarter of their median, in the digest and as `::warning::`
- On Sundays (checked against the reported date, not the run date): also generates weekly report and triggers tab cleanup
- `--weekly` flag to force weekly report; `--preview-slack` to render Slack blocks to `logs/slack_blocks_preview.json` without sending/connecting live
- Degrades cleanly if Turso is unreachable: emits a "modo degradado" digest and still updates the README status
- `reports/` is gitignored (public repo): the workflow copies it to the private archive repo

**app_identity.py** - From a search to a concrete app:
- `parse_query()` splits a search into app name + intents (old version, pc, mod, "uptodown"...) + requested versions. Handles localized filler words and Cyrillic homoglyphs
- `Resolver.resolve()`: name → Google Play → package → Uptodown listing by package. Uptodown's search is fuzzy and always returns something, so a result only counts if the package matches (or, for apps not on Google Play, the exact name with no ambiguity)
- Statuses: `en_uptodown`, `falta` (free on Play, never had a listing), `desactivada` (its address redirects elsewhere: DMCA or other reason; or no download), `de_pago` (cannot be published: Minecraft, Geometry Dash), `externa`, `ambigua`
- `LookupFailed` means "could not check", never "not there"

**opportunities.py** - What the content team should do (runs inside the digest job):
- Groups all variants of an app, scores the trend and picks an action: AÑADIR, ACTUALIZAR, POTENCIAR, VIGILAR
- Windows count days WITH data, not calendar days, so a monitor outage does not make everything look new
- Growth and novelty are compared inside each country (`Volumes`): widening or losing a country does not move the rest
- `merge_variants()` only joins a name to an app when the extra words do not change what it is ("minecraft bedrock"). "free fire proxy server" is something else: it stays separate, shown as related
- Every day's recommendations are stored with their signals in `opportunity_history` (never purged) and the `Historial` tab; `track_record()` logs how many lasted
- Identities live in Turso table `app_registry`; known names are not searched again (`TTL_DAYS`), sure ones are only refreshed
- Sheets tabs `Oportunidades`, `Identidades` and `Países` are rewritten daily, but the team's input is read first: `Decisión` ("descartar" hides the app) and `Fijar` = sí (the row overrides the monitor)
- Weights of `trend_score()` come from a backtest on Aug-Nov 2026: top 10 new apps still alive 2-4 weeks later 39% vs 10% for the old "new today" list. Re-run a backtest before changing them
- Failures never break the digest; they show up as `::error::` in the run

**review.py** - Second opinion on doubtful names (manual or by an agent, NEVER in GitHub Actions: it prints app names):
- `pending` lists names the listings cannot settle; `apply` stores verdicts in the identity's `review` field
- Precedence: team's `Fijar` > review > automatic patterns. A proposed package is verified before saving
- `official_url` without `risk` turns an app outside Google Play into AÑADIR (open source tools, own websites)

**term_history.py** - Permanent memory of every term (`trends` is purged at 180 days, this is not):
- Table `term_history`: one row per term and month (days seen, countries, queries, versions). The digest rewrites the current and previous month from `trends`, so reruns and lost days fix themselves
- What a term IS lives in `app_registry` under the same key (`parse_query().key`), with its review, sources and status changes. `opportunities.Known.describe()` reads it without any external lookup; every scan report has it in the columns "Qué es" and "Ficha"
- A term that comes back is not new: `back_since` gives the last time it was seen
- `python term_history.py show "name"` prints everything known; `rebuild` recreates it from Sheets (run it after changing `parse_query()`, keys may move). Never in GitHub Actions

**turso_http.py** - Turso over HTTP where `libsql` cannot be installed (Windows, recent Python). Used automatically

**weekly_report.py** - Weekly HTML report:
- Top 10 apps per market (20 countries), new apps by region, cross-market trends (3+ countries)
- Week-over-week comparison: volume, new apps, region breakdown with change percentages
- Triggered by digest.py on Sundays or via `--weekly` flag
- Output: `logs/weekly_YYYY-MM-DD.html`

**main.py** - Orchestration:
- Config validation with fail-fast before scraping
- Iterates region-first, then the terms due in that country
- `terms_due()`: 4h terms always run; 24h terms run when their last rows are older than `DAY_TERM_HOURS`, so a lost or empty morning run is recovered in the afternoon
- Incremental scraping and export per combination
- Structured JSON metrics logged and saved per run
- Error breakdown by type in final summary

### GitHub Actions Workflow

Runs 11 times daily (5 groups × 2 runs + 1 digest), staggered ~2h25min apart:
- 00:00, 12:00 UTC → group_1 (WW, IN, US, BR)
- 02:25, 14:25 UTC → group_2 (ID, MX, PH, GB)
- 04:50, 16:50 UTC → group_3 (AU, VN, DE, RU)
- 07:15, 19:15 UTC → group_4 (TH, FR, IT, CO)
- 09:40, 21:40 UTC → group_5 (JP, TR, RO, NG)
- 07:00 UTC → digest (consolidates the day BEFORE; weekly report if that day was a Sunday)

What each run searches depends on `config.SCAN_PLAN` and `main.terms_due()`. `SCAN_SLOT=am|pm` (set by the workflow) is the scheduled run, NOT the actual start time: GitHub starts crons hours late (median ~4.5h). It only matters when Turso is down. Every run has its own cron line.

**Public logs:** the repo is public, so Actions logs and artifacts are too. Report content and app names are not logged when `GITHUB_ACTIONS=true` (`config.LOG_REPORT_CONTENT`), and only `trends_*.log` / `metrics_*.json` are uploaded. Never log titles.

**Sheets write failures:** failed rows are retried once at the end of the run; if any row or the `Inf_` report still cannot be written, the run exits 1 (red run, issue, Slack).

**Keepalive:** GitHub disables scheduled workflows after 60 days without commits (it killed the project in May and November 2026). The digest job's "Commit status (keepalive)" step commits daily even if the digest fails or nothing changed; the watchdog opens an issue if the last commit is older than 4 days. `tests/test_keepalive.py` runs that step's real script against a local repo — keep it passing. A green run is not proof of health: check that the bot's daily commit exists.

Group detection uses `github.event.schedule` for deterministic cron-to-group mapping (immune to GitHub Actions scheduling delays).

On failure: Creates GitHub Issue automatically (with dedup, max 1 per 24h) + optional Slack notification.
On success: Auto-closes any open `scraping-failure` issues.

### Current Status (2026-12-16)

Stopped from Nov 14 to Dec 16, 2026 (`disabled_inactivity`) and re-enabled after fixing the keepalive commit, the Turso sync quota burn and the tier/cron-delay bug. Google Sheets has the full history except the gaps May 15 – Jul 7 and Nov 15 – Dec 16. Turso was backfilled from Sheets on Dec 16 (Jul-Nov, rows with `run_group='backfill'`); nothing older than July because of the 180-day retention. Do NOT run `migrate_to_turso.py`: it would duplicate every row.

**Deployment timeline:**
- Feb 13: Territory scaling (12→20 regions, 3→5 groups)
- Feb 18: Localized keywords per country (12 countries with extra terms in local language)
- Feb 20: Dual timeframe — localized terms switched to 24h window (`now 1-d`) for better data yield
- Mar 6: Removed 6 dead localized keywords (FR, IT, DE, JP, CN, RO), replaced CN with CO (Colombia)
- Mar 12: Turso DB integration, novelty detection, HTML reports, velocity tracking, daily digest
- Mar 16: Fixed deterministic group detection (github.event.schedule), velocity query precision, normalization consistency, weekly report, tab cleanup
- Dec 16: Keepalive always commits, main.py on remote Turso, one cron per run with am/pm slot
- Dec 16: Opportunities (Uptodown/Google Play cross-check, identity registry, backtested score)
- Dec 17: Per-country scan plan and health alert (replaces the frequency tiers), daily history, country ranking, second review

**Localized terms:** see `config.SCAN_PLAN`

Topics extraction is disabled (PyTrends bug). Interest Over Time is disabled.
Only Related Queries (Top + Rising) are active.

## Configuration

Environment variables (in `.env`):
- `GOOGLE_SHEET_ID` - Target spreadsheet ID
- `GOOGLE_CREDENTIALS_PATH` - Path to service account JSON
- `PROXIES` - Optional comma-separated proxy list
- `TURSO_DATABASE_URL` - Turso database URL (optional)
- `TURSO_AUTH_TOKEN` - Turso authentication token (optional)

GitHub Secrets required:
- `GOOGLE_CREDENTIALS` - Full JSON content of service account
- `GOOGLE_SHEET_ID` - Spreadsheet ID
- `SLACK_WEBHOOK_URL` - Optional for failure notifications
- `TURSO_DATABASE_URL` - Turso database URL
- `TURSO_AUTH_TOKEN` - Turso auth token

## Rate Limiting

Google Trends aggressively rate-limits. The system handles this via:
1. `RATE_LIMIT_SECONDS` (200s) between normal requests
2. Exponential backoff on 429 errors, capped at `MAX_BACKOFF_SECONDS` (180s)
3. `MAX_RETRIES` = 2 (3rd retry rarely succeeds based on production data)
4. Session re-initialization after each retry
5. Country group distribution (5 groups × 2 runs/day = 10 runs) to reduce request density
6. User-agent rotation (20 different browsers/OS combinations)
7. Random jitter (±5%) on rate limit delays
8. Staggered cron schedules (~2h25min apart) to avoid collisions

## Development Workflow

**CRITICAL: Always push changes to GitHub after local testing**

When making changes to the scraper logic:

1. **Make changes locally** in the `trends_monitor/` directory
2. **Test with mock scraper** to verify logic without hitting Google API:
   ```bash
   python test_mock_scraper.py  # Verifies extraction logic
   python test_user_agents.py   # Verifies user-agent rotation
   ```
3. **ALWAYS commit and push** changes to GitHub after successful mock tests:
   ```bash
   git add .
   git commit -m "Description of changes"
   git push origin main
   ```
4. GitHub Actions will pick up the changes and run with the new code

**Why this matters:**
- GitHub Actions runs the actual scraping on schedule
- Local changes won't be used by GitHub Actions until pushed
- Mock tests prove the logic works without using API quota
- Keeping local and GitHub in sync prevents confusion
