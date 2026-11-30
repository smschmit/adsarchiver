# Ads Archiver

This saves competitor education ads from the Meta Ad Library and the Google Ads Transparency Center into the Notion **Competitor Ad Archive**, on a schedule you set in `config.yaml`. Each ad gets its full text and permanent copies of its images and video. Each run adds a summary row to **Ad Scan Runs** in Notion. For account checks, that row's page body lists every page checked and how many active ads it had.

There's no AI in this job. It costs only the Apify runs, each one hard-capped. All Meta ad scraping happens here. Claude's scheduled tasks read what this saved and write the analysis.

Design details: [docs/BUILD_SPEC.md](docs/BUILD_SPEC.md).

## One-time setup (about 15 minutes)

### 1. Notion connection

1. Go to **notion.so/profile/integrations** and create a new connection named `AdsArchiver` in **Boston Private Tutors Workspace**, with **API token** as the authentication method.
2. In its access settings, turn on **Read content** and **Insert content**. It doesn't need update, delete, comments or user info.
3. Copy the token.
4. Give it access to the **Organizations** page (HQ → All The Databases (that are private) → Organizations). Either use **Access → Edit access** on the connection and search for "Organizations", or open that page in Notion and go to **⋯ → Connections → AdsArchiver**. That covers **Competitor Ad Archive**, **Ad Scan Runs** and the **Organizations** database. If this step is skipped, runs fail with "Could not find database… shared with your integration".

### 2. Apify token

In the Apify Console go to **Settings → API & Integrations** and copy your **Personal API token**.

### 3. GitHub secrets

In this repo on GitHub, go to **Settings → Secrets and variables → Actions → New repository secret** and add:

| Name | Value |
|---|---|
| `APIFY_TOKEN` | the Apify token |
| `NOTION_TOKEN` | the Notion integration secret |

### 4. Test it

1. Go to **Actions → Daily ad archive → Run workflow**. Leave **Dry run** ticked and click **Run workflow**.
2. Optional: put `INTgOqihOchkj6uWz` (the Nov 27 dataset) in **dataset** so the test reuses old data instead of paying for a new Apify run.
3. When it finishes, open the run and read the last lines of the **Archive ads** step. They list what it would have saved. Nothing gets written to Notion.
4. Run it again with **Dry run** unticked. Check the new rows in Competitor Ad Archive and the row in Ad Scan Runs.

The schedule only runs from the repo's **default branch**, so the code needs to be on that branch.

## Everyday use

### Scans: when to run and what to check

Each scan in `config.yaml` says only two things: **when** it runs and **which subsets** of accounts it checks.

```yaml
scans:
  - name: Weekly competitors
    when: "13 14 * * 0"        # Sun 9:13am ET (UTC cron)
    check: [all_competitors]
```

The subsets you can check:

| Subset | What it checks | Apify runs |
|---|---|---|
| `keyword_search` | The daily search terms across all advertisers, filtered to education ads | 1 (cap $0.40) |
| `all_competitors` | Every Organizations row with **Competitor** ticked and a Facebook URL | 1 per 20 pages (cap $0.25 each) |
| `core_watchlist` | Competitors whose Notes say "Metricool watchlist" and "Core" | 1 per 20 pages |
| `google_competitors` | Google ads for every Organizations row with **Competitor** ticked and a **Website**, shown in the last 7 days | 1 for all domains (cap $0.75) |
| any you add | `kind: organizations` narrowed by `competitor`, `notes_contains` or `names`; or `kind: pages` with a list of Facebook URLs | 1 per 20 pages |

The **Weekly competitors** scan checks both `all_competitors` (Meta) and `google_competitors` (Google) in the same run, Sunday 9:13am ET.

Google ads are matched to their Organizations row by website domain, so ads placed by franchisees, founders or agencies still link to the right competitor. The Google account name is kept in Notes. Status at Capture is Active if Google last showed the ad in the week before the run. Many Google search ads only exist as a picture, so the scan reads the text out of the image (OCR). OCR makes this run slow, about an hour for 300 ads, and can misread map-style ads. The OCR text is tidied before it is saved (adsarchiver/ocr_clean.py): logo characters in front of the advertiser's name or display URL, expand arrows and "+4" counters, icons and rating stars read as letters, and words split at a line break are removed or fixed, and a misread advertiser name is corrected ("IlvyWise" → "IvyWise"). Sitelinks, review summaries, display URLs, "Top pages" lists, ratings, prices and promotions are kept, and garbled passages are left as read. Images are uploaded like Meta media. For video ads only the thumbnail is uploaded (Google's video links only work for the scraper itself), with the YouTube link in Notes when there is one.

Ads from account subsets are all archived (they're accounts you picked). Only the blocklist applies to them. The education filter applies only to keyword search.

**To add or change a scan:** edit `config.yaml`, and copy its `when` line into `.github/workflows/daily.yml` under `schedule:`. The tests fail if the two don't match. Use `until: YYYY-MM-DD` for one-off dates so they don't repeat next year. A scan's total Apify spend is capped by `max_charge_per_scan_usd` ($1.50).

**To run a scan now:** **Actions → Daily ad archive → Run workflow**, then type the scan name.

### Running on time

GitHub often starts scheduled runs late, sometimes by hours (the first scheduled run, due 6:17am ET on Nov 28, started at 1:54pm). Two things handle this:

- **A late run keeps the right date.** A scheduled run is dated by when it was due, not when it started, so a run that slips past midnight still counts as the day it belonged to.
- **No scan runs twice for the same day.** Before starting, a scheduled run checks Ad Scan Runs for that day's row (for example `2026-11-28 Daily keyword search`). If the row is there, it stops without starting Apify. A failed run counts too, so a failure isn't retried automatically.

That makes it safe to add a punctual outside scheduler and keep GitHub's schedule as a backup. Whichever starts first does the scan. The other does nothing.

**To set up the outside scheduler** (any service that can send a timed web request, such as cron-job.org):

1. On GitHub, create a fine-grained personal access token limited to this repo, with only **Actions: Read and write**.
2. For each scan, add a job at the same UTC time as its `when` line that sends:
   - `POST https://api.github.com/repos/smschmit/adsarchiver/actions/workflows/daily.yml/dispatches`
   - Headers: `Authorization: Bearer <token>`, `Accept: application/vnd.github+json`
   - Body: `{"ref": "<default branch>", "inputs": {"when": "17 11 * * *", "dry_run": "false"}}`
3. When you add or change a scan, update the outside scheduler as well as `config.yaml` and `daily.yml`.

### Other changes

- **Change search terms or filters:** edit `config.yaml`. The block and allow lists take exact page names, for when an advertiser is wrongly kept or dropped.
- **Failures:** GitHub emails you if a run fails. The Ad Scan Runs row also shows status (Succeeded / Partial / Failed), errors and a link to the log.
- **Reprocess an old Apify dataset:** use **Run workflow** and fill in **dataset**. It doesn't start a new Apify run, but Facebook media links expire after a few days, so older datasets may come back text-only.

## What it never does

- It never edits or deletes Notion rows. It only creates new ones.
- It never retries an Apify run, and every run has a hard cost cap. A scan's total spend is capped too.
- It never creates Organizations rows. Unmatched advertisers go in Notes.

## Local development

```bash
pip install -r requirements.txt pytest
python -m pytest -q
python -m adsarchiver run --dry-run --no-media --input-file tests/fixtures/sample_items.json
```
