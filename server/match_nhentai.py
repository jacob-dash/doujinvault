#!/usr/bin/env python3
"""Find imported galleries on nhentai and give them their real number, titles, upload date and tags.

    python server/match_nhentai.py              # go through every imported gallery not yet looked up
    python server/match_nhentai.py --dry-run    # only report what would be matched
    python server/match_nhentai.py --retry      # also try again the ones that found nothing last time

For each imported gallery the title is searched on nhentai. A result only counts when it has the same number
of pages AND its first page is the same picture as the local first page (identical file, or visually the same
when the site has re-encoded it). A title alone is never trusted. Matched galleries become ordinary nhentai
galleries in the vault (number, "Original" button, tags); the pictures on disk are kept as they are.
Uses the same nhentai API as the vault itself, slowly, so it can run while the vault is open.
"""
import argparse
import hashlib
import io
import json
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vault  # noqa: E402  (API client, CDN list, data folder)

try:
    from PIL import Image
except ImportError:
    Image = None

LOCAL = "local"
PAUSE = 1.5          # seconds between requests
MAX_CANDIDATES = 12  # first pages downloaded per gallery at most
MAX_QUERIES = 10     # searches per gallery at most


class Gone(Exception):
    pass


def api(path):
    """GET from the nhentai API. The site allows only a few requests a minute: when it says "slow down" this
    waits and asks again, so a refused request is never mistaken for "no results"."""
    url = vault.NH_API + path
    for attempt in range(40):
        time.sleep(PAUSE)
        try:
            return json.loads(vault.http_get(url))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise Gone(path) from None
            if e.code == 429:
                wait = int(e.headers.get("Retry-After") or 0) or min(15 + 5 * attempt, 60)
            elif e.code >= 500:
                wait = 10
            else:
                raise RuntimeError(f"nhentai answered {e.code} for {path}") from None
        except (urllib.error.URLError, OSError):
            wait = 10
        time.sleep(wait)
    raise RuntimeError("nhentai kept refusing requests")


def words(title):
    """Search words from a file-name title. The old app dropped punctuation from the names, which glued words
    together ("GohoubiSweet"), so those are split again and its random 7-character markers are thrown out."""
    out = []
    for w in re.split(r"\s+", re.sub(r"[^\w\s\-]", " ", title)):
        if re.fullmatch(r"(?=.*[a-z])(?=.*[A-Z])(?=.*\d)[A-Za-z0-9]{7}", w):
            continue
        out += [p for p in re.split(r"(?<=[a-z])(?=[A-Z])", w.strip("-")) if p]
    return out


def queries(title):
    """Most specific first. nhentai only finds whole words, and many words in these names are damaged
    (a lost apostrophe or hyphen: "Hoshinos", "Bitchsan"), so shorter and shorter runs of words follow."""
    w = words(title)
    out = [" ".join(w)]
    plain = [x for x in w if re.fullmatch(r"[A-Za-z]{3,}", x)]
    out.append(" ".join(plain))
    for size in (4, 3, 2):
        for i in range(0, max(len(w) - size + 1, 0)):
            run = w[i:i + size]
            if all(re.fullmatch(r"[A-Za-z\-]{2,}", x) for x in run):
                out.append(" ".join(run))
    out += sorted({x for x in plain if len(x) >= 6}, key=len, reverse=True)[:3]
    seen = []
    for o in out:
        if o and o not in seen:
            seen.append(o)
    return seen[:MAX_QUERIES]


def candidates(title, num_pages, skip):
    """Gallery ids with the right page count, one search query at a time (a generator: stop when one fits)."""
    for query in queries(title):
        for page in (1, 2, 3):
            r = api(f"/search?query={urllib.parse.quote(query)}&page={page}")
            for g in r.get("result") or []:
                if g.get("num_pages") == num_pages and g["id"] not in skip:
                    skip.add(g["id"])
                    yield g["id"]
            if page >= (r.get("num_pages") or 1):
                break


def tiny(data):
    with Image.open(io.BytesIO(data)) as im:
        return list(im.convert("L").resize((24, 24)).getdata())


def same_picture(local_bytes, remote_bytes):
    if hashlib.sha1(local_bytes).digest() == hashlib.sha1(remote_bytes).digest():
        return "identical file"
    if Image is None:
        return None
    try:
        a, b = tiny(local_bytes), tiny(remote_bytes)
    except Exception:
        return None
    diff = sum(abs(x - y) for x, y in zip(a, b)) / len(a)
    return "same picture" if diff < 4 else None


def first_page(meta):
    pages = sorted(meta.get("pages") or [], key=lambda p: p["number"])
    if not pages:
        return None
    servers = vault.cdn()["image"]
    for i in range(len(servers)):
        try:
            time.sleep(PAUSE / 2)
            return vault.http_get(f"{servers[i]}/{pages[0]['path']}")
        except Exception:
            continue
    return None


