# Ads Archiver: Build Spec

Status: draft for Stephanie's review (Nov 27 2026). Nothing here is built yet.

## 1. Goal

Archive competitor education ads from the Meta Ad Library into the Notion **Competitor Ad Archive** every day, with full text and permanent copies of images and video, without Claude moving the data.

Today Claude does the scrape, download, upload and row creation by hand. That caps archiving at about 10 ads a day before usage gets expensive (the Nov 27 backfill of 95 ads took ~190 separate upload calls plus retyping every ad's text). This app does the mechanical part with plain code. Claude's daily scan then only reads what was saved and writes the analysis.

### Success criteria

- Every relevant ad from the daily scan lands in Notion the same day, with Media attached, Body Text complete, and no duplicate rows.
- Apify spend stays at or under $0.40 per run (expected $0.25–0.30).
- No AI calls in the pipeline. Cost per day = Apify only.
- A failed run is visible (GitHub emails the repo owner) and never half-writes a row.

### Out of scope (v1)

- Any UI. Notion is the UI.
- Analysis, summaries, notifications to Stephanie (stays with the Claude scheduled task).
- Non-Meta ad sources (Google, TikTok).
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
  config.yaml                  # search terms, filters, limits (Stephanie edits this)
  src/adsarchiver/
    __main__.py                # CLI: run | dry-run | backfill --dataset <id>
    apify.py                   # start run, poll, fetch items
    normalize.py               # raw item -> Ad dataclass
    filters.py                 # education filter, blocklist, relevance tags
    dedupe.py                  # creative collapse + existing-ID check
    media.py                   # download, sniff type, size checks
    notion.py                  # file uploads, row creation, org lookup, rate limiting
    summary.py                 # run summary
  tests/
    fixtures/apify_2026-11-27.json
    test_normalize.py test_filters.py test_dedupe.py test_notion_payloads.py
  .github/workflows/daily.yml
  docs/BUILD_SPEC.md
  README.md                    # setup steps for Stephanie
```

## 5. Configuration (`config.yaml`)

```yaml
apify:
  actor: automation-lab/facebook-ads-library
  max_total_charge_usd: 0.40        # hard cap, passed on every run
  input:
    searchQueries: [tutoring, online tutoring, math tutor, SAT prep, ACT prep,
                    test prep, AP exam prep, college admissions consulting,
                    homeschool classes, executive function coaching,
                    STEM classes for kids, study skills]
    country: US
    activeStatus: active
    searchType: keyword_unordered
    sortBy: recent
    maxAds: 40                      # per query
    onlyAdsNewerThan: yesterday     # resolved to YYYY-MM-DD (America/New_York) at run time

archive:
  mode: all_education               # all_education | relevant_only (see 7.3)
  max_ads_per_run: 200              # safety valve, not a budget
  max_file_mib: 200                 # files above this are skipped and noted
  collapse_duplicate_versions: true

notion:
  archive_data_source_id: 424978aa-a73a-817f-9714-000b3997be67
  organizations_data_source_id: 302978aa-a73a-800f-8b65-000b10d2a160

filters:
  blocklist_pages: []               # exact page names never archived
  allowlist_pages: []               # always archived even if keywords miss
```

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

1. `blocklist_pages` → drop.
2. `allowlist_pages` → keep.
3. Exclude if page name or body matches the exclusion list (drama/novel/episode apps, fitness, martial arts, beauty/skincare, crypto/forex, hiring/"now hiring", NCLEX/BCBA/real estate license).
4. Keep if body, headline or page name matches the education list (tutor, tutoring, SAT, ACT, AP, PSAT, SSAT, ISEE, homeschool, admissions, college essay, executive function, study skills, STEM, coding for kids, math, physics, chemistry, calculus, test prep).
5. Otherwise drop, but list the page name in the summary under "dropped, unrecognized" so the blocklist/allowlist can be tuned.

Each kept ad also gets **relevance tags** (written into Notes, see 7.6) from simple pattern matches: `AP/STEM`, `EF/study skills`, `Boston/MA/NY`, `homeschool group`, `guarantee`, `January start`, `founding/limited spots`, `price:$N`. These are hints for Claude's scan, not decisions.

`archive.mode: relevant_only` restricts archiving to ads with at least one of the BPT tags. Default is `all_education`, since the marginal cost of archiving more is zero once Claude is out of the loop.

### 7.4 Dedupe

1. **Existing rows:** query the archive data source for all `Ad ID` values (paginate 100/page; fine into the tens of thousands). Skip matches.
2. **Creative collapse** (when enabled): group remaining ads by `page_name + sha1(normalized body)[:12] + first media URL path`. Archive one representative per group (earliest start date). Put the other Ad IDs in Notes: `Also running as N other versions: id1, id2, …`. This handles cases like eCare's 31 identical versions on Nov 27.
3. Also skip a creative whose body hash matches a row captured in the last 30 days for the same advertiser (prevents re-archiving the same ad under a new ID). Requires the creative hash in Notes or a new property (see 10).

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
| Notes | rich_text | `[Advertiser name if unlinked] · Auto-archived (daily scan) · tags: … · versions: N · hash: … · skipped files: …` |

**Advertiser matching**: at run start, load all Organizations rows (`Name`, `Facebook URL`). Match on normalized Facebook page URL or page ID first, then exact case-insensitive name. No fuzzy matching in v1. Never create Organizations rows.

**Rate limits**: client-side throttle to 3 requests/s; on 429 honor `Retry-After`; on 5xx retry 3× with backoff. Expected load: ~3 calls per image, 1 per row, so a 100-ad day ≈ 400 calls ≈ 2–3 minutes.

**Atomicity**: upload all of an ad's files first, then create the row. If row creation fails, log it and move on; the unattached uploads expire on their own. Rerunning the job is safe because of the Ad ID check.

### 7.7 Run summary

- Printed to the Actions log and saved as a workflow artifact (`summary.json`): run date, Apify run ID, cost, partial flag, items fetched, kept, dropped (with unrecognized page names), collapsed, already archived, archived (ad ID, advertiser, title, Notion URL, tags), file failures.
- **Phase 2 option:** also write one row to a small **Ad Scan Runs** Notion database so Claude's scan can read cost and counts without GitHub access. Needs a new database (Stephanie's approval).

## 8. Scheduling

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

## 10. Decisions for Stephanie

1. **Archive scope.** Default `all_education` (everything that passes the filter, duplicates collapsed) vs `relevant_only`. Recommendation: all_education, since cost no longer scales with count.
2. **Notion schema additions** (optional, would make dedupe and Claude's reads cleaner): `Creative Hash` (text), `Tags` (multi-select), `Versions` (number), `Source` (select: Auto / Manual). Without them, this info goes in Notes. Recommendation: add `Tags`, `Versions` and `Source`.
3. **Ad Scan Runs database** for run summaries (7.7). Recommendation: yes, small and useful for Claude's scan.
4. **Runner.** GitHub Actions (recommended) vs Apify schedule.
5. **Run time.** 6:17am ET proposed.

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
