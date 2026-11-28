"""CLI.

  python -m adsarchiver run                      # first scan in config.yaml
  python -m adsarchiver run --scan "Weekly competitors"
  python -m adsarchiver run --when "13 14 * * 0" # the scan with this cron (used by the scheduled workflow)
  python -m adsarchiver run --when "17 11 * * *" --skip-if-done  # skip if that day's run already exists
  python -m adsarchiver run --dry-run            # no Notion writes
  python -m adsarchiver run --dataset <id>       # reprocess an existing Apify dataset (no new run)
  python -m adsarchiver run --input-file x.json  # offline, from a saved list of Apify items
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import date, datetime, timezone
from pathlib import Path

from .config import load_config, select_scan
from .notion import Notion, run_title
from .pipeline import run, today_et
from .schedule import scheduled_date


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="adsarchiver")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="scrape, filter and archive")
    r.add_argument("--config", default="config.yaml")
    r.add_argument("--scan", help="scan name from config.yaml")
    r.add_argument("--when", help="cron line that fired; picks the scan with that 'when'")
    r.add_argument("--dry-run", action="store_true", help="read only; never writes to Notion")
    r.add_argument("--dataset", help="process this Apify dataset instead of starting a new run")
    r.add_argument("--input-file", help="process a local JSON list of Apify items")
    r.add_argument("--no-media", action="store_true", help="skip media downloads (dry runs only)")
    r.add_argument("--out", default="out")
    r.add_argument("--date", help="override run date (YYYY-MM-DD), for backfills")
    r.add_argument("--skip-if-done", action="store_true",
                   help="do nothing if Ad Scan Runs already has a row for this scan and date")
    a = p.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if a.no_media and not a.dry_run:
        p.error("--no-media is only allowed with --dry-run")
    if a.dataset and a.input_file:
        p.error("use --dataset or --input-file, not both")

    if a.scan and a.when:
        p.error("use --scan or --when, not both")
    cfg = load_config(a.config)
    scan = select_scan(cfg, name=a.scan, when=a.when)
    if a.date:
        run_date = date.fromisoformat(a.date)
    elif a.when:
        # Date the run by when it was due: GitHub can start scheduled runs hours late.
        run_date, due = scheduled_date(a.when)
        if due:
            late = (datetime.now(timezone.utc) - due).total_seconds() / 60
            print(f"Due {due:%Y-%m-%d %H:%M} UTC; started {max(late, 0):.0f} min after that.")
    else:
        run_date = today_et()
    if scan.until and run_date > scan.until and a.when:
        print(f"Scan {scan.name!r} ended on {scan.until}; nothing to do.")
        return 0
    if a.skip_if_done and not a.dry_run:
        token = os.environ.get("NOTION_TOKEN")
        if not token:
            p.error("--skip-if-done needs NOTION_TOKEN")
        title = run_title(run_date, scan.name)
        if Notion(token).run_exists(cfg.runs_ds, title):
            print(f"Ad Scan Runs already has {title!r}; nothing to do.")
            return 0
    print(f"Scan: {scan.name} (checks {', '.join(scan.check)})")
    s = run(cfg, scan, dry_run=a.dry_run, dataset_id=a.dataset, input_file=a.input_file,
            download_media=not a.no_media, out_dir=Path(a.out),
            run_date=run_date)

    print(f"\n{s.run_date} {s.status}{' (dry run)' if s.dry_run else ''}: fetched {s.fetched}, kept {s.kept}, "
          f"dropped {s.dropped}, collapsed {s.collapsed}, already archived {s.already_archived}, "
          f"archived {len(s.archived)}, file failures {len(s.file_failures)}, "
          f"Apify ${s.apify_cost_usd or 0:.2f}")
    for x in s.archived:
        print(f"  - {x.ad.page_name}: {x.ad.headline or x.ad.body[:60]!r} [{', '.join(x.ad.tags)}] v{x.ad.versions}")
    for c in s.page_checks:
        print(f"  page {c.subset} / {c.name}: {c.active_ads} active ads")
    for n in s.apify_notes:
        print(f"Apify: {n}")
    if s.unrecognized_pages:
        print("Unrecognized (dropped) pages: " + ", ".join(s.unrecognized_pages))
    for e in s.errors:
        print(f"ERROR: {e}")
    return 1 if s.status == "Failed" else 0


if __name__ == "__main__":
    sys.exit(main())