def find(row):
    d = vault.GALLERIES / str(row["id"])
    page1 = row["first_file"] and d / row["first_file"]
    if not page1 or not page1.exists():
        return None, "local first page missing"
    local = page1.read_bytes()
    tried = set()
    for gid in candidates(row["title_en"], row["num_pages"], tried):
        try:
            meta = api(f"/galleries/{gid}")
        except Gone:
            continue
        remote = first_page(meta)
        how = remote and same_picture(local, remote)
        if how:
            return meta, how
        if len(tried) >= MAX_CANDIDATES:
            break
    n = len(tried)
    return None, f"{n} with the same page count, none with the same first page" if n else "nothing found"


def apply(db, row, meta, note):
    old, new = row["id"], int(meta["id"])
    t = meta.get("title") or {}
    info = json.loads(row["raw_json"] or "{}").get("imported", {})
    if db.execute("SELECT 1 FROM galleries WHERE id=?", (new,)).fetchone():
        info["duplicate_of"] = new
        with db:
            db.execute("UPDATE galleries SET raw_json=? WHERE id=?", (json.dumps({"imported": info}), old))
        return f"already in the vault as #{new} (left as it is)"
    info["matched"] = note
    raw = {k: v for k, v in meta.items() if k != "comments"}
    raw["imported"] = info
    src, dst = vault.GALLERIES / str(old), vault.GALLERIES / str(new)
    with db:
        db.execute(
            "UPDATE galleries SET id=?, media_id=?, title_en=?, title_jp=?, title_pretty=?, upload_date=?, raw_json=? WHERE id=?",
            (new, str(meta.get("media_id") or ""), t.get("english") or t.get("pretty") or row["title_en"], t.get("japanese"),
             t.get("pretty") or t.get("english") or row["title_en"], meta.get("upload_date"), json.dumps(raw), old))
        db.execute("UPDATE pages SET gallery_id=? WHERE gallery_id=?", (new, old))
        db.execute("DELETE FROM gallery_tags WHERE gallery_id IN (?,?)", (old, new))
        for tag in meta.get("tags") or []:
            db.execute("INSERT OR REPLACE INTO tags(id, type, name, slug) VALUES(?,?,?,?)",
                       (tag["id"], tag["type"], tag["name"], tag.get("slug") or tag["name"]))
            db.execute("INSERT OR IGNORE INTO gallery_tags VALUES(?,?)", (new, tag["id"]))
        src.rename(dst)   # last: if this fails the database changes above are rolled back
    return f"#{new}, {len(meta.get('tags') or [])} tags ({note})"


def main():
    ap = argparse.ArgumentParser(description="Match imported galleries to nhentai and fetch their tags.")
    ap.add_argument("--dry-run", action="store_true", help="report only, change nothing")
    ap.add_argument("--retry", action="store_true", help="also retry galleries that found nothing before")
    ap.add_argument("--limit", type=int, default=0, help="look up at most this many")
    a = ap.parse_args()
    if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if vault.KEY_FILE.exists():
        sys.exit("The vault is encrypted. This one-time matcher only works on an unencrypted vault.")
    db = sqlite3.connect(vault.DATA / "vault.db", timeout=60)
    db.row_factory = sqlite3.Row
    rows = db.execute(
        """SELECT g.id, g.title_en, g.num_pages, g.raw_json,
                  (SELECT file FROM pages p WHERE p.gallery_id=g.id ORDER BY number LIMIT 1) AS first_file
           FROM galleries g WHERE g.media_id=? ORDER BY g.id""", (LOCAL,)).fetchall()
    todo = []
    for r in rows:
        info = json.loads(r["raw_json"] or "{}").get("imported", {})
        if "duplicate_of" in info or ("lookup" in info and not a.retry):
            continue
        todo.append(r)
    todo.sort(key=lambda r: "lookup" not in (r["raw_json"] or ""))   # earlier misses first
    if a.limit:
        todo = todo[:a.limit]
    print(f"{len(rows)} imported galleries without a source; looking up {len(todo)}.", flush=True)
    matched = missed = 0
    for n, r in enumerate(todo, 1):
        try:
            meta, note = find(r)
        except Exception as e:      # network trouble: leave it for the next run
            print(f"[{n}/{len(todo)}] {r['title_en']}: error, will retry next time ({e})", flush=True)
            continue
        if meta:
            matched += 1
            result = f"would become #{meta['id']} ({note})" if a.dry_run else apply(db, r, meta, note)
            print(f"[{n}/{len(todo)}] {r['title_en']} -> {result}", flush=True)
        else:
            missed += 1
            if not a.dry_run:
                info = json.loads(r["raw_json"] or "{}").get("imported", {})
                info["lookup"] = note
                with db:
                    db.execute("UPDATE galleries SET raw_json=? WHERE id=?", (json.dumps({"imported": info}), r["id"]))
            print(f"[{n}/{len(todo)}] {r['title_en']}: no match ({note})", flush=True)
    print(f"Matched {matched}, not found {missed}.")


if __name__ == "__main__":
    main()
