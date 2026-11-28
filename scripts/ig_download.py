"""One-off: save the images from an Apify instagram-post-scraper dataset.

Reads the dataset (free, no actor run), keeps a raw copy, downloads every
image (single images, every carousel slide, Reel/video cover frames; never
videos) and writes a manifest.

  APIFY_TOKEN=... python scripts/ig_download.py 2gG1rSJ8uUfDevucR --out ig-study
  python scripts/ig_download.py --input-file raw.json --out ig-study   # offline

The token is read from the environment and sent only in the Authorization
header; it is never printed or written to disk.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

API = "https://api.apify.com/v2"
FIELDS = "shortCode,ownerUsername,inputUrl,timestamp,type,productType,url,displayUrl,images,childPosts"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
WORKERS = 4
TRIES = 3
EXPIRED = {403, 410}
COLUMNS = ["handle", "owner_username", "is_collab", "shortCode", "post_url", "post_date_utc", "post_type",
           "slide_number", "slide_count", "local_path", "status", "bytes", "detail"]
EXT_BY_TYPE = {"image/jpeg": ".jpg", "image/jpg": ".jpg", "image/png": ".png", "image/webp": ".webp",
               "image/heic": ".heic", "image/heif": ".heic", "image/gif": ".gif", "image/avif": ".avif"}
NOT_HANDLES = {"p", "reel", "reels", "tv", "stories", "explore"}


def fetch_dataset(dataset_id: str, token: str) -> list[dict]:
    q = urllib.parse.urlencode({"clean": "true", "format": "json", "fields": FIELDS})
    req = urllib.request.Request(f"{API}/datasets/{dataset_id}/items?{q}",
                                 headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.load(r)


def handle_from_input(input_url: str | None) -> str | None:
    if not input_url:
        return None
    path = urllib.parse.urlparse(input_url.strip()).path if "/" in input_url else input_url
    seg = next((s for s in path.split("/") if s), "").lstrip("@")
    return None if not seg or seg.lower() in NOT_HANDLES else seg


def safe(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", s) or "_"


def post_date(ts: str | None) -> str:
    if not ts:
        return ""
    try:
        d = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return ts[:10]
    if d.tzinfo:
        d = d.astimezone(timezone.utc)
    return d.date().isoformat()


def slide_urls(item: dict) -> list[str | None]:
    """Image URLs in slide order. Video slides and Reels give their cover frame (displayUrl)."""
    if item.get("type") == "Sidecar":
        children = item.get("childPosts") or []
        if children:
            return [c.get("displayUrl") for c in children]
        imgs = item.get("images") or []
        if imgs:
            return list(imgs)
    return [item.get("displayUrl")]


def build_jobs(items: list[dict], images_dir: Path) -> tuple[list[dict], dict]:
    stats = {"rows": len(items), "error_rows": [], "duplicates": 0, "handle_fallback": []}
    jobs, seen = [], set()
    for it in items:
        # The fields= filter strips the "error" key, so a row with no shortCode is an error row too.
        if "error" in it or not it.get("shortCode"):
            stats["error_rows"].append({k: it.get(k) for k in ("error", "errorDescription", "inputUrl") if k in it})
            continue
        owner = it.get("ownerUsername") or ""
        handle = handle_from_input(it.get("inputUrl"))
        if not handle:
            handle = owner or "unknown"
            stats["handle_fallback"].append(it.get("shortCode"))
        code = it.get("shortCode") or "noCode"
        if (handle.lower(), code) in seen:
            stats["duplicates"] += 1
            continue
        seen.add((handle.lower(), code))
        date = post_date(it.get("timestamp"))
        urls = slide_urls(it)
        for n, u in enumerate(urls, 1):
            stem = images_dir / safe(handle) / f"{date or 'nodate'}_{safe(code)}_{n:02d}"
            jobs.append({
                "handle": handle, "owner_username": owner,
                "is_collab": bool(owner) and owner.lower() != handle.lower(),
                "shortCode": code, "post_url": it.get("url") or f"https://www.instagram.com/p/{code}/",
                "post_date_utc": it.get("timestamp") or "", "post_type": it.get("type") or "",
                "slide_number": n, "slide_count": len(urls), "_url": u, "_stem": stem,
            })
    return jobs, stats


def sniff_ext(head: bytes) -> str | None:
    if head.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if head.startswith(b"\x89PNG"):
        return ".png"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp"
    if head[4:8] == b"ftyp" and head[8:12] in (b"heic", b"heix", b"mif1", b"msf1"):
        return ".heic"
    if head[4:8] == b"ftyp" and head[8:12] in (b"avif", b"avis"):
        return ".avif"
    if head[:4] == b"GIF8":
        return ".gif"
    return None


def download(job: dict, root: Path) -> dict:
    url = job.pop("_url")
    stem: Path = job.pop("_stem")
    row = {**job, "local_path": "", "status": "error", "bytes": 0, "detail": ""}
    if not url:
        row["detail"] = "no image URL in dataset"
        return row
    existing = [p for p in stem.parent.glob(stem.name + ".*") if p.suffix != ".part"]
    if existing:  # rerun: keep what we already have
        row.update(local_path=str(existing[0].relative_to(root)), status="ok", bytes=existing[0].stat().st_size,
                   detail="already on disk")
        return row
    stem.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(1, TRIES + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "image/*,*/*;q=0.8"})
            with urllib.request.urlopen(req, timeout=60) as r:
                data = r.read()
                ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if not data:
                raise ValueError("empty response")
            ext = sniff_ext(data[:16]) or EXT_BY_TYPE.get(ctype)
            if not ext:
                row["detail"] = f"not an image (Content-Type {ctype or 'missing'})"
                return row
            path = stem.with_suffix(ext)
            tmp = stem.with_suffix(".part")
            tmp.write_bytes(data)
            tmp.replace(path)
            row.update(local_path=str(path.relative_to(root)), status="ok", bytes=len(data), detail="")
            return row
        except urllib.error.HTTPError as e:
            if e.code in EXPIRED:
                row.update(status="expired", detail=f"HTTP {e.code}")
                return row
            row["detail"] = f"HTTP {e.code}"
            if e.code < 500 and e.code != 429:
                return row
        except Exception as e:  # network errors, timeouts
            row["detail"] = f"{type(e).__name__}: {e}"[:200]
        if attempt < TRIES:
            time.sleep(2 ** attempt)  # 2s, 4s
    return row


def pct(n: int, d: int) -> str:
    return f"{n} of {d} ({round(100 * n / d) if d else 0}%)"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("dataset", nargs="?", default="2gG1rSJ8uUfDevucR")
    ap.add_argument("--out", default="ig-study")
    ap.add_argument("--input-file", help="use a saved raw JSON instead of calling Apify")
    a = ap.parse_args()

    out = Path(a.out)
    raw_dir, images_dir = out / "raw", out / "images"
    raw_dir.mkdir(parents=True, exist_ok=True)
    images_dir.mkdir(parents=True, exist_ok=True)

    if a.input_file:
        items = json.loads(Path(a.input_file).read_text())
    else:
        token = os.environ.get("APIFY_TOKEN")
        if not token:
            print("APIFY_TOKEN is not set", file=sys.stderr)
            return 2
        items = fetch_dataset(a.dataset, token)
        (raw_dir / f"posts_{a.dataset}.json").write_text(json.dumps(items, ensure_ascii=False, indent=1))

    jobs, stats = build_jobs(items, images_dir)
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        rows = list(ex.map(lambda j: download(j, out), jobs))

    with open(images_dir / "manifest.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(rows)

    posts = {(r["handle"].lower(), r["shortCode"]) for r in rows}
    ok = [r for r in rows if r["status"] == "ok"]
    failed = [r for r in rows if r["status"] != "ok"]
    reasons: dict[str, int] = {}
    for r in failed:
        key = f"{r['status']}: {r['detail']}"
        reasons[key] = reasons.get(key, 0) + 1
    by_handle: dict[str, list[int]] = {}
    for r in rows:
        h = by_handle.setdefault(r["handle"], [0, 0])
        h[0] += r["status"] == "ok"
        h[1] += 1
    summary = {
        "dataset": a.dataset if not a.input_file else a.input_file,
        "dataset_rows": stats["rows"], "error_rows_skipped": stats["error_rows"],
        "duplicate_posts_skipped": stats["duplicates"],
        "handle_from_owner_fallback": stats["handle_fallback"],
        "posts_processed": len(posts), "images_attempted": len(rows), "images_ok": len(ok),
        "expired": sum(r["status"] == "expired" for r in rows), "errors": sum(r["status"] == "error" for r in rows),
        "failure_reasons": reasons, "bytes_saved": sum(int(r["bytes"]) for r in ok),
        "collab_posts": len({(r["handle"].lower(), r["shortCode"]) for r in rows if r["is_collab"]}),
        "by_handle": {k: {"ok": v[0], "images": v[1]} for k, v in sorted(by_handle.items())},
        "post_types": {t: len({(r["handle"], r["shortCode"]) for r in rows if r["post_type"] == t})
                       for t in sorted({r["post_type"] for r in rows})},
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=1))

    print(f"Dataset rows: {stats['rows']} (skipped {len(stats['error_rows'])} error rows, "
          f"{stats['duplicates']} duplicates)")
    print(f"Posts processed: {len(posts)}")
    print(f"Images saved: {pct(len(ok), len(rows))}")
    print(f"Failed: {len(failed)}")
    for k, v in sorted(reasons.items(), key=lambda kv: -kv[1]):
        print(f"  {v} x {k}")
    print(f"Total size: {summary['bytes_saved'] / 1048576:.1f} MiB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
