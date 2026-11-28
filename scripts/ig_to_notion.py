"""One-off: load the IG study posts into the Notion "Competitor IG Posts" database.

Inputs: the ig-study/ folder from the image-download run (manifest.csv + images).
Steps:
  1. Re-read the posts dataset for caption/engagement, and the profiles dataset
     for names/follower counts (reads only, free, no actor runs).
  2. OCR every saved image with tesseract and add an ocr_text column to the manifest.
  3. Match each scraped handle to Organizations by Instagram URL (then by name);
     create an Organizations row (Auto-added) for any handle with no match.
  4. Upload each post's images and create one row per post. Posts whose
     Short Code is already in the database are skipped, so reruns are safe.

Env: APIFY_TOKEN, NOTION_TOKEN (never printed), LIMIT (max posts to create; 0 = all).
Creates pages and file uploads only; never updates or deletes anything.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from adsarchiver.media import LocalFile  # noqa: E402
from adsarchiver.notion import Notion, norm_name, plain_text, rich_text  # noqa: E402

APIFY = "https://api.apify.com/v2"
POSTS_DS = "2gG1rSJ8uUfDevucR"
PROFILES_DS = "7iSJ7flVyYEX8H47Y"
IG_POSTS_DS = "426978aa-a73a-816a-a263-000b728c072c"
ORGS_DS = "302978aa-a73a-800f-8b65-000b10d2a160"
DETAIL_FIELDS = "shortCode,caption,hashtags,likesCount,commentsCount,videoViewCount,videoPlayCount,timestamp,productType"
PROFILE_FIELDS = "username,fullName,followersCount,postsCount,externalUrl,url"
CTYPE = {".jpg": "image/jpeg", ".png": "image/png", ".webp": "image/webp", ".heic": "image/heic",
         ".gif": "image/gif", ".avif": "image/avif"}


# ---------- Apify reads ----------

def apify_get(path: str, token: str, **params) -> object:
    q = ("?" + urllib.parse.urlencode(params)) if params else ""
    req = urllib.request.Request(f"{APIFY}{path}{q}", headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.load(r)


def load_apify(raw_dir: Path, token: str | None) -> tuple[list, list, date]:
    """Fetch (or reuse saved copies of) post details, profiles, and the scrape date."""
    files = {"details": raw_dir / f"posts_details_{POSTS_DS}.json",
             "profiles": raw_dir / f"profiles_{PROFILES_DS}.json",
             "info": raw_dir / f"dataset_info_{POSTS_DS}.json"}
    if not all(f.exists() for f in files.values()):
        if not token:
            sys.exit("APIFY_TOKEN is not set")
        files["details"].write_text(json.dumps(apify_get(f"/datasets/{POSTS_DS}/items", token, clean="true",
                                                         format="json", fields=DETAIL_FIELDS), indent=1))
        files["profiles"].write_text(json.dumps(apify_get(f"/datasets/{PROFILES_DS}/items", token, clean="true",
                                                          format="json", fields=PROFILE_FIELDS), indent=1))
        info = apify_get(f"/datasets/{POSTS_DS}", token)
        files["info"].write_text(json.dumps({"createdAt": info.get("data", {}).get("createdAt")}))
    details = json.loads(files["details"].read_text())
    profiles = json.loads(files["profiles"].read_text())
    created = json.loads(files["info"].read_text()).get("createdAt")
    captured = datetime.fromisoformat(created.replace("Z", "+00:00")).date() if created else date.today()
    return details, profiles, captured


# ---------- OCR ----------

def ocr_one(path: Path) -> str:
    try:
        # One thread per process: parallel tesseracts with OpenMP threads thrash the CPU badly.
        out = subprocess.run(["tesseract", str(path), "stdout", "--psm", "3"], capture_output=True,
                             text=True, timeout=120, env={**os.environ, "OMP_THREAD_LIMIT": "1"}).stdout
    except (subprocess.SubprocessError, FileNotFoundError):
        return ""
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in out.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def run_ocr(rows: list[dict], root: Path) -> None:
    todo = [r for r in rows if r["status"] == "ok" and r["local_path"] and not r.get("ocr_text")]
    workers = os.cpu_count() or 2
    print(f"OCR: {len(todo)} images, {workers} at a time", flush=True)
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for i, (r, text) in enumerate(zip(todo, ex.map(lambda r: ocr_one(root / r["local_path"]), todo)), 1):
            r["ocr_text"] = text
            if i % 50 == 0 or i == len(todo):
                print(f"OCR: {i}/{len(todo)} done", flush=True)


# ---------- shaping ----------

def ig_handle(url: str | None) -> str | None:
    if not url or "instagram.com" not in url.lower():
        return None
    seg = next((s for s in urllib.parse.urlparse(url if "://" in url else f"https://{url}").path.split("/") if s), "")
    return seg.lower().lstrip("@") or None


def post_type(manifest_type: str, product_type: str | None) -> str:
    if manifest_type == "Sidecar":
        return "Carousel"
    if manifest_type == "Video":
        return "Reel" if product_type == "clips" else "Video"
    return "Image"


def title(handle: str, caption: str, ptype: str) -> str:
    first = next((ln for ln in caption.splitlines() if ln.strip()), "")
    gist = " ".join(first.split()[:8]) or ptype
    return f"{handle}: {gist}"[:100]


def group_posts(rows: list[dict]) -> "OrderedDict[tuple, list[dict]]":
    posts: OrderedDict[tuple, list[dict]] = OrderedDict()
    for r in rows:
        if not r["shortCode"] or r["shortCode"] == "noCode" or not r["post_type"]:
            continue  # the scrape's error rows (account not found / no items)
        posts.setdefault((r["handle"], r["shortCode"]), []).append(r)
    for slides in posts.values():
        slides.sort(key=lambda r: int(r["slide_number"]))
    return posts


def post_properties(slides: list[dict], detail: dict, uploads: list[tuple[str, str]],
                    org_id: str | None, captured: date) -> dict:
    s0 = slides[0]
    caption = (detail.get("caption") or "").strip()
    ptype = post_type(s0["post_type"], detail.get("productType"))
    views = detail.get("videoViewCount") or detail.get("videoPlayCount")
    likes = detail.get("likesCount")
    ocr = "\n\n".join(f"[{r['slide_number']}] {r['ocr_text']}" for r in slides if r.get("ocr_text"))
    missing = [f"slide {r['slide_number']}: {r['status']} ({r['detail']})" for r in slides if r["status"] != "ok"]
    notes = []
    if s0["is_collab"] == "True":
        notes.append(f"Collab: posted by @{s0['owner_username']}")
    if missing:
        notes.append("Missing images: " + "; ".join(missing))
    if not detail:
        notes.append("Caption/engagement not found in dataset")
    tags = detail.get("hashtags") or re.findall(r"#\w+", caption)
    props = {
        "Post": {"title": rich_text(title(s0["handle"], caption, ptype))},
        "Handle": {"rich_text": rich_text(s0["handle"])},
        "Owner": {"rich_text": rich_text(s0["owner_username"])},
        "Collab": {"checkbox": s0["is_collab"] == "True"},
        "Post URL": {"url": s0["post_url"] or None},
        "Short Code": {"rich_text": rich_text(s0["shortCode"])},
        "Type": {"select": {"name": ptype}},
        "Slides": {"number": int(s0["slide_count"])},
        "Media": {"files": [{"type": "file_upload", "file_upload": {"id": uid}, "name": name}
                            for uid, name in uploads]},
        "Caption": {"rich_text": rich_text(caption)},
        "Likes": {"number": likes if isinstance(likes, (int, float)) and likes >= 0 else None},  # -1 = hidden
        "Comments": {"number": detail.get("commentsCount")},
        "Views": {"number": views},
        "Hashtags": {"rich_text": rich_text(" ".join(t if t.startswith("#") else f"#{t}" for t in tags))},
        "Image Text (OCR)": {"rich_text": rich_text(ocr)},
        "Captured": {"date": {"start": captured.isoformat()}},
        "Notes": {"rich_text": rich_text(" · ".join(notes))},
    }
    if s0["post_date_utc"]:
        props["Posted"] = {"date": {"start": s0["post_date_utc"][:10]}}
    if org_id:
        props["Account"] = {"relation": [{"id": org_id}]}
    return props


def org_properties(handle: str, profile: dict, captured: date) -> dict:
    props = {
        "Name": {"title": rich_text(profile.get("fullName") or handle)},
        "Instagram URL": {"url": f"https://www.instagram.com/{handle}/"},
        "Platforms": {"multi_select": [{"name": "Instagram"}]},
        "Auto-added": {"checkbox": True},
        "Notes": {"rich_text": rich_text(f"Added {captured.isoformat()} from the Instagram content study "
                                         f"(@{handle}, Apify dataset {POSTS_DS}).")},
    }
    if profile.get("followersCount") is not None:
        props["IG Followers"] = {"number": profile["followersCount"]}
    if profile.get("postsCount") is not None:
        props["IG Posts"] = {"number": profile["postsCount"]}
    if profile.get("externalUrl"):
        props["Website"] = {"url": profile["externalUrl"]}
    return props


# ---------- Notion ----------

class DryNotion:
    """Stand-in for --dry-run: records what would be written."""
    def __init__(self):
        self.pages, self.n = [], 0

    def query_all(self, ds, names, filter_=None):
        return iter(())

    def upload_file(self, f: LocalFile):
        self.n += 1
        return type("U", (), {"upload_id": f"dry-upload-{self.n}", "filename": f.filename})()

    def create_page(self, ds, props):
        self.pages.append((ds, props))
        return {"id": f"dry-page-{len(self.pages)}", "url": f"dry://{len(self.pages)}"}


def org_index(notion) -> tuple[dict, dict]:
    by_ig, by_name = {}, {}
    for page in notion.query_all(ORGS_DS, ["Name", "Instagram URL"]):
        p = page.get("properties", {})
        h = ig_handle((p.get("Instagram URL") or {}).get("url"))
        if h:
            by_ig.setdefault(h, page["id"])
        n = norm_name(plain_text(p.get("Name")))
        if n:
            by_name.setdefault(n, page["id"])
    return by_ig, by_name


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default="ig-study")
    ap.add_argument("--dry-run", action="store_true", help="no Notion calls; print what would be written")
    ap.add_argument("--no-ocr", action="store_true")
    a = ap.parse_args()
    limit = int(os.environ.get("LIMIT") or 0)

    root = Path(a.root)
    raw_dir = root / "raw"
    manifest = root / "images" / "manifest.csv"
    rows = list(csv.DictReader(manifest.open(encoding="utf-8")))

    details_list, profiles, captured = load_apify(raw_dir, os.environ.get("APIFY_TOKEN"))
    details = {d["shortCode"]: d for d in details_list if d.get("shortCode")}
    prof = {(p.get("username") or "").lower(): p for p in profiles if p.get("username")}

    if not a.no_ocr:
        run_ocr(rows, root)
        cols = list(rows[0].keys()) + ([] if "ocr_text" in rows[0] else ["ocr_text"])
        with manifest.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=cols)
            w.writeheader()
            w.writerows(rows)

    posts = group_posts(rows)
    if a.dry_run:
        notion = DryNotion()
    else:
        token = os.environ.get("NOTION_TOKEN")
        if not token:
            sys.exit("NOTION_TOKEN is not set")
        notion = Notion(token)

    by_ig, by_name = org_index(notion)
    existing = {plain_text(p["properties"].get("Short Code")).strip()
                for p in notion.query_all(IG_POSTS_DS, ["Short Code"])}

    # accounts
    org_for, matched, created_orgs = {}, {}, []
    for handle in OrderedDict.fromkeys(h for h, _ in posts):
        key = handle.lower()
        p = prof.get(key, {})
        oid = by_ig.get(key)
        how = "instagram url"
        if not oid:
            oid = by_name.get(norm_name(p.get("fullName"))) if p.get("fullName") else None
            how = "name"
        if not oid:
            page = notion.create_page(ORGS_DS, org_properties(handle, p, captured))
            oid, how = page["id"], "created"
            created_orgs.append({"handle": handle, "name": p.get("fullName") or handle, "url": page.get("url")})
        org_for[key] = oid
        matched[handle] = how

    # posts
    done, skipped, failed, files_attached = [], 0, [], 0
    for (handle, code), slides in posts.items():
        if code in existing:
            skipped += 1
            continue
        if limit and len(done) >= limit:
            break
        try:
            uploads = []
            for r in slides:
                if r["status"] != "ok":
                    continue
                path = root / r["local_path"]
                u = notion.upload_file(LocalFile("image", path, path.name,
                                                 CTYPE.get(path.suffix.lower(), "image/jpeg"), path.stat().st_size))
                uploads.append((u.upload_id, u.filename))
            page = notion.create_page(IG_POSTS_DS, post_properties(slides, details.get(code, {}), uploads,
                                                                   org_for[handle.lower()], captured))
            done.append({"handle": handle, "shortCode": code, "url": page.get("url")})
            files_attached += len(uploads)
        except Exception as e:  # keep going; report at the end
            failed.append({"handle": handle, "shortCode": code, "error": str(e)[:300]})

    total = len(posts)
    summary = {
        "posts_in_study": total, "created": len(done), "already_in_notion": skipped, "failed": failed,
        "images_attached": files_attached, "account_matching": matched, "organizations_created": created_orgs,
        "posts_missing_details": [c for _, c in posts if c not in details],
        "ocr_images_with_text": sum(1 for r in rows if r.get("ocr_text")), "dry_run": a.dry_run, "limit": limit,
    }
    (root / "notion_summary.json").write_text(json.dumps(summary, indent=1))
    if a.dry_run:
        (root / "notion_dry_run.json").write_text(json.dumps(notion.pages, indent=1, default=str))

    pct = lambda n, d: f"{n} of {d} ({round(100 * n / d) if d else 0}%)"
    print(f"Posts created: {pct(len(done), total)} (already in Notion: {skipped}, failed: {len(failed)})")
    print(f"Images attached: {files_attached}")
    print(f"Accounts: {sum(v != 'created' for v in matched.values())} matched, {len(created_orgs)} created")
    for h, how in matched.items():
        print(f"  {h}: {how}")
    print(f"Images with OCR text: {summary['ocr_images_with_text']}")
    for f in failed:
        print(f"  FAILED {f['handle']} {f['shortCode']}: {f['error']}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
