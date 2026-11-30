# Ads Archiver: Build Spec

Status: approved Nov 28 2026 (decisions in section 10). v1 is built; first live run pending setup (see README).

## 1. Goal

Archive competitor education ads from the Meta Ad Library into the Notion **Competitor Ad Archive** every day, with full text and permanent copies of images and video, without Claude moving the data.

Today Claude does the scrape, download, upload and row creation by hand. That caps archiving at about 10 ads a day before usage gets expensive (the Nov 27 backfill of 95 ads took ~190 separate upload calls plus retyping every ad's text). This app does the mechanical part with plain code. Claude's daily scan then only reads what was saved and writes the analysis.

### Success criteria

- Every relevant ad from the daily scan lands in Notion the same day, with Media attached, Body Text complete, and no duplicate rows.
- Apify spend stays at or under $0.40 per run (Nov 27 actual: $0.238 for 466 ads).
- No AI calls in the pipeline. Cost per day = Apify only.
- A failed run is visible (GitHub emails the repo owner) and never half-writes a row.

### Out of scope (v1)

- Any UI. Notion is the UI.
- Analysis, summaries, notifications to Stephanie (stays with the Claude scheduled task).
- Non-Meta ad sources other than Google (TikTok). Google Ads Transparency was added Nov 30 2026 as the `google_organizations` subset kind.
- Editing or deleting existing Notion rows. The app only creates rows.

## 2. Architecture

```
GitHub Actions (daily cron)
  └─ python -m adsarchiver run
       1. Apify: start run, poll, fetch dataset          (api.apify.com)
       2. Normalize + filter + collapse duplicates       (local)
       3. Skip Ad IDs already in Notion                  (api.notion.com)
       4. Download media immediately                     (*.fbcdn.net)
       5. Upload files to Notion                         (api.notion.com)
       6. Create one row per ad, Advertiser linked       (api.notion.com)
       7. Write run summary (Notion row + Actions log)

Claude daily scan (existing scheduled task, rewritten in phase 2)
  └─ reads rows where Captured = today → doc update + push notification
```

Runner: GitHub Actions in `smschmit/adsarchiver`. Free at this volume (one ~5–10 min job a day). Alternative considered: Apify scheduled task with a custom actor. Rejected for v1 because Actions keeps code, config, logs and secrets in one place and Stephanie already has the repo.

## 3. Tech choices

- Python 3.12, `requests`, `pyyaml`. No SDKs (both APIs are simple REST and the SDKs lag Notion's file-upload and data-source endpoints).
- Notion API version `2025-09-03` (data sources + file uploads).
- Tests: `pytest` with recorded fixtures (a real Nov 27 dataset, scrubbed to ~30 ads).

## 4. Repository layout

```
adsarchiver/
  config.yaml                  # search terms, filters, tags, limits (Stephanie edits this)
  adsarchiver/
    __main__.py                # CLI: run [--dry-run] [--dataset id] [--input-file f] [--date d]
    pipeline.py                # orchestration + run summary
    apify.py                   # start run (once), poll, fetch items
    normalize.py               # raw item -> Ad dataclass
    filters.py                 # education filter, block/allow lists, relevance tags
    dedupe.py                  # version collapse + existing-ID/hash check
    media.py                   # download, sniff real file type, size checks
    notion.py                  # file uploads, row creation, org lookup (create-only client)
    http.py                    # retries + rate limiting
    models.py config.py
  tests/
    fixtures/sample_items.json # real Nov 27 items + edge cases
    fixtures/nov27_pages.json  # all 206 Nov 27 advertisers with Meta page categories
  .github/workflows/daily.yml
  docs/BUILD_SPEC.md
  README.md                    # setup steps for Stephanie
```

## 5. Configuration (`config.yaml`)

All tunables live in [`config.yaml`](../config.yaml): Apify input (search terms, country, `maxAds`, `onlyAdsNewerThan: yesterday`), the $0.40 cap (the loader refuses anything over $1.00), archive limits (`max_ads_per_run: 200`, `max_file_mib: 200`), the three Notion data source IDs, filter lists and tag patterns. Patterns are case-insensitive regexes; `(?-i:...)` makes one case-sensitive (used for SAT/ACT/AP/STEM so "sat down" doesn't count).

## 6. Secrets

Stored as GitHub Actions repository secrets, never in code or config:

| Secret | Where to get it | Scope needed |
|---|---|---|
| `APIFY_TOKEN` | Apify Console → Settings → API & Integrations | Run actors, read datasets |
| `NOTION_TOKEN` | notion.so/profile/integrations → new internal integration | Read + insert content; shared with **Competitor Ad Archive** and **Organizations** only |

The integration must be explicitly connected to both databases (database ⋯ menu → Connections). It needs no update or delete capability for v1; if Notion forces "update content" on for inserts, that's acceptable but the code never calls update/delete endpoints.

Repo should stay private.

## 7. Pipeline detail

### 7.1 Apify

1. `POST /v2/acts/automation-lab~facebook-ads-library/runs?maxTotalChargeUsd=0.40` with `input` from config.
2. Poll `GET /v2/actor-runs/{id}` every 20 s, timeout 20 min.
3. If status is `SUCCEEDED`, or `ABORTED`/`TIMED-OUT` because of the charge cap, fetch whatever is in the dataset and continue (mark summary `partial: true`). Never start a second run.
4. `GET /v2/datasets/{datasetId}/items?clean=true&fields=...&limit=500&offset=n` until empty. Fields: `adArchiveId, adLibraryUrl, pageName, pageUrl, pageId, pageLikeCount, startDate, title, bodyText, linkUrl, ctaText, displayFormat, collationCount, platforms, videoUrls, videoPreviewUrls, imageUrls`.
5. Record `usageTotalUsd` from the run object for the summary. Fallback estimate: $0.005 + $0.000575 × items.

### 7.2 Normalize

Map each item to:

```python
@dataclass
class Ad:
    ad_id: str            # adArchiveId
    page_name: str
    page_url: str | None
    headline: str | None  # title
    body: str             # bodyText, whitespace-trimmed, never truncated
    cta: str | None
    landing_url: str | None
    library_url: str      # adLibraryUrl or https://www.facebook.com/ads/library/?id={ad_id}
    started: date | None  # startDate; accept epoch seconds or ISO
    format: Literal["Video", "Image", "Carousel"]
    platforms: list[str]  # mapped, see below
    media: list[MediaRef] # ordered: poster then video, or images in order
    version_count: int    # collationCount, default 1
```

- Format: any `videoUrls` → Video; more than one image → Carousel; else Image. (Use `displayFormat` when present and it agrees; log disagreements.)
- Platforms: `FACEBOOK→Facebook, INSTAGRAM→Instagram, MESSENGER→Messenger, WHATSAPP→WhatsApp, THREADS→Threads, AUDIENCE_NETWORK→Audience Network`. Drop unknowns with a log line.
- Ads with empty body and no media are dropped.

### 7.3 Filter (no AI)

The keyword search returns junk (short-drama apps, gyms, beauty, job recruiting, scams). Rules, in order:

The strongest signal turned out to be Meta's own **page category** (`pageCategories`, e.g. "Education Service", "Movie", "Martial Arts"), so the rules use it first:

1. `blocklist_pages` → drop. `allowlist_pages` → keep.
2. Page name matches a junk pattern (drama/reels/novel apps, Yelp) → drop.
3. Only non-education categories (Movie, Gym, Martial Arts, Restaurant…) → drop.
4. Ad text matches an exclusion (NCLEX/nursing, LSAT, BCBA, real estate, med school, teacher recruiting, therapist CEUs) → drop.
5. Has an education category and no excluded one → keep.
6. Otherwise keep only if the ad text itself is clearly education (tutoring, SAT/ACT/AP as capitalized acronyms, homeschool, college admissions, EF, study skills, STEM, core math/science subjects). This rescues vague categories like The Princeton Review ("Local business") and stops gyms that also list "School".
7. Anything still unmatched is dropped and listed in the run summary's **Unrecognized Pages** so the lists can be tuned.

Checked against all 206 Nov 27 advertisers: every advertiser kept by hand that day is kept, and the drama apps, gyms and martial arts pages are dropped.

Each kept ad also gets **relevance tags** (the Notion **Tags** field) from simple pattern matches: `AP/STEM`, `EF/study skills`, `Boston/MA/NY`, `homeschool group`, `guarantee`, `January start`, `founding/limited spots`, `price:$N`. Also `Test prep` and `Admissions`. These are hints for Claude's scan, not decisions. Every education ad is archived regardless of tags (decision 1); tags only set the order, most-tagged first.

### 7.4 Dedupe

1. **Existing rows:** query the archive data source for all `Ad ID` values (paginate 100/page; fine into the tens of thousands). Skip matches.
2. **Version collapse** (when enabled): group by Meta's `collationId` (Meta's own grouping of versions of one ad), then merge groups with the same **Creative Hash** (`sha1(advertiser + normalized body)[:16]`). Archive one representative per group (earliest start date), set **Versions** to the larger of the group size and Meta's `collationCount`, and list the other Ad IDs in Notes. This handles cases like eCare's 31 identical versions on Nov 27.
3. Skip a group if any of its Ad IDs is already in the archive (including IDs listed in Notes) or its Creative Hash is. That stops the same creative being re-archived under a new ID.

### 7.5 Media

- Download in the same job right after fetch. fbcdn links expire within days.
- Each ad gets its own temp directory. Filenames: `{advertiser-slug}_{ad_id}_{poster|video|image1..n}.{ext}`.
- Detect type from magic bytes, not the URL: JPEG → `image/jpeg`, PNG → `image/png`, WebP → `image/webp`, MP4 → `video/mp4`. Upload with the real type (no conversion; Nov 27 found 12 "jpg" links that were PNGs).
- Retry each download 3× with backoff. If all media for an ad fail, still create the row with text and note `media download failed`.
- Files over `max_file_mib` are skipped and noted.

### 7.6 Notion writes

**File upload** (per file):
- ≤ 20 MiB: `POST /v1/file_uploads` (`mode: single_part`) → `POST /v1/file_uploads/{id}/send` multipart.
- > 20 MiB: `mode: multi_part`, 10 MiB parts, then `/complete`. (Requires a paid Notion plan; the Nov 27 uploads worked at this size so the workspace qualifies. Free plans cap files at 5 MiB.)
- Attach to a row within the hour (Notion expires unattached uploads).

**Row creation**: `POST /v1/pages` with `parent: {type: "data_source_id", data_source_id: ...}`.

| Property | Type | Value |
|---|---|---|
| Ad | title | `{short advertiser}: {headline or first 6 words of body}` (max 100 chars) |
| Advertiser | relation | matched Organizations page, else empty |
| Format | select | Video / Image / Carousel |
| Media | files | `{type: file_upload, file_upload: {id}}`, poster first then video, or images in order |
| Headline | rich_text | headline |
| Body Text | rich_text | full body, split into ≤ 2000-char text objects (Notion limit; 100 objects max) |
| CTA | rich_text | cta |
| Landing URL | url | landing_url |
| Ad Library URL | url | library_url |
| Ad ID | rich_text | ad_id |
| Started | date | started |
| Platforms | multi_select | mapped list |
| Status at Capture | select | Active |
| Captured | date | run date (America/New_York) |
| Tags | multi_select | relevance tags (7.3) |
| Versions | number | versions running at capture |
| Source | select | Auto |
| Creative Hash | rich_text | 7.4 |
| Notes | rich_text | `[Advertiser name if unlinked] · Auto-archived by daily scan · Also running as N other version(s): … · Media issues: …` |

**Advertiser matching**: at run start, load all Organizations rows (`Name`, `Facebook URL`). Match on normalized Facebook page URL or page ID first, then exact case-insensitive name. No fuzzy matching in v1. Never create Organizations rows.

**Rate limits**: client-side throttle to 3 requests/s; on 429 honor `Retry-After`; on 5xx retry 3× with backoff. Expected load: ~3 calls per image, 1 per row, so a 100-ad day ≈ 400 calls ≈ 2–3 minutes.

**Atomicity**: upload all of an ad's files first, then create the row. If row creation fails, log it and move on; the unattached uploads expire on their own. Rerunning the job is safe because of the Ad ID check.

### 7.7 Run summary

- Printed to the Actions log and saved as a workflow artifact (`summary.json`): run date, Apify run ID, cost, partial flag, items fetched, kept, dropped (with unrecognized page names), collapsed, already archived, archived (ad ID, advertiser, title, Notion URL, tags), file failures.
- One row in the **Ad Scan Runs** Notion database (created Nov 28, data source `426978aa-a73a-8126-90a8-000beb9a9959`), written even when the run fails, so Claude's scan can read cost, counts and the archived list without GitHub access.

## 8. Scheduling

**Update Nov 28 (scans):** all Meta scraping now runs through this app. `config.yaml` lists **scans** (name, UTC `when`, `check: [subsets]`, optional `until`) and **subsets** (`keywords`, `organizations` filtered by Competitor/Notes/names, or `pages`). The workflow has one cron per scan and passes `github.event.schedule` as `--when`; manual runs pass `--scan`. Page subsets use the actor's `pageUrls` input in batches of 20, one capped run per batch, never retried, with a per-scan total cap. Account-subset ads skip the education filter (blocklist only). The Ad Scan Runs row title is `<date> <scan name>`, and its page body lists each page checked with its active-ad count (a count equal to `maxAds` means at least that many). This replaces the Meta scraping in Claude's weekly competitor refresh and Black Friday weekend checks. The original design follows.

`.github/workflows/daily.yml`:

- `cron: "17 11 * * *"` (6:17am ET in winter, 7:17am in summer; GitHub cron is UTC only).
- `workflow_dispatch` with inputs `dry_run` and `backfill_dataset_id` for manual runs.
- `timeout-minutes: 30`, `concurrency: adsarchiver` so two runs never overlap.
- Failure → GitHub's default email to the repo owner.

Claude's daily scan should be moved to run after this (e.g., 9am ET).

## 9. Modes

- `run`: full pipeline.
- `dry-run`: everything except Notion writes. Prints the rows it would create and saves media locally. Used for testing and filter tuning.
- `backfill --dataset <id>`: skip the Apify run and process an existing dataset (useful for the Nov 26–27 datasets, as long as their media links still work).

## 10. Decisions (approved Nov 28)

1. **Archive scope:** every education ad that passes the filter, duplicate versions collapsed.
2. **Notion schema:** added `Tags`, `Versions`, `Source` and `Creative Hash` to Competitor Ad Archive.
3. **Run log:** created the **Ad Scan Runs** database next to the archive.
4. **Runner and time:** GitHub Actions, daily at 6:17am ET. Claude's scan moves to after it.

## 11. Phase 2: Claude scan rewrite

Once the app has run cleanly for 3 days, change the daily ed-ads scheduled task to:

1. Query the archive for `Captured = today` (and the Scan Runs row if it exists).
2. Compare advertisers against prior days and the project doc.
3. Append the daily section to the project doc, naming each archived ad (per Stephanie's Nov 27 request).
4. Send the push notification.
5. Propose blocklist/allowlist changes as a pull request on this repo when the summary shows junk or misses.

No Apify calls, downloads or uploads from Claude.

## 12. Build plan

| Step | Work | Verification |
|---|---|---|
| 1 | Scaffold repo, config, CLI, normalize + filters + dedupe with tests against the Nov 27 fixture | Filter keeps the 57 advertisers Claude kept on Nov 27, ±a few to review by hand |
| 2 | Apify client | Live run with `maxAds: 5`, cost < $0.05 |
| 3 | Notion client (uploads, rows, org lookup) | `dry-run` then a 3-ad live run into the archive; check rows by eye |
| 4 | Workflow + secrets + README setup steps | Manual `workflow_dispatch` run succeeds |
| 5 | Daily cron on for 3 days | Compare against Claude's own scan for the same days |
| 6 | Phase 2 scan rewrite | Scan usage drops; notification still names archived ads |

Stephanie's setup time: ~15 minutes (create the Notion integration and connect it to two databases, copy the Apify token, add both as GitHub secrets).

## 13. Risks

- **Actor changes or breaks.** automation-lab is a third-party actor; field names could change. Mitigation: normalize.py fails loudly on missing required fields; pin the actor build tag once stable.
- **Filter misses or junk.** Rules-based filtering will be imperfect. Mitigation: summary lists unrecognized pages; Claude proposes list updates.
- **Archive growth.** Hundreds of rows a week. Mitigation: duplicate collapse; Notion views filtered by Tags/Captured.
- **Meta ToS.** Ad Library content is public, and archiving for internal competitive research is the same use Claude does today. Not republished.
- **Storage limits.** Video uploads count against Notion workspace storage. Paid plans have no hard cap per workspace, but check if many video ads accumulate.
