#!/usr/bin/env python3
"""One-time import of zipped galleries from the old app into the vault.

    python server/import_zips.py "C:\\path\\to\\doujinshi_files"            # copy everything in
    python server/import_zips.py "C:\\path\\to\\doujinshi_files" --dry-run  # only report what would happen
    python server/import_zips.py --remove                                  # take every imported gallery out again

Each zip becomes one gallery: the title comes from the file name, the pages from the pictures inside (in
numeric order), the "saved" date from the zip's date. A text/JSON file inside the zip, if there is one, is read
for tags ("type:name" or plain names, separated by commas or lines). Imported galleries have no nhentai page,
so they get ids from 900000000 up and no "Original" link. Zips with identical pictures are imported once, and
running the script again skips whatever is already in. The zips themselves are never changed.

The vault may stay running while this works. Thumbnails need Pillow (pip install pillow); without it the
import still works and the full pictures stand in for thumbnails.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

try:
    from PIL import Image
except ImportError:
    Image = None

ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ.get("VAULT_DATA", ROOT.parent / "data")).resolve()
GALLERIES = DATA / "galleries"
FIRST_ID = 900_000_000          # far above any real gallery number
LOCAL = "local"                 # galleries.media_id marker for "has no source page"
REMOVE_BATCH = 25               # --remove commits after this many galleries
IMAGES = (".jpg", ".jpeg", ".png", ".webp", ".gif")
TAG_TYPES = ("tag", "artist", "group", "parody", "character", "language", "category")
SUFFIX = re.compile(r"_[A-Za-z0-9]{7}(?=$|\.)")   # the old app's "same name uploaded again" marker


def page_key(name):
    stem = os.path.splitext(os.path.basename(name))[0]
    nums = re.findall(r"\d+", stem)
    return (int(nums[-1]) if nums else 1 << 30, stem)


def scan(folder):
    """One entry per distinct set of pictures; among copies the shortest file name wins."""
    seen, broken = {}, []
    for path in sorted(folder.glob("*.zip")):
        try:
            with zipfile.ZipFile(path) as z:
                infos = [i for i in z.infolist() if not i.is_dir()]
        except (zipfile.BadZipFile, OSError) as e:
            broken.append((path.name, str(e)))
            continue
        pages = sorted((i for i in infos if i.filename.lower().endswith(IMAGES)), key=lambda i: page_key(i.filename))
        if not pages:
            broken.append((path.name, "no pictures inside"))
            continue
        sig = hashlib.sha1(repr([(i.CRC, i.file_size) for i in pages]).encode()).hexdigest()
        notes = [i.filename for i in infos if i.filename.lower().endswith((".txt", ".json"))]
        cur = seen.get(sig)
        if cur is None or len(path.name) < len(cur["path"].name):
            seen[sig] = {"path": path, "sig": sig, "pages": [i.filename for i in pages], "notes": notes,
                         "copies": (cur["copies"] if cur else 0) + 1}
        else:
            cur["copies"] += 1
    return list(seen.values()), broken


def title_of(path):
    stem = path.stem
    if SUFFIX.search(stem) and (path.with_name(SUFFIX.sub("", stem, count=1) + ".zip")).exists():
        stem = SUFFIX.sub("", stem, count=1)
    return re.sub(r"\s+", " ", stem.replace("_", " ")).strip() or path.stem


def read_tags(z, notes):
    """[(type, name)] from any text/JSON file in the zip. Unknown shapes simply give nothing."""
    found = []
    for name in notes:
        try:
            text = z.read(name).decode("utf-8", "replace")
        except (KeyError, OSError, zipfile.BadZipFile):
            continue
        items = None
        if name.lower().endswith(".json"):
            try:
                data = json.loads(text)
                items = data.get("tags") if isinstance(data, dict) else data
            except ValueError:
                pass
        if items is None:
            items = re.split(r"[,\n\r]+", text)
        for it in items if isinstance(items, list) else []:
            if isinstance(it, dict):
                typ, val = str(it.get("type") or "tag"), str(it.get("name") or "")
            else:
                typ, _, val = str(it).rpartition(":")
                if typ.strip().lower().rstrip("s") == "tag" or not typ:
                    typ = "tag"
            typ = {"artists": "artist", "groups": "group", "parodies": "parody", "characters": "character",
                   "languages": "language", "categories": "category"}.get(typ.strip().lower(), typ.strip().lower())
            val = re.sub(r"\s+", " ", val).strip().lower()
            if val and len(val) <= 80:
                found.append((typ if typ in TAG_TYPES else "tag", val))
    return sorted(set(found))


def thumb(src, dest, width):
    """Small JPEG copy; returns (w, h) of the copy and of the original, or None when it cannot be made."""
    if Image is None:
        return None
    try:
        with Image.open(src) as im:
            full = im.size
            im.draft("RGB", (width * 2, width * 4))
            im = im.convert("RGB")
            im.thumbnail((width, width * 4))
            im.save(dest, "JPEG", quality=82)
            return im.size, full
    except Exception:
        return None


def import_one(db, entry, gid, make_thumbs):
    d = GALLERIES / str(gid)
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    path = entry["path"]
    rows = []
    with zipfile.ZipFile(path) as z:
        tags = read_tags(z, entry["notes"])
        files = []
        for n, member in enumerate(entry["pages"], 1):
            ext = os.path.splitext(member)[1].lower()
            dest = d / f"{n}{ext}"
            with z.open(member) as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out, 1 << 20)
            files.append((n, dest))

    def small(item):
        n, dest = item
        made = thumb(dest, d / f"{n}t.jpg", 220) if make_thumbs else None
        if made:
            return (gid, n, dest.name, f"{n}t.jpg", made[1][0], made[1][1], made[0][0], made[0][1])
        size = None
        if Image is not None:
            try:
                with Image.open(dest) as im:
                    size = im.size
            except Exception:
                pass
        return (gid, n, dest.name, None, size and size[0], size and size[1], None, None)

    with ThreadPoolExecutor(os.cpu_count() or 4) as pool:
        rows = list(pool.map(small, files))
    cover = thumb(files[0][1], d / "cover.jpg", 350) if make_thumbs else None
    tiny = thumb(files[0][1], d / "thumb.jpg", 250) if make_thumbs else None
    title = title_of(path)
    meta = {"imported": {"file": path.name, "sig": entry["sig"]}}
    with db:
        db.execute(
            """INSERT INTO galleries(id, media_id, title_en, title_pretty, num_pages, upload_date, saved_at, status,
                 pages_done, cover_file, cover_w, cover_h, thumb_file, thumb_w, thumb_h, raw_json)
               VALUES(?,?,?,?,?,NULL,?, 'complete', ?,?,?,?,?,?,?,?)""",
            (gid, LOCAL, title, title, len(rows), int(path.stat().st_mtime), len(rows),
             "cover.jpg" if cover else rows[0][2], cover[0][0] if cover else rows[0][4], cover[0][1] if cover else rows[0][5],
             "thumb.jpg" if tiny else None, tiny and tiny[0][0], tiny and tiny[0][1], json.dumps(meta)))
        db.executemany("INSERT INTO pages VALUES(?,?,?,?,?,?,?,?)", rows)
        for typ, name in tags:
            slug = re.sub(r"[^a-z0-9]+", "-", name).strip("-") or name
            row = db.execute("SELECT id FROM tags WHERE type=? AND (lower(name)=? OR slug=?)", (typ, name, slug)).fetchone()
            tid = row[0] if row else db.execute(
                "INSERT INTO tags(id, type, name, slug) VALUES((SELECT max(max(id), ?) + 1 FROM tags),?,?,?)",
                (FIRST_ID, typ, name, slug)).lastrowid
            db.execute("INSERT OR IGNORE INTO gallery_tags VALUES(?,?)", (gid, tid))
    return title, len(rows), len(tags)


def main():
    ap = argparse.ArgumentParser(description="Import zipped galleries into the vault (one time).")
    ap.add_argument("folder", nargs="?", help="folder holding the .zip files")
    ap.add_argument("--dry-run", action="store_true", help="report only, change nothing")
    ap.add_argument("--limit", type=int, default=0, help="import at most this many (for a trial run)")
    ap.add_argument("--no-thumbs", action="store_true", help="skip making thumbnails")
    ap.add_argument("--remove", action="store_true", help="remove every imported gallery from the vault")
    a = ap.parse_args()
    if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    if (DATA / "vault.key.json").exists():
        sys.exit("The vault is encrypted. This one-time import only works on an unencrypted vault.")
    if not (DATA / "vault.db").exists():
        sys.exit(f"No vault found at {DATA}. Start the vault once first.")
    db = sqlite3.connect(DATA / "vault.db", timeout=60)

    if a.remove:
        ids = [r[0] for r in db.execute("SELECT id FROM galleries WHERE media_id=?", (LOCAL,))]
        # A few galleries per transaction, their folders right after: the running vault is never kept waiting
        # on one long write, and a run that is stopped half way has removed whole galleries only (run it again
        # for the rest).
        for start in range(0, len(ids), REMOVE_BATCH):
            batch = ids[start:start + REMOVE_BATCH]
            with db:
                for gid in batch:
                    db.execute("DELETE FROM pages WHERE gallery_id=?", (gid,))
                    db.execute("DELETE FROM gallery_tags WHERE gallery_id=?", (gid,))
                    db.execute("DELETE FROM galleries WHERE id=?", (gid,))
            for gid in batch:
                shutil.rmtree(GALLERIES / str(gid), ignore_errors=True)
        print(f"Removed {len(ids)} imported galleries.")
        return
    if not a.folder or not Path(a.folder).is_dir():
        sys.exit("Give the folder that holds the .zip files.")

    entries, broken = scan(Path(a.folder))
    have = set()
    # Includes galleries later matched to nhentai, which keep their import note.
    for (raw,) in db.execute("SELECT raw_json FROM galleries WHERE raw_json LIKE '%\"imported\"%'"):
        try:
            have.add(json.loads(raw)["imported"]["sig"])
        except (TypeError, ValueError, KeyError):
            pass
    todo = [e for e in entries if e["sig"] not in have]
    copies = sum(e["copies"] - 1 for e in entries)
    size = sum(e["path"].stat().st_size for e in todo)
    print(f"{len(entries)} different galleries in {len(entries) + copies + len(broken)} zips "
          f"({copies} repeats, {len(broken)} unreadable); {len(entries) - len(todo)} already in the vault; "
          f"{len(todo)} to import, about {size / 2**30:.1f} GB.")
    for name, why in broken:
        print(f"  unreadable: {name} - {why}")
    if Image is None and not a.no_thumbs:
        print("Pillow is not installed: importing without thumbnails.")
    if a.limit:
        todo = todo[:a.limit]
    if a.dry_run:
        for e in todo[:15]:
            print(f"  {title_of(e['path'])}  ({len(e['pages'])} pages)")
        return
    free = shutil.disk_usage(DATA).free
    if free < size * 1.15 + 2**30:
        sys.exit(f"Not enough free space at {DATA}: {free / 2**30:.1f} GB free.")

    GALLERIES.mkdir(parents=True, exist_ok=True)
    gid = max(FIRST_ID, (db.execute("SELECT max(id) FROM galleries").fetchone()[0] or 0) + 1)
    done = failed = 0
    start = time.time()
    for e in todo:
        try:
            title, pages, tags = import_one(db, e, gid, not a.no_thumbs)
            done += 1
            print(f"[{done + failed}/{len(todo)}] {title} - {pages} pages" + (f", {tags} tags" if tags else ""), flush=True)
        except Exception as err:   # one bad zip must not stop the rest
            failed += 1
            shutil.rmtree(GALLERIES / str(gid), ignore_errors=True)
            print(f"[{done + failed}/{len(todo)}] FAILED {e['path'].name}: {err}", flush=True)
        gid += 1
    print(f"Imported {done}, failed {failed}, in {time.time() - start:.0f}s.")


if __name__ == "__main__":
    main()
