# Ads Archiver

Every morning this saves competitor education ads from the Meta Ad Library into the Notion **Competitor Ad Archive**. Each ad gets its full text and permanent copies of its images and video. A summary row goes into **Ad Scan Runs** in Notion.

There's no AI in this job. It costs only the Apify run, capped at $0.40 a day (usually about $0.25). Claude's daily scan reads what this saved and writes the analysis.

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

The daily schedule (6:17am ET) only runs from the repo's **default branch**, so the code needs to be on that branch.

## Everyday use

- **Change search terms or filters:** edit `config.yaml`. The block and allow lists take exact page names, for when an advertiser is wrongly kept or dropped.
- **Failures:** GitHub emails you if a run fails. The Ad Scan Runs row also shows status (Succeeded / Partial / Failed), errors and a link to the log.
- **Reprocess an old Apify dataset:** use **Run workflow** and fill in **dataset**. It doesn't start a new Apify run, but Facebook media links expire after a few days, so older datasets may come back text-only.

## What it never does

- It never edits or deletes Notion rows. It only creates new ones.
- It never starts more than one Apify run per job, and it never raises the $0.40 cap.
- It never creates Organizations rows. Unmatched advertisers go in Notes.

## Local development

```bash
pip install -r requirements.txt pytest
python -m pytest -q
python -m adsarchiver run --dry-run --no-media --input-file tests/fixtures/sample_items.json
```
