# Source quality and extraction evaluation

The portfolio uses only the three fictional publishers configured in
config/sources.demo.yaml. Demo Wire, Tech Bulletin and Green Journal are
served by one loopback-only HTTP server. They have independent URL spaces
and UTC hourly schedules at minutes 00, 20 and 40 respectively (plus jitter).
The Guardian remains disabled in config/sources.yaml. Obtain permission
for crawling, storing and displaying a real publisher's content before
adding or enabling it. An RSS feed or a robots.txt allowance alone does not
establish permission to retain and display article text and images.

## Run a quality report

Use a migrated database and the appropriate environment file. For local
development use .env.demo; for the Windows portfolio preview use .env.preview.

```powershell
uv run --no-sync --env-file .env.preview python -m news_scraper.cli health-report --days 1
uv run --no-sync --env-file .env.preview python -m news_scraper.cli health-report --days 7 --format json
```

The command reads stored records without fetching, collecting or updating
articles. It can run while the single embedded scheduler is active. It
includes configured sources (even those without stored articles) and
historical sources no longer configured. The enabled flag comes from the
selected configuration, not inferred from the last collection outcome.

The report timestamps and rolling 1–90 day window use UTC. Each source
includes the existing health classification and reasons, stage outcome
rates, retries, currently stored article statuses, failed stage events, and
metadata coverage. Empty denominators are shown as N/A in text and null
percentages in JSON.

| Metric | Definition |
|---|---|
| Discovery, fetch, extraction, validation | Successful stage events / successful and failed stage events in the window; retries are separate |
| Duplicate rate | Skipped dedupe events / successful and skipped dedupe events |
| Article statuses | Current status of rows discovered within the window |
| Failed stage events | Count of failed stage events, grouped by stage; not unique failed articles |
| Metadata | Presence of a nonblank title, nonempty author list, publication date, and nonblank image metadata among currently extracted rows retrieved during the window |
| Freshness | Time since the last currently extracted article was retrieved, across all history |
| Health | Existing health thresholds; recent failed runs and consecutive failures may be outside the report window |

Metadata coverage only measures presence, not correctness or image
availability. The existing extraction completeness score is the fraction
of four field checks passed; it is not an accuracy probability.

## Labelled extraction evaluation

Five synthetic HTML samples and independently specified expectations are
under tests/fixtures/extraction/. The fixtures cover ordinary articles,
navigation/advertising noise, missing metadata, insufficient body text,
relative canonical URLs and duplicate content under a different canonical
address. The labels specify the expected title, author list, publication
day, canonical URL, image metadata, included/excluded body passages and
validation status. The duplicate pair must also produce the same content hash.

Run the labelled evaluation and report regression tests:

```powershell
uv run --no-sync pytest -v tests/test_extraction.py tests/test_quality.py tests/test_demo_publisher.py
```

Each labelled case is compared with the actual Trafilatura output; dates are
checked at day precision, not time-of-day precision. A passing case agrees with
all its tested labels. These small authored fixtures provide a regression
baseline, not a representative estimate of real-publisher extraction
accuracy. Collect a separately permitted, hand-labelled sample of actual
pages before making empirical claims about production accuracy.

## Daily Windows report

To automate the report without a second collector, use Windows Task Scheduler
(on the same PC as the database). First, run the JSON report command above
in the repository directory and ensure that it succeeds.

1. Find the full path to uv using `(Get-Command uv).Source`.
2. Open Task Scheduler and create a basic daily task (for example 09:00 local
   time). Use the same Windows user that owns the repository and configuration.
3. Select **Start a program**. Program: `powershell.exe`.
4. Set **Start in** to the absolute repository directory (no surrounding quotes).
5. In **Add arguments**, paste the following single line, replacing the
   example uv.exe path with the actual path from step 1. For the local demo,
   replace .env.preview with .env.demo. Do not paste passwords or tokens.

```powershell
-NoProfile -Command "& { $report = & 'C:\path\to\uv.exe' run --no-sync --env-file .env.preview python -m news_scraper.cli health-report --days 1 --format json; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; New-Item -ItemType Directory -Force data/reports | Out-Null; $day = [DateTime]::UtcNow.ToString('yyyy-MM-dd'); $report | Set-Content -Encoding UTF8 ('data/reports/health-' + $day + '.json') }"
```

Run the task manually once and check the result and
data/reports/health-YYYY-MM-DD.json. The task uses the repository configuration,
not a separate database. Reports remain in the ignored data directory and
should stay private. A new run on the same UTC date replaces that day's report.
If the PC is off, no report is produced until the task runs again; configure
Task Scheduler to run a missed task when available if desired.

Only configure a daily report after the environment file exists and the
database has been migrated. The report does not start the publisher, the API
or a standalone scheduler.
