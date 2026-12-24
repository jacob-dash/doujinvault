"""DoujinVault - local doujinshi / video archive server.

Standard library only (videos additionally need `yt-dlp`, run as a subprocess).
Everything is stored under ../data (override with the VAULT_DATA env var):

    data/vault.db                    sqlite index
    data/galleries/<id>/<files>      pages, page thumbnails, cover
    data/videos/<id>/video.*         video, thumbnail, yt-dlp info json
    data/images/<id>/o.<ext>, t.webp an uploaded picture and its thumbnail (the Images page)
    data/text/<id>/<page>.json       a gallery page's text and its translation (see pagetext.py)

Once encrypted (see vaultcrypt.py) the layout is instead:

    data/vault.key.json              the data key, wrapped by your passphrase
    data/vault.db.enc                the index; while unlocked it lives in memory only
    data/vault.db.unsaved.enc        only while the index file cannot be replaced: the newest index, encrypted too
    data/vault.unsaved.json          only when changes could not be saved at all: since when and why, nothing else
    data/store/<hmac>/<hmac>         every gallery, video and image file, AES-256-GCM
    data/inbox.key.json              public key for links added while locked (its private half sealed)
    data/inbox.enc                   links added while locked, sealed to that key; queued at the next unlock
    data/vault.key.dpapi             the data key again, wrapped by this Windows account (GitHub unlock only)
"""
import errno
import hashlib
import hmac
import html
import io
import json
import mimetypes
import os
import queue
import re
import shutil
import sqlite3
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pagetext
import vaultcrypt
from sphere_kit import build_info

HOST = "127.0.0.1"
PORT = int(os.environ.get("VAULT_PORT", "8765"))
# Short name: with "127.0.0.2 vault" in the hosts file, http://vault/ opens the library.
# It gets its own loopback address so port 80 there never clashes with another local server.
ALIAS = os.environ.get("VAULT_ALIAS", "vault").strip().lower()
ALIAS_IP = "127.0.0.2"
# With a certificate in tls/ the short name is served over HTTPS and http://vault/ redirects to it.
TLS_CERT = Path(__file__).resolve().parent.parent / "tls" / "cert.pem"
TLS_KEY = TLS_CERT.with_name("key.pem")
ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"
DATA = Path(os.environ.get("VAULT_DATA", ROOT.parent / "data")).resolve()
GALLERIES = DATA / "galleries"
VIDEOS = DATA / "videos"
IMAGES = DATA / "images"
TEXTS = DATA / "text"
# The local model that reads and translates pages: llama.cpp's llama-server and a Qwen3-VL model (get-ocr-model.ps1 fetches them).
OCR_DIR = Path(os.environ.get("VAULT_OCR_DIR", ROOT.parent / "ocr")).resolve()
DB_FILE = DATA / "vault.db"
KEY_FILE = DATA / "vault.key.json"
DB_ENC = DATA / "vault.db.enc"
DB_SPARE = DATA / "vault.db.unsaved.enc"        # see save_db
UNSAVED_NOTE = DATA / "vault.unsaved.json"
STORE = DATA / "store"
INBOX_KEY = DATA / "inbox.key.json"
INBOX = DATA / "inbox.enc"
# GitHub unlock: NewsMap, in front of the vault, signs you in with GitHub and then asks the vault to open itself.
# The vault keeps a second copy of its data key for that, wrapped by this Windows account (DPAPI), and only opens
# it for a request carrying VAULT_GATE_SECRET, which NewsMap passes when it starts the vault. Without that variable
# (started by hand, start.bat) the feature is off and only the passphrase opens the vault.
DEVICE_KEY = DATA / "vault.key.dpapi"
GATE_SECRET = os.environ.get("VAULT_GATE_SECRET", "").strip()
GATED = bool(GATE_SECRET) and vaultcrypt.dpapi_available
# With a public name (NewsMap's VAULT_HOST) that is the only way in: a browser opening the vault directly on this PC
# is sent there, and the short local name is not served (NewsMap starts the vault with VAULT_ALIAS empty).
PUBLIC_URL = os.environ.get("VAULT_PUBLIC_URL", "").strip().rstrip("/")
if not re.fullmatch(r"https://[a-z0-9.-]+(:\d{1,5})?", PUBLIC_URL):
    PUBLIC_URL = ""
SPARE_AAD = b"vault.db.unsaved"
DB_AAD = b"vault.db"        # what the index and the inbox's private key are bound to
INBOX_AAD = b"inbox.key"
TMP = DATA / "tmp"          # yt-dlp works here; emptied on every start
LOCK_EXIT = 75              # exit code after "Lock": start.bat starts the vault again
LOCK_SAVE_SECONDS = 8       # how long a lock keeps trying to save the last changes
LOCK_HARD_SECONDS = 45      # a lock ends the process after this long, whatever is still hanging
# An unlocked encrypted vault locks itself once you've been away this long: no keyboard or
# mouse input anywhere on the PC (0 turns it off).
IDLE_LOCK_SECONDS = float(os.environ.get("VAULT_IDLE_LOCK_MINUTES", "60")) * 60
# Requests the pages and the addon repeat on their own; they don't count as you using the vault.
# (Only used where Windows' idle time isn't available.)
BACKGROUND_POLLS = {("GET", "status"), ("GET", "stats"), ("GET", "queue")}

NH_API = "https://nhentai.net/api/v2"
USER_AGENT = "DoujinVault/0.1 (personal offline archive)"
PER_PAGE = 25
TAG_TYPES = ("tag", "artist", "character", "parody", "group", "language", "category")
PLURALS = {"tags": "tag", "artists": "artist", "characters": "character",
           "parodies": "parody", "groups": "group", "languages": "language",
           "categories": "category"}

mimetypes.add_type("image/webp", ".webp")
mimetypes.add_type("video/mp4", ".mp4")
mimetypes.add_type("video/webm", ".webm")
mimetypes.add_type("video/x-matroska", ".mkv")
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/css", ".css")          # never trust the Windows registry for these:
mimetypes.add_type("text/html", ".html")        # responses are sent with nosniff
mimetypes.add_type("image/svg+xml", ".svg")
mimetypes.add_type("font/woff2", ".woff2")

# Video links are only accepted from these sites (and their subdomains). Add more with the
# VAULT_VIDEO_SITES env var, e.g.  set VAULT_VIDEO_SITES=vimeo.com,example.org
VIDEO_SITES = {"youtube.com", "youtu.be", "youtube-nocookie.com", "xvideos.com", "xvideos.es", "xvideos.red"}
VIDEO_SITES |= {s.strip().lower() for s in os.environ.get("VAULT_VIDEO_SITES", "").split(",") if s.strip()}
MAX_BODY = 256 * 1024

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
    # the vault's pages may only load things from the vault itself
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
                               "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
}

# --------------------------------------------------------------------------- db

_db_lock = threading.RLock()
_db = None
DB_BUSY_SECONDS = 30     # how long a write waits for another program's write to vault.db (plain vaults only)

SCHEMA = """
CREATE TABLE IF NOT EXISTS galleries(
  id INTEGER PRIMARY KEY, media_id TEXT, title_en TEXT, title_jp TEXT, title_pretty TEXT,
  num_pages INTEGER DEFAULT 0, upload_date INTEGER, saved_at INTEGER, favorite INTEGER DEFAULT 0,
  status TEXT DEFAULT 'queued', pages_done INTEGER DEFAULT 0, error TEXT,
  cover_file TEXT, cover_w INTEGER, cover_h INTEGER,
  thumb_file TEXT, thumb_w INTEGER, thumb_h INTEGER, raw_json TEXT);
CREATE TABLE IF NOT EXISTS pages(
  gallery_id INTEGER, number INTEGER, file TEXT, thumb_file TEXT,
  width INTEGER, height INTEGER, thumb_w INTEGER, thumb_h INTEGER,
  PRIMARY KEY(gallery_id, number));
CREATE TABLE IF NOT EXISTS tags(id INTEGER PRIMARY KEY, type TEXT, name TEXT, slug TEXT);
CREATE TABLE IF NOT EXISTS gallery_tags(gallery_id INTEGER, tag_id INTEGER, PRIMARY KEY(gallery_id, tag_id));
CREATE INDEX IF NOT EXISTS gt_tag ON gallery_tags(tag_id);
CREATE TABLE IF NOT EXISTS videos(
  id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT UNIQUE, site TEXT, ext_id TEXT, title TEXT,
  uploader TEXT, duration INTEGER, upload_date TEXT, saved_at INTEGER, favorite INTEGER DEFAULT 0,
  status TEXT DEFAULT 'queued', progress REAL DEFAULT 0, error TEXT,
  file TEXT, thumb_file TEXT, tags TEXT, description TEXT);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS images(
  id INTEGER PRIMARY KEY AUTOINCREMENT, sha256 TEXT UNIQUE, file TEXT, width INTEGER, height INTEGER,
  size INTEGER, thumb_file TEXT, thumb_w INTEGER, thumb_h INTEGER, name TEXT, source TEXT,
  saved_at INTEGER, favorite INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS image_tags(image_id INTEGER, tag TEXT, PRIMARY KEY(image_id, tag));
CREATE INDEX IF NOT EXISTS it_tag ON image_tags(tag);
CREATE TABLE IF NOT EXISTS page_text(
  gallery_id INTEGER, number INTEGER, state TEXT, blocks INTEGER DEFAULT 0, PRIMARY KEY(gallery_id, number));
"""


def _upgrade(db):
    """Columns added after the first release (CREATE TABLE IF NOT EXISTS leaves an existing table as it is)."""
    if "shrink" not in {r[1] for r in db.execute("PRAGMA table_info(videos)")}:
        db.execute("ALTER TABLE videos ADD COLUMN shrink TEXT")     # see "shrinking videos"


# "plain": not encrypted (as before). "locked": encrypted, waiting for the passphrase. "unlocked": running.
# "locking": from the start of a lock until the process ends (the mode is "locked" then too, so nothing is served).
state = {"mode": "plain", "migrate": None, "locked_since": None, "locking": False}
_save_lock = threading.Lock()
_unlock_lock = threading.Lock()


def db_init():
    global _db
    DATA.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(TMP, ignore_errors=True)
    TMP.mkdir()
    if KEY_FILE.exists():
        state["mode"] = "locked"
        # Every start of an encrypted vault is a lock (Lock, the idle lock and a reboot all end the process).
        state["locked_since"] = time.time()
        return
    GALLERIES.mkdir(exist_ok=True)
    VIDEOS.mkdir(exist_ok=True)
    # An unencrypted vault shares vault.db with import_zips.py and match_nhentai.py, which may run while the
    # vault is up. Wait for their writes (DB_BUSY_SECONDS) instead of answering "database is locked" after
    # sqlite3's default 5 s. An encrypted vault keeps its index in memory and shares it with nobody.
    _db = sqlite3.connect(DB_FILE, check_same_thread=False, timeout=DB_BUSY_SECONDS)
    _db.row_factory = sqlite3.Row
    _db.executescript(SCHEMA)
    _upgrade(_db)
    _db.commit()


def _memory_db(src=None, blob=None):
    db = sqlite3.connect(":memory:", check_same_thread=False)
    if blob is not None:
        db.deserialize(blob)
    elif src is not None:
        src.backup(db)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    _upgrade(db)
    db.commit()
    return db


def save_db():
    """Write the in-memory index to disk, encrypted. Cheap enough to run every few seconds.

    When the index file cannot be written (held open by another program, say), the same index goes to DB_SPARE,
    encrypted too, and _open_with takes the newer of the two. Raises only when that fails as well; the changes then
    still count as unsaved, so db_saver keeps trying, the pages show it, and UNSAVED_NOTE tells the next unlock.
    False: nothing was written, as the vault is not open (or is being locked, which saves by itself)."""
    if state["mode"] != "unlocked":
        return False
    with _save_lock:
        with _db_lock:
            data, changes = _index_copy()
        _write_index(data, changes)
    return True


def _index_copy():
    """(the index as bytes, its change count). Call with _db_lock held. Each copy gets the next number (sqlite's
    user_version, which travels in the file), so the newer of two saved copies can be told apart."""
    number = _db.execute("PRAGMA user_version").fetchone()[0] + 1
    _db.execute(f"PRAGMA user_version={number}")
    return _db.serialize(), _db.total_changes


def _write_index(data, changes):
    try:
        vaultcrypt.write_atomic(DB_ENC, store.cipher.seal(data, DB_AAD))
        done = [DB_SPARE, UNSAVED_NOTE]
    except Exception as e:
        try:
            vaultcrypt.write_atomic(DB_SPARE, store.cipher.seal(data, SPARE_AAD))
            done = [UNSAVED_NOTE]
        except Exception:
            state["save_error"] = _why_unsaved(e)
            _note_unsaved()
            raise e from None
    state.update(saved_changes=changes, saved_at=time.time(), save_error=None)
    for path in done:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass        # the next save tries again
    if DB_FILE.exists():        # left by an encryption that was interrupted; the encrypted index has it all now
        try:
            _delete_plain_db()
        except OSError:
            pass


def _why_unsaved(e):
    """The reason in words, without paths."""
    if isinstance(e, OSError) and (e.errno == errno.ENOSPC or getattr(e, "winerror", None) in (39, 112)):
        return "the disk is full"
    if isinstance(e, PermissionError):
        return "another program is using the file, or it may not be written"
    return f"the file could not be written ({type(e).__name__})"


def _note_unsaved():
    """Leave word for the next unlock that changes are missing. Times and the reason only, so it is readable."""
    try:
        UNSAVED_NOTE.write_text(json.dumps({"since": state.get("saved_at"), "reason": state.get("save_error")}))
    except OSError:
        pass


def _read_unsaved_note():
    """The warning for changes a previous run could not save, or None."""
    try:
        note = json.loads(UNSAVED_NOTE.read_text())
        since = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(note["since"]))
        reason = str(note["reason"])[:120]
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        since, reason = "the last save", "the reason was not recorded"
    return (f"The vault closed before it could save its last changes: it could not save the index, because {reason}. "
            f"What was added or changed after {since} is missing.")


def warning_view():
    """What the owner should know, or None: a save failing right now first, then what was found at unlock."""
    found = [state.get("warning")]
    if state["mode"] == "unlocked" and state.get("save_error"):
        found.insert(0, f"The vault cannot save its changes: {state['save_error']}. It keeps trying. "
                        "Locking or restarting now loses what was changed since.")
    return " ".join(w for w in found if w) or None


def add_warning(text):
    state["warning"] = " ".join(w for w in (state.get("warning"), text) if w)
    print(text, flush=True)


def db_saver():
    while True:
        time.sleep(2)
        try:
            if _db.total_changes != state.get("saved_changes"):
                save_db()
        except Exception as e:
            print(f"Could not save the index: {type(e).__name__}")


def _delete_plain_db():
    for suffix in ("", "-journal", "-wal", "-shm"):
        try:
            (DATA / f"vault.db{suffix}").unlink()
        except FileNotFoundError:
            pass


def _refuse_while_locking():
    if state["locking"]:
        raise RuntimeError("The vault is locking. Try again in a moment.")


def unlock(passphrase):
    with _unlock_lock:
        _refuse_while_locking()
        if state["mode"] != "locked":
            return
        try:
            key = vaultcrypt.open_keyfile(KEY_FILE, passphrase)
        except vaultcrypt.WrongPassphrase:
            time.sleep(1)           # slows guessing down further (scrypt already costs ~0.5 s a try)
            raise
        _open_with(key)
        enroll_device_key(key)


def unlock_device():
    """GitHub unlock: open with the copy of the key this Windows account holds. False if there is none yet."""
    with _unlock_lock:
        _refuse_while_locking()
        if state["mode"] != "locked":
            return True
        if not GATED or not DEVICE_KEY.exists():
            return False
        if not DB_ENC.exists() and not DB_SPARE.exists():
            return False        # only an index proves this copy of the key is the right one; the passphrase proves itself
        key = vaultcrypt.dpapi_unprotect(DEVICE_KEY.read_bytes())
        _open_with(key)
        print("Unlocked by a GitHub sign-in", flush=True)
        return True


def enroll_device_key(key):
    """After a passphrase unlock: keep (or refresh) the Windows-wrapped copy used by GitHub unlock."""
    if not GATED:
        return
    try:
        if DEVICE_KEY.exists() and vaultcrypt.dpapi_unprotect(DEVICE_KEY.read_bytes()) == key:
            return
    except OSError:
        pass
    vaultcrypt.write_atomic(DEVICE_KEY, vaultcrypt.dpapi_protect(key))
    print("GitHub unlock is now set up", flush=True)


def _open_index(cipher, path, aad):
    try:
        return _memory_db(blob=cipher.open_blob(path.read_bytes(), aad))
    except (vaultcrypt.InvalidTag, ValueError, sqlite3.DatabaseError):
        raise RuntimeError("The index is damaged or belongs to another key. Nothing was changed.") from None


def _newer_spare(cipher, db):
    """The index in DB_SPARE when it is newer than db, else None. db has just been opened, so the key is right and a spare
    that does not open is damaged: it is put aside. One that cannot be read now (OSError) stops the unlock instead:
    opening without it would drop the changes only it has."""
    if not DB_SPARE.exists():
        return None
    try:
        spare = _open_index(cipher, DB_SPARE, SPARE_AAD)
    except RuntimeError:
        os.replace(DB_SPARE, DB_SPARE.with_name(DB_SPARE.name + ".damaged"))
        add_warning("The spare copy of the index was damaged and was not used. The latest changes may be missing.")
        return None
    number = lambda d: d.execute("PRAGMA user_version").fetchone()[0]
    if number(spare) > number(db):
        return spare
    spare.close()
    return None


def _open_with(key):
    global _db
    cipher = vaultcrypt.Cipher(key)
    state["warning"] = None
    # A wrong key (a stale Windows copy) fails at the first index it is tried on, before anything changes.
    if DB_ENC.exists():
        db = _open_index(cipher, DB_ENC, DB_AAD)
        if spare := _newer_spare(cipher, db):
            db.close()
            db = spare
    elif DB_SPARE.exists():     # the first encrypted index could only be written there
        db = _open_index(cipher, DB_SPARE, SPARE_AAD)
    elif DB_FILE.exists():      # encryption was interrupted before the index was converted
        src = sqlite3.connect(DB_FILE)
        db = _memory_db(src=src)
        src.close()
    else:
        db = _memory_db()
    _db, store.cipher = db, cipher
    state.update(mode="unlocked", locked_since=None, saved_at=time.time())
    start_idle_locker()         # first: whatever fails below, an open vault locks itself again
    if lost := _read_unsaved_note():
        add_warning(lost)
    try:
        save_db()
    except Exception as e:      # shown on the pages (warning_view); db_saver keeps trying
        print(f"Could not save the index: {type(e).__name__}", flush=True)
    try:
        ensure_inbox_key()
    except Exception as e:
        add_warning(f"The key for links added while locked could not be saved ({type(e).__name__}).")
    start_engine()
    try:
        drain_inbox()
    except Exception as e:      # the inbox is still there for the next unlock
        print(f"Could not queue the links added while locked: {type(e).__name__}", flush=True)


def encrypt_vault(passphrase):
    """First-time encryption of a plain vault: the index right away, the files in the background."""
    global _db
    with _unlock_lock:
        if state["mode"] != "plain":
            raise RuntimeError("The vault is already encrypted")
        key = vaultcrypt.create_keyfile(KEY_FILE, passphrase)
        enroll_device_key(key)
        with _db_lock:
            old, _db = _db, _memory_db(src=_db)
            store.cipher = vaultcrypt.Cipher(key)
            state.update(mode="unlocked", saved_at=time.time())
            old.close()
        start_idle_locker()     # first, as in _open_with
        threading.Thread(target=db_saver, daemon=True).start()
        try:
            save_db()           # then deletes the plain index; until it works, that one stays as the only saved copy
        except Exception as e:
            print(f"Could not save the index: {type(e).__name__}", flush=True)
        try:
            ensure_inbox_key()
        except Exception as e:
            add_warning(f"The key for links added while locked could not be saved ({type(e).__name__}).")
        threading.Thread(target=migrate_files, daemon=True).start()


# ---- adding while locked (see vaultcrypt.seal_to): the locked vault can seal new links but never read them back.
_inbox_lock = threading.Lock()


def ensure_inbox_key():
    """Needs the data key, so it runs once unlocked. Made the first time; afterwards checked.

    The public half has to sit on disk readable (a locked vault seals to it), so someone with access to the disk
    could swap in their own and read what is added while locked. It can't be protected while locked, but the
    swap is caught here at the next unlock: the public key must be the one that belongs to the sealed private
    key. If it isn't, a new pair is made and the vault page shows a warning."""
    try:
        doc = json.loads(INBOX_KEY.read_text())
    except (OSError, ValueError):
        doc = None
    if doc:
        try:
            priv = store.cipher.open_blob(vaultcrypt.unb64(doc["private"]), INBOX_AAD)
            if vaultcrypt.inbox_public(priv) == vaultcrypt.unb64(doc["public"]):
                return
            add_warning("The key for links added while locked had been replaced on disk, so links added "
                        "while the vault was locked may have been read by someone else. A new key was made.")
        except Exception:
            add_warning("The key for links added while locked was damaged. A new key was made.")
    priv, pub = vaultcrypt.new_inbox_keypair()
    doc = {"v": 1, "public": vaultcrypt.b64(pub), "private": vaultcrypt.b64(store.cipher.seal(priv, INBOX_AAD))}
    vaultcrypt.write_atomic(INBOX_KEY, json.dumps(doc, indent=1).encode())


def inbox_count():
    try:
        with open(INBOX, "rb") as f:
            return sum(1 for line in f if line.strip())
    except OSError:
        return 0


def save_locked(text):
    """POST /api/save on a locked vault: check each link, seal the good ones into the inbox."""
    try:
        pub = vaultcrypt.unb64(json.loads(INBOX_KEY.read_text())["public"])
    except (OSError, ValueError, KeyError):
        return None     # no inbox key yet: it is made at the next unlock
    out, keep = [], []
    for tok in re.split(r"[\s,]+", text or ""):
        tok = tok.strip()
        if not tok:
            continue
        m = re.fullmatch(r"#?(\d{1,8})", tok) or re.search(r"nhentai\.(?:net|to|xxx)/g/(\d+)", tok)
        if m:
            keep.append(str(int(m.group(1))))
            out.append({"kind": "gallery", "id": int(m.group(1)), "status": "waiting for unlock"})
        elif video_site_ok(tok):
            keep.append(normalize_video_url(tok))
            out.append({"kind": "video", "id": None, "status": "waiting for unlock"})
        elif re.match(r"https?://", tok):
            out.append({"kind": "unknown", "input": tok[:200], "status": "site not allowed"})
        else:
            out.append({"kind": "unknown", "input": tok, "status": "ignored"})
    if keep:
        line = vaultcrypt.b64(vaultcrypt.seal_to(pub, " ".join(keep).encode("utf-8"))) + "\n"
        with _inbox_lock, open(INBOX, "a", encoding="ascii") as f:
            f.write(line)
            f.flush()
            os.fsync(f.fileno())
    return out


def drain_inbox():
    """At unlock: queue everything added while locked, then forget the inbox."""
    with _inbox_lock:
        try:
            lines = INBOX.read_text(encoding="ascii").split()
        except OSError:
            return
        try:
            priv = store.cipher.open_blob(vaultcrypt.unb64(json.loads(INBOX_KEY.read_text())["private"]), INBOX_AAD)
        except Exception as e:
            print(f"Could not open the inbox key: {e}", flush=True)
            return
        queued = 0
        for line in lines:
            try:
                text = vaultcrypt.open_sealed(priv, vaultcrypt.unb64(line)).decode("utf-8")
            except Exception:
                continue    # damaged entry: skip it rather than lose the rest
            queued += sum(1 for r in save_input(text) if r["kind"] != "unknown")
        if not save_db():       # not saved (or it raises): keep the inbox, its links are not on disk anywhere else yet
            return
        INBOX.unlink(missing_ok=True)
        if lines:
            print(f"Queued {queued} link(s) added while locked", flush=True)


def migrate_files():
    """Encrypt files still in the old plain folders, one at a time, removing each plain copy once its
    encrypted copy is safely on disk. Safe to interrupt: it carries on at the next unlock."""
    work = [(kind, d) for kind, root in (("galleries", GALLERIES), ("videos", VIDEOS), ("images", IMAGES), ("text", TEXTS))
            if root.is_dir()
            for d in root.iterdir() if d.is_dir() and d.name.isdigit()]
    if not work:
        return
    total = sum(1 for _, d in work for f in d.iterdir() if f.is_file())
    state["migrate"] = {"done": 0, "total": total}
    for kind, d in work:
        rid = int(d.name)
        for f in list(d.iterdir()):
            if not f.is_file():
                continue
            if not f.name.endswith(".part"):
                try:
                    dest = store.epath(kind, rid, f.name)
                except ValueError:      # a name the vault would never serve: drop it with the plain copy
                    dest = None
                # A copy that is already there (from an interrupted run) counts only if it reads back.
                if dest and not (dest.exists() and store.cipher.is_whole(dest, store.aad(kind, rid, f.name))):
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    store.cipher.write_file(dest, vaultcrypt.file_chunks(f), store.aad(kind, rid, f.name))
            try:
                f.unlink()
            except OSError:
                pass
            state["migrate"]["done"] += 1
        try:
            d.rmdir()
        except OSError:
            pass
    for root in (GALLERIES, VIDEOS, IMAGES, TEXTS):
        try:
            root.rmdir()
        except OSError:
            pass
    state["migrate"] = None


def change_passphrase(old, new):
    with _unlock_lock:
        vaultcrypt.rewrap_keyfile(KEY_FILE, old, new)


_last_activity = [time.monotonic()]


def touch():
    _last_activity[0] = time.monotonic()


def system_idle_seconds():
    """Seconds since the last keyboard or mouse input on this PC (Windows), or None elsewhere."""
    if os.name != "nt":
        return None
    import ctypes

    class LastInputInfo(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]

    info = LastInputInfo(ctypes.sizeof(LastInputInfo), 0)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
        return None
    now = ctypes.windll.kernel32.GetTickCount() & 0xFFFFFFFF
    return ((now - info.dwTime) & 0xFFFFFFFF) / 1000


def away_seconds():
    used = time.monotonic() - _last_activity[0]
    # Reachable from outside (GitHub unlock on): what counts is using the vault, from anywhere. Someone typing at
    # this PC must not keep it open for a browser somewhere else.
    if GATED:
        return used
    idle = system_idle_seconds()
    return idle if idle is not None else used


def translation_holds_lock(on, last_done, now, idle, reading=False):
    """The idle lock waits while background translation is getting somewhere: a page is being read now, or one was
    finished within the idle time. With the worker PC away or nothing left to do it locks as usual."""
    return bool(on) and (reading or (last_done > 0 and now - last_done < idle))


def _translation_holds_lock():
    try:
        on = setting("translate", "on") == "on"
    except Exception:           # the index is gone (locking): nothing to wait for
        return False
    return translation_holds_lock(on, _text_last_done[0], time.monotonic(), IDLE_LOCK_SECONDS, bool(_text_now))


def idle_locker():
    """Lock once you've been away from keyboard and mouse for IDLE_LOCK_SECONDS (later while pages are being
    translated, see translation_holds_lock)."""
    while True:
        time.sleep(max(1.0, min(30.0, IDLE_LOCK_SECONDS / 4)))
        try:
            if state["mode"] == "unlocked" and away_seconds() >= IDLE_LOCK_SECONDS and not _translation_holds_lock():
                print(f"Locked after {IDLE_LOCK_SECONDS / 60:g} minutes " + ("without use" if GATED else "away from keyboard and mouse"), flush=True)
                lock_and_restart()
        except Exception as e:      # this thread must never end: without it the vault stays open for good
            print(f"The idle check failed, trying again: {type(e).__name__}", flush=True)


def start_idle_locker():
    touch()
    if IDLE_LOCK_SECONDS > 0:
        threading.Thread(target=idle_locker, daemon=True).start()


def kill_tree(proc):
    """Stop a helper program and anything it started. (An ffmpeg installed by Chocolatey or Scoop is a small
    launcher: killing only that would leave the real one running, still reading unencrypted files in TMP.)"""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True,
                           creationflags=subprocess.CREATE_NO_WINDOW, timeout=10)
        proc.kill()
    except (OSError, subprocess.SubprocessError):
        pass


def _stop_helpers():
    for stop in [*(lambda p=p: kill_tree(p) for p in list(_procs)), llm.stop_now]:
        try:
            stop()
        except Exception as e:
            print(f"A helper program did not stop cleanly: {type(e).__name__}", flush=True)


def _save_for_lock():
    """The last save. From here on nothing can change the index: _db_lock is kept until the process ends. Downloads are
    stopped only after the copy is taken, so they are saved as running and resume at the next unlock."""
    try:
        _last_save()
    finally:
        _stop_helpers()


def _last_save():
    _save_lock.acquire()        # a save under way must not put its older copy over this one
    _db_lock.acquire()
    if _db.total_changes == state.get("saved_changes"):
        return
    data, changes = _index_copy()
    end = time.monotonic() + LOCK_SAVE_SECONDS
    stopped = False
    while True:
        try:
            _write_index(data, changes)
            break
        except Exception as e:
            print(f"Could not save the index: {type(e).__name__}", flush=True)
            if stopped and time.monotonic() >= end:
                break           # noted for the next unlock (_note_unsaved)
        if not stopped:
            stopped = True
            _stop_helpers()
            shutil.rmtree(TMP, ignore_errors=True)      # unfinished downloads: emptied at every start anyway
        time.sleep(0.5)


def _lock_overdue(code):
    """Something in the lock hangs (a drive that went away): stop the helpers, which would outlive this process and go
    on writing unencrypted files, leave a note if that can still be written, and go."""
    helpers = threading.Thread(target=_stop_helpers, daemon=True)
    helpers.start()
    if state.get("saved_changes") != _db.total_changes:
        state["save_error"] = state.get("save_error") or "the disk did not answer"
        note = threading.Thread(target=_note_unsaved, daemon=True)
        note.start()
        note.join(3)
    helpers.join(15)
    os._exit(code)


def lock_and_restart(code=LOCK_EXIT):
    """Lock: save, stop downloads, and end the process so the key leaves memory with it.
    start.bat starts the vault again, which comes back locked.

    Locking wins over saving: the process always ends. An open vault nobody is watching exposes everything in it,
    while a failed save loses at most the changes since the last good one, and the next unlock says so."""
    try:
        state["locking"] = True
        state["mode"] = "locked"        # answer "locked" at once; nothing is served while the last save runs
        overdue = threading.Timer(LOCK_HARD_SECONDS, _lock_overdue, (code,))
        overdue.daemon = True
        overdue.start()
        _save_for_lock()
    finally:
        os._exit(code)


# ------------------------------------------------------------------- file store

SAFE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.\-]{0,99}")


GUEST_API = re.compile(r"/api/(?:(?:galleries|videos|images)(?:/\d{1,12})?|images/tags|tags|suggest)/?")


def guest_may(method, path):
    """What a guest link may do (the same list as NewsMap's routes/vault.js): read the page shell, the media and
    the library listings. No writes, queue, stats, status or lock state."""
    return method == "GET" and "%" not in path and (not path.startswith("/api/") or bool(GUEST_API.fullmatch(path)))


def safe_name(name):
    """File names come from nhentai's API and yt-dlp. Only plain names like "12.webp" are ever used as one:
    no slashes or backslashes, no "..", no drive letters, nothing that could point outside the vault."""
    if not isinstance(name, str) or not SAFE_NAME.fullmatch(name) or ".." in name:
        raise ValueError(f"unsafe file name: {str(name)[:60]!r}")
    return name


class Store:
    """Gallery and video files. Plain: data/<kind>/<id>/<name>. Encrypted: data/store/<hmac>/<hmac>, where
    files not yet moved over by migrate_files() are still read from the plain folders."""
    cipher = None

    @staticmethod
    def aad(kind, rid, name):
        """What an encrypted file is bound to: it only decrypts in that one place."""
        return f"{kind}/{int(rid)}/{name}".encode()

    def legacy(self, kind, rid, name=None):
        d = DATA / kind / str(int(rid))
        return d / safe_name(name) if name else d

    def edir(self, kind, rid):
        return STORE / self.cipher.name(f"{kind}/{rid}")

    def epath(self, kind, rid, name):
        return self.edir(kind, rid) / self.cipher.name(safe_name(name))

    def exists(self, kind, rid, name):
        if self.cipher and self.epath(kind, rid, name).is_file():
            return True
        p = self.legacy(kind, rid, name)
        return p.is_file() and p.stat().st_size > 0

    def write(self, kind, rid, name, data):
        if self.cipher:
            self.edir(kind, rid).mkdir(parents=True, exist_ok=True)
            self.cipher.write_file(self.epath(kind, rid, name), [data], self.aad(kind, rid, name))
        else:
            self.legacy(kind, rid).mkdir(parents=True, exist_ok=True)
            vaultcrypt.write_atomic(self.legacy(kind, rid, name), data)

    def put_file(self, kind, rid, name, src):
        """Move a finished file (from TMP) into the store."""
        if self.cipher:
            self.edir(kind, rid).mkdir(parents=True, exist_ok=True)
            self.cipher.write_file(self.epath(kind, rid, name), vaultcrypt.file_chunks(src), self.aad(kind, rid, name))
            src.unlink()
        else:
            self.legacy(kind, rid).mkdir(parents=True, exist_ok=True)
            with open(src, "r+b") as f:
                os.fsync(f.fileno())        # other programs wrote it: on the disk before it counts as saved
            os.replace(src, self.legacy(kind, rid, name))

    def open(self, kind, rid, name):
        """(size, read(start, length) -> chunks), or None."""
        if self.cipher:
            p = self.epath(kind, rid, name)
            if p.is_file():
                aad = self.aad(kind, rid, name)
                return vaultcrypt.file_plain_size(p), lambda s, n: self.cipher.read_file(p, s, n, aad)
        p = self.legacy(kind, rid, name)
        if p.is_file():
            return p.stat().st_size, lambda s, n: _plain_range(p, s, n)
        return None

    def remove(self, kind, rid):
        if self.cipher:
            shutil.rmtree(self.edir(kind, rid), ignore_errors=True)
        shutil.rmtree(self.legacy(kind, rid), ignore_errors=True)


def _plain_range(path, start, length):
    with open(path, "rb") as f:
        f.seek(start)
        while length > 0:
            chunk = f.read(min(256 * 1024, length))
            if not chunk:
                return
            length -= len(chunk)
            yield chunk


store = Store()


def q(sql, args=()):
    with _db_lock:
        return [dict(r) for r in _db.execute(sql, args).fetchall()]


def q1(sql, args=()):
    rows = q(sql, args)
    return rows[0] if rows else None


def x(sql, args=()):
    with _db_lock:
        cur = _db.execute(sql, args)
        _db.commit()
        return cur


# ------------------------------------------------------------------ networking

def http_get(url, timeout=40):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def nh_api(path):
    last = None
    for attempt in range(4):
        try:
            return json.loads(http_get(NH_API + path))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise RuntimeError("Gallery not found on nhentai") from None
            last = e
            wait = int(e.headers.get("Retry-After") or 0) if e.code == 429 else 0
            time.sleep(min(wait or 3 * (attempt + 1), 60))
        except Exception as e:  # network trouble
            last = e
            time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"nhentai API failed: {last}")


_cdn = {"t": 0, "image": ["https://i1.nhentai.net"], "thumb": ["https://t1.nhentai.net"]}


def cdn():
    if time.time() - _cdn["t"] > 3600:
        try:
            c = nh_api("/cdn")
            _cdn["image"] = c.get("image_servers") or _cdn["image"]
            _cdn["thumb"] = c.get("thumb_servers") or _cdn["thumb"]
        except Exception:
            pass
        _cdn["t"] = time.time()
    return _cdn


def fetch_file(servers, path, gid, seed=0):
    """Download servers[i]/path into the gallery's files, rotating servers on failure. Skips existing files."""
    name = path.rsplit("/", 1)[-1]
    if store.exists("galleries", gid, name):
        return
    last = None
    for attempt in range(5):
        base = servers[(seed + attempt) % len(servers)]
        try:
            data = http_get(f"{base}/{path}")
            if not data:
                raise RuntimeError("empty response")
            store.write("galleries", gid, name, data)
            return
        except urllib.error.HTTPError as e:
            last = e
            if e.code == 429:
                time.sleep(min(int(e.headers.get("Retry-After") or 5), 60))
            else:
                time.sleep(1 + attempt)
        except Exception as e:
            last = e
            time.sleep(1 + attempt)
    raise RuntimeError(f"{path}: {last}")


# ------------------------------------------------------------- gallery archive

gallery_q = queue.Queue()
video_q = queue.Queue()
_pending_g = set()
_pending_v = set()
_pending_lock = threading.Lock()


def enqueue_gallery(gid):
    gid = int(gid)
    row = q1("SELECT status FROM galleries WHERE id=?", (gid,))
    if row and row["status"] == "complete":
        return "complete"
    with _pending_lock:
        if gid in _pending_g:
            return row["status"] if row else "queued"
        _pending_g.add(gid)
    if row:
        x("UPDATE galleries SET status='queued', error=NULL WHERE id=?", (gid,))
    else:
        x("INSERT INTO galleries(id, title_en, title_pretty, saved_at, status) VALUES(?,?,?,?, 'queued')",
          (gid, f"#{gid}", f"#{gid}", int(time.time())))
    gallery_q.put(gid)
    return "queued"


def store_gallery_meta(gid, m):
    # Everything here comes from nhentai's API, so it is checked before it is stored: file names must be plain
    # names (see safe_name), numbers must be numbers, text must be text.
    t = m.get("title") or {}
    cover, thumb = m.get("cover") or {}, m.get("thumbnail") or {}
    base = lambda p: safe_name(p.rsplit("/", 1)[-1]) if isinstance(p, str) and p else None
    text = lambda v: v if isinstance(v, str) else None
    pages = m.get("pages") or []
    with _db_lock:
        _db.execute(
            """UPDATE galleries SET media_id=?, title_en=?, title_jp=?, title_pretty=?, num_pages=?,
               upload_date=?, cover_file=?, cover_w=?, cover_h=?, thumb_file=?, thumb_w=?, thumb_h=?,
               raw_json=? WHERE id=?""",
            (str(m["media_id"])[:40] if m.get("media_id") is not None else None, text(t.get("english")) or text(t.get("pretty")) or f"#{gid}",
             text(t.get("japanese")), text(t.get("pretty")) or text(t.get("english")),
             len(pages) or num(m.get("num_pages")) or 0,
             num(m.get("upload_date")), base(cover.get("path")), num(cover.get("width")), num(cover.get("height")),
             base(thumb.get("path")), num(thumb.get("width")), num(thumb.get("height")),
             json.dumps({k: v for k, v in m.items() if k != "comments"}), gid))
        _db.execute("DELETE FROM gallery_tags WHERE gallery_id=?", (gid,))
        for tag in m.get("tags") or []:
            if num(tag.get("id")) is None or not all(isinstance(tag.get(k), str) for k in ("type", "name")):
                continue
            _db.execute("INSERT OR REPLACE INTO tags(id, type, name, slug) VALUES(?,?,?,?)",
                        (num(tag["id"]), tag["type"], tag["name"], text(tag.get("slug")) or tag["name"]))
            _db.execute("INSERT OR IGNORE INTO gallery_tags VALUES(?,?)", (gid, num(tag["id"])))
        _db.execute("DELETE FROM pages WHERE gallery_id=?", (gid,))
        for p in pages:
            _db.execute("INSERT INTO pages VALUES(?,?,?,?,?,?,?,?)",
                        (gid, num(p.get("number")), base(p.get("path")), base(p.get("thumbnail")), num(p.get("width")),
                         num(p.get("height")), num(p.get("thumbnail_width")), num(p.get("thumbnail_height"))))
        _db.commit()


def num(v):
    """An integer from untrusted data, or None."""
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, str) and re.fullmatch(r"-?\d{1,15}", v.strip()):
        return int(v)
    return None


def archive_gallery(gid):
    x("UPDATE galleries SET status='downloading', error=NULL WHERE id=?", (gid,))
    row = q1("SELECT raw_json FROM galleries WHERE id=?", (gid,))
    try:
        m = nh_api(f"/galleries/{gid}")
    except Exception:
        # Site unreachable/removed: fall back to metadata we already hold, if any.
        if not (row and row["raw_json"]):
            raise
        m = json.loads(row["raw_json"])
    store_gallery_meta(gid, m)
    servers = cdn()
    done = {"n": 0}
    lock = threading.Lock()
    errors = []

    def job(kind, path, number):
        try:
            fetch_file(servers[kind], path, gid, seed=number)
            if kind == "image":
                with lock:
                    done["n"] += 1
                    n = done["n"]
                if n % 3 == 0:
                    x("UPDATE galleries SET pages_done=? WHERE id=?", (n, gid))
        except Exception as e:
            errors.append(str(e))

    jobs = []
    for key in ("cover", "thumbnail"):
        if (m.get(key) or {}).get("path"):
            jobs.append(("thumb", m[key]["path"], 0))
    for p in m.get("pages") or []:
        jobs.append(("image", p["path"], p["number"]))
        if p.get("thumbnail"):
            jobs.append(("thumb", p["thumbnail"], p["number"]))
    with ThreadPoolExecutor(4) as pool:
        for j in jobs:
            pool.submit(job, *j)
    if errors:
        x("UPDATE galleries SET status='error', pages_done=?, error=? WHERE id=?",
          (done["n"], f"{len(errors)} file(s) failed - {errors[0]}", gid))
    else:
        x("UPDATE galleries SET status='complete', pages_done=?, error=NULL WHERE id=?", (done["n"], gid))


def gallery_worker():
    while True:
        gid = gallery_q.get()
        try:
            if q1("SELECT 1 FROM galleries WHERE id=?", (gid,)):  # may have been deleted while queued
                archive_gallery(gid)
        except Exception as e:
            x("UPDATE galleries SET status='error', error=? WHERE id=?", (str(e)[:500], gid))
        finally:
            with _pending_lock:
                _pending_g.discard(gid)


# --------------------------------------------------------------- video archive

def normalize_video_url(url):
    u = urllib.parse.urlsplit(url.strip())
    host = u.netloc.lower()
    if host.endswith("youtu.be"):
        return f"https://www.youtube.com/watch?v={u.path.strip('/')}"
    if "youtube.com" in host:
        qs = urllib.parse.parse_qs(u.query)
        if qs.get("v"):
            return f"https://www.youtube.com/watch?v={qs['v'][0]}"
        m = re.match(r"/(?:shorts|live|embed)/([\w-]+)", u.path)
        if m:
            return f"https://www.youtube.com/watch?v={m.group(1)}"
    return urllib.parse.urlunsplit((u.scheme, u.netloc, u.path, u.query, ""))


def video_site_ok(url):
    try:
        u = urllib.parse.urlsplit(url)
        host = (u.hostname or "").lower().rstrip(".")
    except ValueError:
        return False
    return u.scheme in ("http", "https") and any(host == s or host.endswith("." + s) for s in VIDEO_SITES)


def site_of(url):
    host = urllib.parse.urlsplit(url).netloc.lower()
    host = re.sub(r"^(www|m)\.", "", host)
    return host.split(".")[0] if host.count(".") == 1 else host.split(".")[-2]


def enqueue_video(url):
    url = normalize_video_url(url)
    row = q1("SELECT id, status FROM videos WHERE url=?", (url,))
    if row and row["status"] == "complete":
        return row["id"], "complete"
    if row:
        vid = row["id"]
    else:
        vid = x("INSERT INTO videos(url, site, title, saved_at) VALUES(?,?,?,?)",
                (url, site_of(url), url, int(time.time()))).lastrowid
    with _pending_lock:
        if vid in _pending_v:
            return vid, row["status"] if row else "queued"
        _pending_v.add(vid)
    x("UPDATE videos SET status='queued', error=NULL, progress=0 WHERE id=?", (vid,))
    video_q.put(vid)
    return vid, "queued"


_procs = set()   # running yt-dlp processes, stopped on Lock
BROWSER_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:140.0) Gecko/20100101 Firefox/140.0"
MEDIA_EXT = (".mp4", ".webm", ".mkv", ".mov", ".m4v")


def run_ytdlp(vid, d, target, extra=()):
    """Run yt-dlp into folder d. Returns (media files, last output lines)."""
    cmd = [sys.executable, "-m", "yt_dlp", "--no-playlist", "--newline", "--no-colors",
           "--write-info-json", "--write-thumbnail", "--convert-thumbnails", "jpg",
           "-f", "bv*+ba/b", "-S", "res:1080,vcodec:h264,acodec:m4a",
           "--merge-output-format", "mp4", "-o", str(d / "video.%(ext)s"), *extra, "--", target]
    if shutil.which("node"):
        cmd[3:3] = ["--js-runtimes", "node"]
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="replace", creationflags=flags)
    _procs.add(proc)
    tail, last = [], 0
    try:
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            m = re.match(r"\[download\]\s+([\d.]+)%", line)
            if m:
                if time.time() - last > 1:
                    last = time.time()
                    x("UPDATE videos SET progress=? WHERE id=?", (float(m.group(1)), vid))
            else:
                tail = (tail + [line])[-12:]
        proc.wait()
    finally:
        _procs.discard(proc)
    media = [f for f in d.glob("video.*") if f.suffix.lower() in MEDIA_EXT] if proc.returncode == 0 else []
    return media, tail


def xvideos_resolve(url):
    """yt-dlp's XVideos extractor lags behind site changes; ask the site's own player endpoint
    for the stream instead. Returns (stream url, metadata dict)."""
    def get(u):
        if not u.startswith("https://"):    # these addresses come from the page: web only, never file:// etc.
            raise RuntimeError("xvideos: unexpected address")
        req = urllib.request.Request(u, headers={"User-Agent": BROWSER_UA, "Referer": url,
                                                 "X-Requested-With": "XMLHttpRequest"})
        with urllib.request.urlopen(req, timeout=40) as r:
            return r.read()

    page = get(url).decode("utf-8", "replace")
    find = lambda pat: (re.search(pat, page) or [None, None])[1]
    eid = find(r"setEncodedIdVideo\('([^']+)'\)") or find(r'"encoded_id_video":"([^"]+)"')
    if not eid:
        raise RuntimeError("xvideos: could not find the video id on the page")
    cdn_id = find(r"setIdCdnHLS\('(\d+)'\)") or "10"
    origin = "{0.scheme}://{0.netloc}".format(urllib.parse.urlsplit(url))
    data = json.loads(get(f"{origin}/html5player/getvideo/{eid}/{cdn_id}"))
    stream = data.get("hls") or data.get("mp4_high") or data.get("mp4_low")
    if not stream or not str(stream).startswith("https://"):
        raise RuntimeError("xvideos: the site returned no stream for this video")
    meta = {"id": eid, "extractor_key": "xvideos"}
    title = find(r"setVideoTitle\('((?:[^'\\]|\\.)*)'\)")
    if title:
        # The page writes the title HTML-escaped ("&ndash;", "&amp;"): store the real characters.
        meta["title"] = html.unescape(re.sub(r"\\(.)", r"\1", title))
    uploader = find(r"setUploaderName\('([^']*)'\)") or find(r'"uploader":"([^"]+)"')
    meta["uploader"] = html.unescape(uploader) if uploader else None
    dur = re.search(r'"duration":\s*"PT(\d+)H(\d+)M(\d+)S"', page)
    if dur:
        meta["duration"] = int(dur[1]) * 3600 + int(dur[2]) * 60 + int(dur[3])
    date = find(r'"uploadDate":\s*"(\d{4}-\d{2}-\d{2})')
    if date:
        meta["upload_date"] = date.replace("-", "")
    tags = find(r'"video_tags":(\[[^\]]*\])')
    if tags:
        try:
            meta["tags"] = [html.unescape(t) for t in json.loads(tags) if isinstance(t, str)]
        except ValueError:
            pass
    thumb = find(r'"thumbnailUrl":\s*\[\s*"([^"]+)"') or find(r"setThumbUrl169\('([^']+)'\)")
    if thumb:
        try:
            meta["thumb_bytes"] = get(thumb)
        except Exception:
            pass
    return stream, meta


def archive_video(vid):
    row = q1("SELECT url FROM videos WHERE id=?", (vid,))
    if not row:
        return
    # yt-dlp needs real files to merge into, so it works in TMP; the result is then moved (encrypted, if the
    # vault is) into the store, and TMP is emptied again.
    d = TMP / f"v{vid}"
    d.mkdir(parents=True, exist_ok=True)
    x("UPDATE videos SET status='downloading', error=NULL WHERE id=?", (vid,))
    try:
        _archive_video(vid, row, d)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _archive_video(vid, row, d):
    override = {}
    media, tail = run_ytdlp(vid, d, row["url"])
    if not media and "xvideos." in row["url"]:
        first_tail = tail
        try:
            stream, override = xvideos_resolve(row["url"])
            media, tail = run_ytdlp(vid, d, stream, ("--referer", row["url"], "--user-agent", BROWSER_UA))
        except Exception as e:
            tail = first_tail + [f"ERROR: fallback failed: {e}"]
    if not media:
        errs = [l for l in tail if l.startswith("ERROR")] or tail[-2:]
        if any("No module named yt_dlp" in l for l in tail):
            errs = ["yt-dlp is not installed. Run:  python -m pip install -U \"yt-dlp[default]\""]
        raise RuntimeError(" | ".join(errs)[:600] or "yt-dlp failed")
    info = {}
    info_file = d / "video.info.json"
    if info_file.exists():
        info = json.loads(info_file.read_text(encoding="utf-8"))
    thumb = d / "video.jpg"
    if override.get("thumb_bytes"):
        thumb.write_bytes(override.pop("thumb_bytes"))
    info.update({k: v for k, v in override.items() if v})
    has_thumb = thumb.exists()
    for f in (media[0], thumb, info_file):
        if f.exists():
            store.put_file("videos", vid, f.name, f)
    x("""UPDATE videos SET status='complete', progress=100, file=?, thumb_file=?, title=?, uploader=?,
         duration=?, upload_date=?, ext_id=?, site=?, tags=?, description=? WHERE id=?""",
      (media[0].name, thumb.name if has_thumb else None, info.get("title") or row["url"],
       info.get("uploader") or info.get("channel"), int(info.get("duration") or 0),
       info.get("upload_date"), info.get("id"),
       (info.get("extractor_key") or site_of(row["url"])).lower(),
       json.dumps((info.get("tags") or [])[:40]), (info.get("description") or "")[:4000], vid))
    _shrink_wake.set()


def video_worker():
    while True:
        vid = video_q.get()
        try:
            archive_video(vid)
        except Exception as e:
            x("UPDATE videos SET status='error', error=? WHERE id=?", (str(e)[:600], vid))
        finally:
            with _pending_lock:
                _pending_v.discard(vid)


# ----------------------------------------------------------- shrinking videos
# Videos are saved as H.264. With "Shrink videos" on, each one is re-encoded as HEVC (H.265) at SHRINK_RATE of the
# original's bit rate: on the graphics card when it has an encoder (NVENC), otherwise on the CPU. The original is
# replaced only after the new copy has passed every check in _shrink_one; a video that fails one, or would not come
# out at least SHRINK_MIN_SAVING smaller, is kept as it is and not tried again. This loses a little quality and
# cannot be undone. Like a download, the work is done in TMP on unencrypted copies (emptied on every start).
#   videos.shrink:  NULL not tried yet | "done:<bytes before>:<bytes after>" | "kept:<why>" | "failed:<why>"
SHRINK_RATE = 0.7              # measured on a 1080p clip: about a third smaller, VMAF 90 against the original
SHRINK_MIN_SAVING = 0.15
SHRINK_QUIET_SECONDS = 600      # a video played this recently is left alone for now
_QUIET = (subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS) if os.name == "nt" else 0
_shrink_wake = threading.Event()
_shrink_now = {}                # the video being worked on: id, title, progress
_shrink_later = {}              # video id -> when to try again
_shrink_proc = [None]
_watched = {}                   # video id -> when it was last played
_encoder = []


def setting(key, default=None):
    r = q1("SELECT value FROM settings WHERE key=?", (key,))
    return r["value"] if r else default


def set_setting(key, value):
    x("INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


def have_ffmpeg():
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def _tool(cmd, on_line=None):
    """Run ffmpeg or ffprobe (stopped on Lock, like yt-dlp). Returns (exit code, output)."""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, text=True,
                            encoding="utf-8", errors="replace", creationflags=_QUIET)
    _procs.add(proc)
    _shrink_proc[0] = proc
    out = []
    try:
        for line in proc.stdout:
            if not (on_line and on_line(line)):
                out.append(line)
                del out[:-200]
        proc.wait()
    finally:
        _procs.discard(proc)
        _shrink_proc[0] = None
    return proc.returncode, "".join(out)


def _probe(path):
    code, out = _tool(["ffprobe", "-v", "quiet", "-show_entries",
                       "format=duration:stream=codec_type,codec_name,width,height,bit_rate:stream_disposition=attached_pic",
                       "-of", "json", str(path)])
    if code:
        raise RuntimeError("could not read the video")
    doc = json.loads(out)
    streams = doc.get("streams") or []
    return {"duration": float((doc.get("format") or {}).get("duration") or 0),
            "video": [s for s in streams if s.get("codec_type") == "video"
                      and not (s.get("disposition") or {}).get("attached_pic")],
            "audio": [s.get("codec_name") for s in streams if s.get("codec_type") == "audio"]}


def _hevc_encoder():
    """The graphics card's encoder when a tiny test encode works on it, otherwise x265 on the CPU."""
    if not _encoder:
        code, _ = _tool(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=640x360:d=0.2",
                         "-c:v", "hevc_nvenc", "-f", "null", "-"])
        _encoder.append("hevc_nvenc" if code == 0 else "libx265")
        print(f"Shrinking videos with {_encoder[0]}", flush=True)
    return _encoder[0]


def _shrink_one(vid, d):
    """Returns what to record in videos.shrink, or None to try this video again later."""
    row = q1("SELECT file FROM videos WHERE id=? AND status='complete'", (vid,))
    if not row or not row["file"]:
        return "kept:no file"
    name = row["file"]
    if not name.lower().endswith(".mp4"):
        return "kept:not an MP4"
    if time.monotonic() - _watched.get(vid, -1e9) < SHRINK_QUIET_SECONDS:
        return None
    found = store.open("videos", vid, name)
    if not found or not found[0]:
        return "kept:file missing"
    size, read = found
    src, out = d / "src.mp4", d / "out.mp4"
    with open(src, "wb") as f:
        for chunk in read(0, size):
            f.write(chunk)
    old = _probe(src)
    if len(old["video"]) != 1:
        return "kept:not a single video track"
    v, dur = old["video"][0], old["duration"]
    if v.get("codec_name") != "h264":
        return f"kept:already {v.get('codec_name')}"
    if dur <= 0:
        return "kept:unknown length"
    rate = int(v.get("bit_rate") or 0) or int(size * 8 / dur)
    target = max(int(rate * SHRINK_RATE), 150_000)
    if _hevc_encoder() == "hevc_nvenc":
        quality = ["-c:v", "hevc_nvenc", "-preset", "p7", "-tune", "hq", "-rc", "vbr", "-cq", "26", "-b:v", "0",
                   "-spatial-aq", "1", "-temporal-aq", "1", "-rc-lookahead", "32", "-multipass", "fullres",
                   "-bf", "4", "-b_ref_mode", "middle"]
    else:
        quality = ["-c:v", "libx265", "-preset", "medium", "-crf", "24", "-x265-params", "log-level=error"]

    def progress(line):
        m = re.match(r"out_time_(?:us|ms)=(\d+)", line)
        if m:
            _shrink_now["progress"] = round(min(int(m[1]) / 1e6 / dur * 100, 99.0), 1)
        # True for a "-progress" line, so only real messages are kept as the log
        return bool(re.match(r"(frame|fps|stream_\w+|bitrate|total_size|out_time\w*|dup_frames|drop_frames|speed|progress)=", line))

    code, log = _tool(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(src), "-map", "0:v:0", "-map", "0:a?",
                       *quality, "-maxrate", str(target), "-bufsize", str(target * 2), "-pix_fmt", "yuv420p",
                       "-tag:v", "hvc1", "-c:a", "copy", "-map_metadata", "0", "-movflags", "+faststart",
                       "-progress", "pipe:1", "-nostats", str(out)], progress)
    if setting("shrink") != "on":
        return None
    if code:
        return "failed:" + (log.strip().splitlines() or ["ffmpeg failed"])[-1][:200]
    # The checks. Same picture size, same sound tracks, same length, and it plays from start to end without an error.
    new = _probe(out)
    same = (len(new["video"]) == 1 and new["video"][0].get("codec_name") == "hevc"
            and (new["video"][0].get("width"), new["video"][0].get("height")) == (v.get("width"), v.get("height"))
            and new["audio"] == old["audio"] and abs(new["duration"] - dur) <= max(1.0, dur * 0.005))
    if not same:
        return "kept:the smaller copy did not match the original"
    _shrink_now["progress"] = 99.5
    code, log = _tool(["ffmpeg", "-v", "error", "-xerror", "-nostdin", "-i", str(out), "-map", "0", "-f", "null", "-"])
    if setting("shrink") != "on":
        return None
    if code or log.strip():
        return "kept:the smaller copy did not play through"
    new_size = out.stat().st_size
    if new_size > size * (1 - SHRINK_MIN_SAVING):
        return f"kept:only {max(round((1 - new_size / size) * 100), 0)}% smaller"
    if time.monotonic() - _watched.get(vid, -1e9) < SHRINK_QUIET_SECONDS:
        return None
    if not q1("SELECT 1 FROM videos WHERE id=? AND status='complete' AND file=?", (vid, name)):
        return None                     # deleted meanwhile
    try:
        store.put_file("videos", vid, name, out)        # takes the original's place in one step
    except OSError:                     # Windows: the original is open, someone is watching it
        if store.cipher:
            p = store.epath("videos", vid, name)
            p.with_name(p.name + ".part").unlink(missing_ok=True)
        return None
    if not q1("SELECT 1 FROM videos WHERE id=?", (vid,)):
        store.remove("videos", vid)     # deleted in that last moment
    return f"done:{size}:{new_size}"


def shrink_worker():
    while True:
        _shrink_wake.wait(60)
        _shrink_wake.clear()
        while state["mode"] != "locked" and have_ffmpeg() and setting("shrink") == "on":
            now = time.monotonic()
            wait = [v for v, t in _shrink_later.items() if t > now]
            row = q1(f"""SELECT id, title FROM videos WHERE status='complete' AND shrink IS NULL
                         AND id NOT IN ({",".join("?" * len(wait))}) ORDER BY id LIMIT 1""", wait)
            if not row:
                break
            vid, d = row["id"], TMP / f"s{row['id']}"
            shutil.rmtree(d, ignore_errors=True)
            d.mkdir(parents=True)
            _shrink_now.update(id=vid, title=row["title"], progress=0)
            try:
                result = _shrink_one(vid, d)
            except Exception as e:
                print(f"Could not shrink video {vid}: {type(e).__name__}: {e}", flush=True)
                result = "failed:" + str(e)[:200]
            finally:
                shutil.rmtree(d, ignore_errors=True)
                _shrink_now.clear()
            if result is None:
                _shrink_later[vid] = time.monotonic() + SHRINK_QUIET_SECONDS
            else:
                x("UPDATE videos SET shrink=? WHERE id=?", (result, vid))


def set_shrink(on):
    if on and not have_ffmpeg():
        raise RuntimeError("ffmpeg is not installed")
    set_setting("shrink", "on" if on else "off")
    if on:
        x("UPDATE videos SET shrink=NULL WHERE shrink LIKE 'failed:%'")     # another go at the ones that broke
        _shrink_later.clear()
        _shrink_wake.set()
    elif _shrink_proc[0]:
        kill_tree(_shrink_proc[0])


def shrink_view():
    out = {"on": setting("shrink") == "on", "ffmpeg": have_ffmpeg(), "total": 0, "done": 0, "kept": 0,
           "before": 0, "after": 0, "now": dict(_shrink_now) or None}
    for r in q("SELECT shrink FROM videos WHERE status='complete'"):
        out["total"] += 1
        kind, _, rest = (r["shrink"] or "").partition(":")
        if kind == "done":
            before, _, after = rest.partition(":")
            out["done"] += 1
            out["before"] += int(before)
            out["after"] += int(after)
        elif kind:
            out["kept"] += 1
    return out


# ----------------------------------------------------------- page text (translation)
# Pages of galleries in another language are read and translated by a local model (pagetext.py), never online.
# The reader asks for the page it shows and the next few (those go first); with "translate" on, every other
# foreign-language page is done in the background while the vault is unlocked. Results are stored like pages
# (kind "text", encrypted in an encrypted vault); the index only records which pages are done.

TEXT_AHEAD = 4                  # pages after the one being read that are queued with it
NOT_FOREIGN = ("english", "translated", "rewrite", "speechless", "text cleaned")
FOREIGN = ("EXISTS(SELECT 1 FROM gallery_tags gt JOIN tags t ON t.id=gt.tag_id WHERE gt.gallery_id=g.id "
           f"AND t.type='language' AND lower(t.name) NOT IN ({','.join('?' * len(NOT_FOREIGN))}))")
llm = pagetext.LlamaServer(OCR_DIR)
_text_wake = threading.Event()
_text_lock = threading.Lock()
_text_wanted = []               # (gallery, page) the reader asked for, most recent first
_text_now = {}                  # the page being read: gallery, page
_text_pause = [0.0]             # after the model failed to start: no new try before this time
_text_pause_reason = [""]       # why, for the Add page (a slow worker PC is not a local model that failed)
_text_retries = pagetext.PageRetries()      # pages that keep failing are put aside, not retried forever
_text_failure = {}              # the last failed model call (when, which page and call, status, message), in memory
_text_last_done = [0.0]         # time.monotonic() of the last page finished (holds the idle lock off, see idle_locker)


def gallery_language(gid):
    r = q1(f"SELECT t.name FROM gallery_tags gt JOIN tags t ON t.id=gt.tag_id WHERE gt.gallery_id=? "
           f"AND t.type='language' AND lower(t.name) NOT IN ({','.join('?' * len(NOT_FOREIGN))})",
           (gid, *NOT_FOREIGN))
    return r["name"].title() if r else ""


def text_want(gid, n):
    """The reader shows page n: read it and the next few first (again, if their boxes were fitted the old way)."""
    for r in q("SELECT number FROM page_text WHERE gallery_id=? AND number BETWEEN ? AND ? AND state='done'",
               (gid, n, n + TEXT_AHEAD)):
        found = store.open("text", gid, f"{r['number']}.json")
        if not found or json.loads(b"".join(found[1](0, found[0]))).get("fit") != pagetext.FIT_VERSION:
            x("DELETE FROM page_text WHERE gallery_id=? AND number=?", (gid, r["number"]))
    rows = q("SELECT p.number FROM pages p WHERE p.gallery_id=? AND p.number BETWEEN ? AND ? AND NOT EXISTS("
             "SELECT 1 FROM page_text pt WHERE pt.gallery_id=p.gallery_id AND pt.number=p.number) ORDER BY p.number",
             (gid, n, n + TEXT_AHEAD))
    with _text_lock:
        new = [(gid, r["number"]) for r in rows]
        _text_wanted[:] = new + [w for w in _text_wanted if w not in new]
        del _text_wanted[200:]
    _text_wake.set()


def _next_text_job():
    with _text_lock:
        while _text_wanted:
            gid, n = _text_wanted.pop(0)
            if not q1("SELECT 1 FROM page_text WHERE gallery_id=? AND number=?", (gid, n)):
                return gid, n
    if setting("translate", "on") != "on":
        return None
    # pages put aside are skipped (at most that many rows are passed over); once only they are left, another pass
    rows = q(f"""SELECT p.gallery_id, p.number FROM pages p JOIN galleries g ON g.id=p.gallery_id
               WHERE g.status='complete' AND {FOREIGN} AND NOT EXISTS(SELECT 1 FROM page_text pt
                 WHERE pt.gallery_id=p.gallery_id AND pt.number=p.number)
               ORDER BY g.saved_at DESC, p.gallery_id, p.number LIMIT ?""",
             (*NOT_FOREIGN, _text_retries.deferred() + 1))
    jobs = [(r["gallery_id"], r["number"]) for r in rows]
    job = next((j for j in jobs if not _text_retries.skip(j)), None)
    if job is None and jobs:
        _text_retries.new_pass()
        job = jobs[0]
    return job


def _read_one(gid, n):
    row = q1("SELECT file FROM pages WHERE gallery_id=? AND number=?", (gid, n))
    found = row and row["file"] and store.open("galleries", gid, row["file"])
    if not found:
        return None
    size, read = found
    Image, _ = _pil()
    image = Image.open(io.BytesIO(b"".join(read(0, size))))
    image.load()
    return pagetext.read_page(image, llm.ensure(), llm.find_text, gallery_language(gid), headers=llm.headers(), model=llm.model)


def text_worker():
    while True:
        _text_wake.wait(30)
        _text_wake.clear()
        while state["mode"] != "locked" and time.time() >= _text_pause[0] and llm.available():
            job = _next_text_job()
            if not job:
                break
            gid, n = job
            _text_now.update(gallery=gid, page=n)
            try:
                result = _read_one(gid, n)
                if result is None:
                    record = ("failed:no page file", 0)
                else:
                    store.write("text", gid, f"{n}.json", json.dumps(result, ensure_ascii=False).encode())
                    record = ("done", len(result["blocks"]))
                    _text_retries.done(job)
                    _text_last_done[0] = time.monotonic()
            except (urllib.error.URLError, ConnectionError, TimeoutError, RuntimeError) as e:
                # The model call failed. The worker PC away or the local model not starting pauses the queue; a
                # page that fails while the server answers is tried a few times, then put aside (still not done)
                # for a later pass and the queue goes on. Nothing is marked.
                kind, reason = pagetext.describe_failure(e, bool(llm.external))
                action, pause = _text_retries.failed(job, kind)
                _text_failure.clear()
                _text_failure.update(at=time.strftime("%Y-%m-%d %H:%M:%S"), gallery=gid, page=n, kind=kind,
                                     action=action, **pagetext.failure_detail(e))
                print(f"Page text: {kind} ({action}): {_text_failure['call']} {_text_failure['status']} after "
                      f"{_text_failure['elapsed']} s: {_text_failure['message']}", flush=True)     # no gallery
                if pause:
                    _text_pause_reason[0] = reason
                    _text_pause[0] = time.time() + pause
                if action != "defer":
                    with _text_lock:
                        _text_wanted.insert(0, job)
                if pause:
                    break
                continue
            except Exception as e:      # this page: a broken picture or a reply that made no sense
                print(f"Page text failed for {gid}/{n}: {type(e).__name__}: {e}", flush=True)
                record = ("failed:" + type(e).__name__, 0)
            finally:
                _text_now.clear()
            if q1("SELECT 1 FROM galleries WHERE id=?", (gid,)):
                x("INSERT OR REPLACE INTO page_text(gallery_id, number, state, blocks) VALUES(?, ?, ?, ?)",
                  (gid, n, *record))
            else:
                store.remove("text", gid)       # deleted meanwhile
        llm.stop_if_idle()


def page_text(gid, n):
    """What the reader shows over page n: its text blocks once read, else where it stands."""
    r = q1("SELECT state FROM page_text WHERE gallery_id=? AND number=?", (gid, n))
    if r and r["state"] == "done":
        found = store.open("text", gid, f"{n}.json")
        if found:
            return {"state": "done", **json.loads(b"".join(found[1](0, found[0])))}
    if r:
        return {"state": "failed"}
    if _text_now.get("gallery") == gid and _text_now.get("page") == n:
        return {"state": "working"}
    with _text_lock:
        queued = (gid, n) in _text_wanted
    if not llm.available():
        return {"state": "unavailable"}
    return {"state": "queued" if queued else "none", "paused": time.time() < _text_pause[0]}


def set_translate(on):
    set_setting("translate", "on" if on else "off")
    if on:
        x("DELETE FROM page_text WHERE state LIKE 'failed:%'")      # another go at the ones that broke
        _text_retries.reset()
        _text_pause[0] = 0
        _text_wake.set()


def translate_view():
    r = q1(f"""SELECT COUNT(*) total, SUM(EXISTS(SELECT 1 FROM page_text pt WHERE pt.gallery_id=p.gallery_id
                 AND pt.number=p.number)) done
               FROM pages p JOIN galleries g ON g.id=p.gallery_id WHERE g.status='complete' AND {FOREIGN}""",
           NOT_FOREIGN)
    now = dict(_text_now)
    return {"on": setting("translate", "on") == "on", "available": llm.available(), "model": llm.describe(),
            "total": r["total"] or 0, "done": r["done"] or 0, "now": now or None,
            "paused": time.time() < _text_pause[0], "pause_reason": _text_pause_reason[0],
            "deferred": _text_retries.deferred(), "last_failure": dict(_text_failure) or None,
            "holds_lock": IDLE_LOCK_SECONDS > 0 and _translation_holds_lock()}


def save_input(text):
    """Accepts nhentai links / bare gallery IDs / video URLs, whitespace separated."""
    out = []
    for tok in re.split(r"[\s,]+", text or ""):
        tok = tok.strip()
        if not tok:
            continue
        m = re.fullmatch(r"#?(\d{1,8})", tok) or re.search(r"nhentai\.(?:net|to|xxx)/g/(\d+)", tok)
        if m:
            gid = int(m.group(1))
            out.append({"kind": "gallery", "id": gid, "status": enqueue_gallery(gid)})
        elif video_site_ok(tok):
            vid, status = enqueue_video(tok)
            out.append({"kind": "video", "id": vid, "status": status})
        elif re.match(r"https?://", tok):
            out.append({"kind": "unknown", "input": tok[:200], "status": "site not allowed"})
        else:
            out.append({"kind": "unknown", "input": tok, "status": "ignored"})
    return out


# ---------------------------------------------------------------------- images
# The Images page: pictures dropped straight into the vault, tagged booru-style (one word per tag, underscores for
# spaces, "artist:name" works as a plain tag). Each picture is stored as is (o.<ext>, so a download is the original
# file) plus a small WebP thumbnail (t.webp), both through the Store, so an encrypted vault encrypts them too.
# Duplicates are found by SHA-256 and only get the new tags.

IMAGE_MAX = 64 * 1024 * 1024
IMAGE_FORMATS = {"JPEG": "jpg", "PNG": "png", "GIF": "gif", "WEBP": "webp", "AVIF": "avif", "BMP": "bmp"}
mimetypes.add_type("image/avif", ".avif")
THUMB = 360                     # thumbnails fit 360 wide by 1080 tall
IMAGE_PER_PAGE = 60
TAG_RE = re.compile(r"[^\s,]+")


def _pil():
    try:
        from PIL import Image, ImageOps
    except ImportError:
        raise RuntimeError("The Images page needs Pillow: python -m pip install pillow") from None
    return Image, ImageOps


def parse_tags(text):
    """Booru style: whitespace or commas between tags. Lower case; a leading "-" (search's "not") is dropped."""
    out = []
    for t in TAG_RE.findall(str(text or "").lower()):
        t = t.lstrip("-")[:80]
        if t and t not in out:
            out.append(t)
    return out[:200]


def tag_image(iid, add=(), remove=()):
    with _db_lock:
        for t in remove:
            _db.execute("DELETE FROM image_tags WHERE image_id=? AND tag=?", (iid, t))
        for t in add:
            _db.execute("INSERT OR IGNORE INTO image_tags(image_id, tag) VALUES(?,?)", (iid, t))
        _db.commit()


def add_image(data, name="", tags="", source=""):
    if not data:
        raise ValueError("empty file")
    digest = hashlib.sha256(data).hexdigest()
    found = q1("SELECT id FROM images WHERE sha256=?", (digest,))
    if found:
        tag_image(found["id"], parse_tags(tags))
        return {"id": found["id"], "duplicate": True}
    Image, ImageOps = _pil()
    try:
        im = Image.open(io.BytesIO(data))
        ext = IMAGE_FORMATS.get(im.format)
        if not ext:
            raise ValueError
        im.seek(0)                                  # an animated GIF/WebP: the first frame
        im = ImageOps.exif_transpose(im)            # a phone photo shows the way up it was taken
        w, h = im.size
        im = im.convert("RGBA" if im.mode in ("RGBA", "LA", "P", "PA") else "RGB")
        im.thumbnail((THUMB, THUMB * 3))
        buf = io.BytesIO()
        im.save(buf, "WEBP", quality=80, method=4)
    except (ValueError, OSError, SyntaxError, Image.DecompressionBombError):
        raise ValueError("not a picture the vault can read (JPEG, PNG, GIF, WebP, AVIF or BMP)") from None
    thumb = buf.getvalue()
    name = re.sub(r"[\x00-\x1f]", "", str(name or ""))[:200]
    try:
        cur = x("""INSERT INTO images(sha256, file, width, height, size, thumb_file, thumb_w, thumb_h, name, source,
                   saved_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (digest, f"o.{ext}", w, h, len(data), "t.webp", im.width, im.height, name,
                 str(source or "")[:500] or None, int(time.time())))
    except sqlite3.IntegrityError:                  # the same picture arriving twice at once
        found = q1("SELECT id FROM images WHERE sha256=?", (digest,))
        tag_image(found["id"], parse_tags(tags))
        return {"id": found["id"], "duplicate": True}
    iid = cur.lastrowid
    try:
        store.write("images", iid, f"o.{ext}", data)
        store.write("images", iid, "t.webp", thumb)
    except Exception:
        delete_images([iid])
        raise
    tag_image(iid, parse_tags(tags))
    return {"id": iid, "duplicate": False}


def delete_images(ids):
    ids = [int(i) for i in ids]
    with _db_lock:
        for iid in ids:
            _db.execute("DELETE FROM image_tags WHERE image_id=?", (iid,))
            _db.execute("DELETE FROM images WHERE id=?", (iid,))
        _db.commit()
    for iid in ids:
        store.remove("images", iid)
    return len(ids)


def image_where(query):
    """tag, -tag, prefix* (any tag starting so), untagged, fav. All of them must hold."""
    where, args = [], []
    for tok in str(query or "").lower().split():
        neg = tok.startswith("-") and len(tok) > 1
        tok = tok.lstrip("-") if neg else tok
        if tok == "untagged":
            cond = "NOT EXISTS(SELECT 1 FROM image_tags it WHERE it.image_id=i.id)"
        elif tok in ("fav", "favorite", "favorites"):
            cond = "i.favorite=1"
        else:
            if tok.endswith("*") and len(tok) > 1:
                op, val = "LIKE ? ESCAPE '\\'", re.sub(r"([%_\\])", r"\\\1", tok[:-1]) + "%"
            else:
                op, val = "=?", tok
            cond = f"EXISTS(SELECT 1 FROM image_tags it WHERE it.image_id=i.id AND it.tag {op})"
            args.append(val)
        where.append(("NOT " if neg else "") + cond)
    return where, args


IMAGE_SORTS = {"recent": "i.id DESC", "oldest": "i.id", "random": "RANDOM()", "big": "i.width * i.height DESC, i.id DESC"}


def image_item(r):
    base = f"/media/images/{r['id']}/"
    return {"id": r["id"], "src": base + r["file"], "thumb": base + r["thumb_file"], "width": r["width"],
            "height": r["height"], "thumb_w": r["thumb_w"], "thumb_h": r["thumb_h"], "size": r["size"],
            "favorite": bool(r["favorite"]), "saved_at": r["saved_at"]}


def tag_counts(tags):
    if not tags:
        return []
    marks = ",".join("?" * len(tags))
    return q(f"SELECT tag, COUNT(*) AS count FROM image_tags WHERE tag IN ({marks}) GROUP BY tag "
             "ORDER BY count DESC, tag", list(tags))


def list_images(p):
    where, args = image_where(p.get("q"))
    w = ("WHERE " + " AND ".join(where)) if where else ""
    page = max(int(p.get("page") or 1), 1)
    total = q1(f"SELECT COUNT(*) c FROM images i {w}", args)["c"]
    rows = q(f"SELECT i.*, (SELECT group_concat(tag, ' ') FROM image_tags WHERE image_id=i.id) AS tag_text FROM images i {w} ORDER BY {IMAGE_SORTS.get(p.get('sort'), IMAGE_SORTS['recent'])} "
             "LIMIT ? OFFSET ?", args + [IMAGE_PER_PAGE, (page - 1) * IMAGE_PER_PAGE])
    # the sidebar: the tags of the pictures on this page, most used first (as a booru shows them)
    ids = [r["id"] for r in rows]
    shown = [r["tag"] for r in q(f"SELECT DISTINCT tag FROM image_tags WHERE image_id IN ({','.join('?' * len(ids))})",
                                   ids)] if ids else []
    return {"result": [{**image_item(r), "tags": r["tag_text"] or ""} for r in rows], "total": total, "page": page,
            "num_pages": max((total + IMAGE_PER_PAGE - 1) // IMAGE_PER_PAGE, 1),
            "tags": tag_counts(shown)[:40], "all": q1("SELECT COUNT(*) c FROM images")["c"]}


def image_detail(iid, p):
    r = q1("SELECT * FROM images WHERE id=?", (iid,))
    if not r:
        return None
    out = image_item(r)
    out.update(name=r["name"], source=r["source"],
               tags=tag_counts([t["tag"] for t in q("SELECT tag FROM image_tags WHERE image_id=?", (iid,))]))
    # neighbours in the list it was opened from (newest first unless that list was oldest first)
    where, args = image_where(p.get("q"))
    w = " AND ".join(where + [""])
    older = q1(f"SELECT id FROM images i WHERE {w} i.id<? ORDER BY i.id DESC LIMIT 1", args + [iid])
    newer = q1(f"SELECT id FROM images i WHERE {w} i.id>? ORDER BY i.id LIMIT 1", args + [iid])
    nxt, prv = (newer, older) if p.get("sort") == "oldest" else (older, newer)
    out["next"], out["prev"] = nxt and nxt["id"], prv and prv["id"]
    return out


def image_tag_suggest(term):
    term = str(term or "").lower().lstrip("-")
    if not term:
        return []
    like = re.sub(r"([%_\\])", r"\\\1", term)
    return q("""SELECT tag, COUNT(*) AS count FROM image_tags WHERE tag LIKE ? ESCAPE '\\' GROUP BY tag
                ORDER BY (tag LIKE ? ESCAPE '\\') DESC, count DESC, tag LIMIT 10""", (f"%{like}%", f"{like}%"))


def images_bulk(body):
    ids = [int(i) for i in body.get("ids") or [] if isinstance(i, int)][:5000]
    if body.get("delete") is True:
        return {"deleted": delete_images(ids)}
    add, remove = parse_tags(body.get("add")), parse_tags(body.get("remove"))
    for iid in ids:
        tag_image(iid, add, remove)
    return {"changed": len(ids)}


def image_edit(iid, body):
    if not q1("SELECT id FROM images WHERE id=?", (iid,)):
        return None
    if "tags" in body:
        with _db_lock:
            _db.execute("DELETE FROM image_tags WHERE image_id=?", (iid,))
            _db.commit()
        tag_image(iid, parse_tags(body.get("tags")))
    if "source" in body:
        x("UPDATE images SET source=? WHERE id=?", (str(body.get("source") or "").strip()[:500] or None, iid))
    return image_detail(iid, {})


# ------------------------------------------------------------------- api views

def gallery_item(r):
    gid = r["id"]
    thumb = r["thumb_file"] or r["cover_file"]
    return {"id": gid, "title": r["title_en"], "pretty": r["title_pretty"], "japanese": r["title_jp"],
            "num_pages": r["num_pages"], "pages_done": r["pages_done"], "status": r["status"],
            "error": r["error"], "favorite": bool(r["favorite"]), "saved_at": r["saved_at"],
            "upload_date": r["upload_date"],
            "local": r["media_id"] == "local",  # imported from files: no page on nhentai
            "thumb": f"/media/galleries/{gid}/{thumb}" if thumb else None,
            "thumb_w": r["thumb_w"] or r["cover_w"], "thumb_h": r["thumb_h"] or r["cover_h"],
            "cover": f"/media/galleries/{gid}/{r['cover_file']}" if r["cover_file"] else None,
            "cover_w": r["cover_w"], "cover_h": r["cover_h"]}


TAG_EXISTS = ("EXISTS(SELECT 1 FROM gallery_tags gt JOIN tags t ON t.id=gt.tag_id "
              "WHERE gt.gallery_id=g.id AND {})")


def search_where(query):
    where, args = [], []
    for neg, typ, quoted, bare in re.findall(r'(-?)(?:(\w+):)?(?:"([^"]*)"|(\S+))', query or ""):
        val = (quoted or bare).strip().lower()
        if not val:
            continue
        typ = PLURALS.get(typ.lower(), typ.lower())
        if typ in TAG_TYPES:
            cond = TAG_EXISTS.format("t.type=? AND (lower(t.name)=? OR t.slug=?)")
            a = [typ, val, val.replace(" ", "-")]
        else:
            if typ:  # unknown prefix such as "re:zero" - treat the whole thing as text
                val = f"{typ}:{val}"
            like = f"%{val}%"
            cond = ("(lower(g.title_en) LIKE ? OR lower(ifnull(g.title_jp,'')) LIKE ? OR "
                    + TAG_EXISTS.format("lower(t.name) LIKE ?") + ")")
            a = [like, like, like]
        where.append(("NOT " if neg else "") + cond)
        args += a
    return where, args


SORTS = {"recent": "g.saved_at DESC, g.id DESC", "uploaded": "g.upload_date DESC",
         "title": "g.title_pretty COLLATE NOCASE", "pages": "g.num_pages DESC", "random": "RANDOM()"}


def list_galleries(p):
    where, args = search_where(p.get("q", ""))
    if p.get("fav"):
        where.append("g.favorite=1")
    if p.get("tag_type") in TAG_TYPES and p.get("slug"):
        where.append(TAG_EXISTS.format("t.type=? AND t.slug=?"))
        args += [p["tag_type"], p["slug"]]
    w = ("WHERE " + " AND ".join(where)) if where else ""
    per = min(int(p.get("per_page") or PER_PAGE), 100)
    page = max(int(p.get("page") or 1), 1)
    total = q1(f"SELECT COUNT(*) c FROM galleries g {w}", args)["c"]
    rows = q(f"SELECT * FROM galleries g {w} ORDER BY {SORTS.get(p.get('sort'), SORTS['recent'])} "
             f"LIMIT ? OFFSET ?", args + [per, (page - 1) * per])
    return {"result": [gallery_item(r) for r in rows], "total": total, "page": page,
            "num_pages": max((total + per - 1) // per, 1)}


def gallery_detail(gid):
    r = q1("SELECT * FROM galleries WHERE id=?", (gid,))
    if not r:
        return None
    out = gallery_item(r)
    out["foreign"] = bool(gallery_language(gid))      # pages in another language: the reader offers translation
    out["tags"] = q(
        """SELECT t.type, t.name, t.slug,
             (SELECT COUNT(*) FROM gallery_tags g2 WHERE g2.tag_id=t.id) AS count
           FROM gallery_tags gt JOIN tags t ON t.id=gt.tag_id WHERE gt.gallery_id=?
           ORDER BY count DESC, t.name""", (gid,))
    base = f"/media/galleries/{gid}/"
    out["pages"] = [{"n": p["number"], "src": base + p["file"],
                     "thumb": base + (p["thumb_file"] or p["file"]),
                     "w": p["width"], "h": p["height"], "tw": p["thumb_w"], "th": p["thumb_h"]}
                    for p in q("SELECT * FROM pages WHERE gallery_id=? ORDER BY number", (gid,))]
    return out


def list_tags(typ, sort):
    order = "count DESC, t.name" if sort == "popular" else "t.name COLLATE NOCASE"
    return q(f"""SELECT t.type, t.name, t.slug, COUNT(*) AS count FROM tags t
                 JOIN gallery_tags gt ON gt.tag_id=t.id WHERE t.type=?
                 GROUP BY t.id ORDER BY {order}""", (typ,))


def video_item(r):
    base = f"/media/videos/{r['id']}/"
    return {"id": r["id"], "url": r["url"], "site": r["site"], "title": r["title"],
            "uploader": r["uploader"], "duration": r["duration"], "upload_date": r["upload_date"],
            "saved_at": r["saved_at"], "favorite": bool(r["favorite"]), "status": r["status"],
            "progress": r["progress"], "error": r["error"],
            "src": base + r["file"] if r["file"] else None,
            "thumb": base + r["thumb_file"] if r["thumb_file"] else None,
            "tags": json.loads(r["tags"] or "[]"), "description": r["description"]}


def list_videos(p):
    where, args = [], []
    for term in (p.get("q") or "").lower().split():
        where.append("(lower(title) LIKE ? OR lower(ifnull(uploader,'')) LIKE ? OR lower(ifnull(tags,'')) LIKE ?)")
        args += [f"%{term}%"] * 3
    if p.get("fav"):
        where.append("favorite=1")
    if p.get("site"):
        where.append("site=?")
        args.append(p["site"])
    w = ("WHERE " + " AND ".join(where)) if where else ""
    per, page = 24, max(int(p.get("page") or 1), 1)
    total = q1(f"SELECT COUNT(*) c FROM videos {w}", args)["c"]
    rows = q(f"SELECT * FROM videos {w} ORDER BY saved_at DESC, id DESC LIMIT ? OFFSET ?",
             args + [per, (page - 1) * per])
    return {"result": [video_item(r) for r in rows], "total": total, "page": page,
            "num_pages": max((total + per - 1) // per, 1),
            "sites": [r["site"] for r in q("SELECT DISTINCT site FROM videos ORDER BY site")]}


def suggest_view(p):
    """Search-box suggestions: tags matching the word being typed, plus title matches."""
    term = (p.get("term") or "").strip().lower()
    typ = PLURALS.get((p.get("type") or "").lower(), (p.get("type") or "").lower())
    full = (p.get("q") or "").strip().lower()
    out = {"tags": [], "galleries": [], "videos": []}
    if term:
        where, args = "lower(t.name) LIKE ?", [f"%{term}%"]
        if typ in TAG_TYPES:
            where += " AND t.type=?"
            args.append(typ)
        out["tags"] = q(
            f"""SELECT t.type, t.name, t.slug, COUNT(*) AS count FROM tags t
                JOIN gallery_tags gt ON gt.tag_id=t.id WHERE {where} GROUP BY t.id
                ORDER BY (lower(t.name) LIKE ?) DESC, count DESC, t.name LIMIT 8""", args + [term + "%"])
    if len(full) >= 2 and ":" not in full:
        like = f"%{full}%"
        out["galleries"] = [gallery_item(r) for r in q(
            """SELECT * FROM galleries g WHERE lower(g.title_en) LIKE ? OR lower(ifnull(g.title_jp,'')) LIKE ?
               OR CAST(g.id AS TEXT)=? ORDER BY g.saved_at DESC LIMIT 5""", (like, like, full.lstrip("#")))]
        out["videos"] = [video_item(r) for r in q(
            """SELECT * FROM videos WHERE status='complete' AND (lower(title) LIKE ?
               OR lower(ifnull(uploader,'')) LIKE ?) ORDER BY saved_at DESC LIMIT 4""", (like, like))]
    return out


def status_view(p):
    out = {"galleries": {}, "video": None}
    ids = [int(i) for i in re.findall(r"\d+", p.get("g", ""))][:200]
    if ids:
        marks = ",".join("?" * len(ids))
        for r in q(f"SELECT id, status, pages_done, num_pages FROM galleries WHERE id IN ({marks})", ids):
            out["galleries"][r["id"]] = {"status": r["status"], "done": r["pages_done"], "total": r["num_pages"]}
    if p.get("u"):
        r = q1("SELECT id, status, progress FROM videos WHERE url=?", (normalize_video_url(p["u"]),))
        out["video"] = r
    return out


def stats_view():
    return {"mode": state["mode"], "warning": warning_view(), "galleries": q1("SELECT COUNT(*) c FROM galleries WHERE status='complete'")["c"],
            "videos": q1("SELECT COUNT(*) c FROM videos WHERE status='complete'")["c"],
            "images": q1("SELECT COUNT(*) c FROM images")["c"],
            "pending": q1("SELECT (SELECT COUNT(*) FROM galleries WHERE status IN ('queued','downloading'))"
                          " + (SELECT COUNT(*) FROM videos WHERE status IN ('queued','downloading')) c")["c"]}


def queue_view():
    return {"galleries": [gallery_item(r) for r in
                          q("SELECT * FROM galleries WHERE status!='complete' ORDER BY saved_at")],
            "videos": [video_item(r) for r in q("SELECT * FROM videos WHERE status!='complete' ORDER BY saved_at")],
            "shrink": shrink_view(), "translate": translate_view()}


def remove_failed():
    """Drop every download that ended in an error, with whatever part of it reached the disk."""
    gids = [r["id"] for r in q("SELECT id FROM galleries WHERE status='error'")]
    vids = [r["id"] for r in q("SELECT id FROM videos WHERE status='error'")]
    with _db_lock:
        for gid in gids:
            _db.execute("DELETE FROM pages WHERE gallery_id=?", (gid,))
            _db.execute("DELETE FROM gallery_tags WHERE gallery_id=?", (gid,))
            _db.execute("DELETE FROM page_text WHERE gallery_id=?", (gid,))
            _db.execute("DELETE FROM galleries WHERE id=? AND status='error'", (gid,))
        for vid in vids:
            _db.execute("DELETE FROM videos WHERE id=? AND status='error'", (vid,))
        _db.commit()
    for gid in gids:
        store.remove("galleries", gid)
        store.remove("text", gid)
    for vid in vids:
        store.remove("videos", vid)
    return {"galleries": len(gids), "videos": len(vids)}


LOCKED = {"error": "The vault is locked", "locked": True}


def vault_state():
    return {"mode": state["mode"], "migrate": state["migrate"], "idle_lock_minutes": IDLE_LOCK_SECONDS / 60,
            "inbox": inbox_count() if state["mode"] == "locked" else 0, "warning": warning_view(),
            "github_unlock": GATED and DEVICE_KEY.exists(), "locked_since": state["locked_since"]}


# ---------------------------------------------------------------- http handler

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "DoujinVault"
    sys_version = ""            # don't announce the Python version

    def log_message(self, fmt, *args):
        pass

    def end_headers(self):
        for k, v in SECURITY_HEADERS.items():
            self.send_header(k, v)
        super().end_headers()

    # -- helpers
    def send_json(self, obj, code=200):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_file(self, path, cache="no-cache"):
        try:
            size = path.stat().st_size
        except OSError:
            return self.send_json({"error": "not found"}, 404)
        return self.send_stream(path.name, size, lambda s, n: _plain_range(path, s, n), cache)

    def send_stream(self, name, size, read, cache):
        start, end, code = 0, size - 1, 200
        m = re.match(r"bytes=(\d*)-(\d*)$", self.headers.get("Range", ""))
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start = int(m.group(1))
                end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
            else:
                start = max(size - int(m.group(2)), 0)
            if start > end or start >= size:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            code = 206
        length = end - start + 1
        # Decrypt the first piece before answering: a damaged, swapped or tampered file gets a clear error
        # instead of a promised body that breaks off. (Later pieces are still checked as they are sent.)
        chunks, first = iter(()), b""
        if length > 0 and self.command != "HEAD":
            chunks = read(start, length)
            try:
                first = next(chunks, b"")
            except Exception:
                return self.send_json({"error": "This file is damaged or has been tampered with"}, 500)
        self.send_response(code)
        self.send_header("Content-Type", mimetypes.guess_type(name)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", cache)
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if self.command == "HEAD" or length == 0:
            return
        try:
            self.wfile.write(first)
            for chunk in chunks:
                self.wfile.write(chunk)
        except (ConnectionError, OSError):
            self.close_connection = True
        except Exception:       # damaged file: cut the response short rather than send wrong bytes
            self.close_connection = True

    def allowed(self):
        """Only this machine's browser / the extension may talk to us (blocks CSRF + DNS rebinding)."""
        host = (self.headers.get("Host") or "").lower()
        if host not in (f"127.0.0.1:{PORT}", f"localhost:{PORT}", ALIAS, f"{ALIAS}:80", f"{ALIAS}:443") or not host:
            return False
        origin = self.headers.get("Origin") or ""
        # The addon marks its requests with this header. A web page cannot add a custom header
        # to a cross-site request without a preflight, and preflights are never answered here.
        if self.headers.get("X-DoujinVault") or origin.startswith("moz-extension://"):
            return True
        read_only = self.command in ("GET", "HEAD")
        # Requests started by some other site (or another local web app): the only thing allowed
        # is plainly opening a vault page in a tab. No embedding, no probing, no API calls.
        if self.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none"):
            return (read_only and self.headers.get("Sec-Fetch-Mode") == "navigate"
                    and self.headers.get("Sec-Fetch-Dest") == "document")
        if read_only or not origin:
            return True
        return origin in (f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}", f"http://{ALIAS}", f"https://{ALIAS}")

    def body_json(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if n < 0 or n > MAX_BODY:
            self.close_connection = True
            raise ValueError("request too large")
        if not n:
            return {}
        try:
            data = json.loads(self.rfile.read(n).decode("utf-8"))
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    def body_raw(self, limit):
        """A whole request body that is not JSON (an uploaded picture), up to limit bytes."""
        try:
            n = int(self.headers.get("Content-Length") or -1)
        except ValueError:
            n = -1
        if n < 0 or n > limit:
            self.close_connection = True
            raise ValueError("file too large (64 MB at most)" if n > limit else "missing Content-Length")
        buf = bytearray()
        while len(buf) < n:
            chunk = self.rfile.read(min(1024 * 1024, n - len(buf)))
            if not chunk:
                raise ConnectionError("upload cut short")
            buf += chunk
        return bytes(buf)

    # -- routing
    def route(self):
        if self.command == "POST" and self.path.split("?")[0].rstrip("/").endswith("/images/upload"):
            # An upload's body may go unread (refused, locked): never let it be taken for the next request.
            self.close_connection = True
        if not self.allowed():
            return self.send_json({"error": "forbidden"}, 403)
        # Liveness for the status page (Nova's monitor): says only that the vault is running. Locked or not, what it
        # holds and everything else stay out of it, and it does not count as use. "build" is the code's git commit.
        if self.command in ("GET", "HEAD") and self.path == "/healthz":
            return self.send_json({"ok": True, "build": build_info(ROOT.parent)})
        # NewsMap and the addon mark their requests; anything else is a browser here on the PC.
        direct =not self.headers.get("X-DoujinVault") and not (self.headers.get("Origin") or "").startswith("moz-extension://")
        if PUBLIC_URL and direct:
            if self.command not in ("GET", "HEAD"):
                return self.send_json({"error": f"Use {PUBLIC_URL}"}, 403)
            target = self.path if self.path.startswith("/") and not self.path.startswith("//") else "/"
            self.send_response(302)
            self.send_header("Location", PUBLIC_URL + target)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        url = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(url.path)
        p = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        method = "GET" if self.command == "HEAD" else self.command
        # A guest-link holder's request (marked by NewsMap, which already checks this): only reading the library.
        # Checked here too, on the decoded path, so an encoding NewsMap misread can't reach anything else.
        if self.headers.get("x-vault-guest") == "1" and not guest_may(method, path):
            self.close_connection = True    # a body, if any, is never read
            return self.send_json({"error": "forbidden"}, 403)
        upload = method == "POST" and path.rstrip("/") == "/api/images/upload"
        body = self.body_json() if method in ("POST", "DELETE") and not upload else {}

        # A guest-link holder's read (marked by NewsMap) is not use: it must not hold the idle lock off.
        # Trusting the mark is safe: a forged one can only make the vault lock sooner.
        if self.headers.get("x-vault-guest") == "1":
            pass
        elif path.startswith("/api/"):
            first = path[5:].strip("/").split("/")[0]
            # ?wake=1: a click on the lock screen (through NewsMap's GitHub gate), which is use like any other.
            if ((method, first) not in BACKGROUND_POLLS and path.rstrip("/") != "/api/vault/state") or p.get("wake") == "1":
                touch()
        else:
            touch()     # pages, pictures and video: reading and watching count as use

        if path.startswith("/media/"):
            if state["mode"] == "locked":
                return self.send_json(LOCKED, 423)
            m = re.fullmatch(r"/media/(galleries|videos|images)/(\d{1,12})/([^/\\]+)", path)
            try:
                found = m and store.open(m[1], int(m[2]), m[3])
            except ValueError:      # not a plain file name (see safe_name)
                found = None
            if not found:
                return self.send_json({"error": "not found"}, 404)
            if m[1] == "videos" and m[3].lower().endswith(MEDIA_EXT):
                _watched[int(m[2])] = time.monotonic()      # being played: not replaced under the player
            # Encrypted: never let the browser keep decrypted copies in its disk cache.
            cache = "no-store" if store.cipher else "private, max-age=86400"
            return self.send_stream(m[3], *found, cache)

        if path.startswith("/api/"):
            parts = path[5:].strip("/").split("/")
            if parts[0] == "vault":
                return self.vault_api(method, parts[1:], body)
            if state["mode"] == "locked" and method == "POST" and parts == ["save"]:
                saved = save_locked(str(body.get("input", "")))
                if saved is not None:
                    return self.send_json({"saved": saved, "locked": True})
            if state["mode"] == "locked":
                return self.send_json(LOCKED, 423)
            return self.api(method, parts, p, body)

        if method != "GET":
            return self.send_json({"error": "not found"}, 404)
        if path == "/logo":  # your own logo: drop logo.png / .svg / .webp / .jpg into the data folder
            for ext in ("svg", "png", "webp", "jpg", "jpeg", "gif"):
                if (DATA / f"logo.{ext}").is_file():
                    return self.send_file(DATA / f"logo.{ext}")
            return self.send_file(WEB / "default-logo.svg")
        static = (WEB / path.lstrip("/")).resolve()
        if WEB in static.parents and static.is_file():
            return self.send_file(static)
        return self.send_file(WEB / "index.html")  # SPA fallback

    def api(self, method, parts, p, body):
        head = parts[0]
        if method == "GET":
            if parts == ["galleries"]:
                return self.send_json(list_galleries(p))
            if head == "galleries" and len(parts) == 4 and parts[1].isdigit() and parts[2] == "text" and parts[3].isdigit():
                return self.send_json(page_text(int(parts[1]), int(parts[3])))
            if head == "galleries" and len(parts) == 2 and parts[1].isdigit():
                g = gallery_detail(int(parts[1]))
                return self.send_json(g or {"error": "not found"}, 200 if g else 404)
            if parts == ["tags"]:
                return self.send_json(list_tags(PLURALS.get(p.get("type"), p.get("type", "tag")), p.get("sort")))
            if parts == ["videos"]:
                return self.send_json(list_videos(p))
            if head == "videos" and len(parts) == 2 and parts[1].isdigit():
                r = q1("SELECT * FROM videos WHERE id=?", (int(parts[1]),))
                return self.send_json(video_item(r) if r else {"error": "not found"}, 200 if r else 404)
            if parts == ["images"]:
                return self.send_json(list_images(p))
            if parts == ["images", "tags"]:
                return self.send_json(image_tag_suggest(p.get("term")))
            if head == "images" and len(parts) == 2 and parts[1].isdigit():
                r = image_detail(int(parts[1]), p)
                return self.send_json(r or {"error": "not found"}, 200 if r else 404)
            if parts == ["suggest"]:
                return self.send_json(suggest_view(p))
            if parts == ["status"]:
                return self.send_json(status_view(p))
            if parts == ["stats"]:
                return self.send_json(stats_view())
            if parts == ["queue"]:
                return self.send_json(queue_view())
        elif method == "POST":
            if parts == ["save"]:
                return self.send_json({"saved": save_input(str(body.get("input", "")))})
            if parts == ["images", "upload"]:
                try:
                    return self.send_json(add_image(self.body_raw(IMAGE_MAX), p.get("name"), p.get("tags"), p.get("source")))
                except ValueError as e:     # not a picture, too large: the sender's problem, not a server error
                    return self.send_json({"error": str(e)}, 400)
            if parts == ["images", "bulk"]:
                return self.send_json(images_bulk(body))
            if head == "images" and len(parts) == 2 and parts[1].isdigit():
                r = image_edit(int(parts[1]), body)
                return self.send_json(r or {"error": "not found"}, 200 if r else 404)
            if head == "galleries" and len(parts) == 4 and parts[1].isdigit() and parts[2] == "text" and parts[3].isdigit():
                text_want(int(parts[1]), int(parts[3]))
                return self.send_json(page_text(int(parts[1]), int(parts[3])))
            if parts == ["translate"]:
                if self.headers.get("x-vault-guest") == "1":
                    return self.send_json({"error": "forbidden"}, 403)
                set_translate(body.get("on") is True)
                return self.send_json(translate_view())
            if parts == ["shrink"]:
                if self.headers.get("x-vault-guest") == "1":
                    return self.send_json({"error": "forbidden"}, 403)
                set_shrink(body.get("on") is True)
                return self.send_json(shrink_view())
            if len(parts) == 3 and parts[1].isdigit() and parts[2] == "favorite" and head in ("galleries", "videos", "images"):
                x(f"UPDATE {head} SET favorite = 1 - favorite WHERE id=?", (int(parts[1]),))
                r = q1(f"SELECT favorite FROM {head} WHERE id=?", (int(parts[1]),))
                return self.send_json({"favorite": bool(r and r["favorite"])})
        elif method == "DELETE":
            if parts == ["queue", "failed"]:
                return self.send_json(remove_failed())
            if head == "images" and len(parts) == 2 and parts[1].isdigit():
                delete_images([int(parts[1])])
                return self.send_json({"deleted": True})
            if len(parts) == 2 and parts[1].isdigit() and head in ("galleries", "videos"):
                rid = int(parts[1])
                if head == "galleries":
                    x("DELETE FROM pages WHERE gallery_id=?", (rid,))
                    x("DELETE FROM gallery_tags WHERE gallery_id=?", (rid,))
                    x("DELETE FROM page_text WHERE gallery_id=?", (rid,))
                    store.remove("text", rid)
                x(f"DELETE FROM {head} WHERE id=?", (rid,))
                store.remove(head, rid)
                return self.send_json({"deleted": True})
        return self.send_json({"error": "not found"}, 404)

    def vault_api(self, method, parts, body):
        """Encryption: state, first-time setup, unlock, lock, passphrase change."""
        if method == "GET" and parts == ["state"]:
            return self.send_json(vault_state())
        if method != "POST" or len(parts) != 1:
            return self.send_json({"error": "not found"}, 404)
        pw = body.get("passphrase")
        try:
            if parts[0] == "unlock":
                if not isinstance(pw, str) or not pw:
                    return self.send_json({"error": "Enter your passphrase"}, 400)
                unlock(pw)
            elif parts[0] == "github-unlock":
                # Only NewsMap knows the secret; it calls this once your GitHub sign-in has been checked.
                given = self.headers.get("X-Vault-Gate") or ""
                if not GATED or not hmac.compare_digest(given.encode(), GATE_SECRET.encode()):
                    return self.send_json({"error": "forbidden"}, 403)
                if not unlock_device():
                    return self.send_json({"error": "Unlock once with the passphrase to set up GitHub unlock"}, 409)
            elif parts[0] == "encrypt":
                if not isinstance(pw, str) or len(pw) < 8:
                    return self.send_json({"error": "Use a passphrase of at least 8 characters"}, 400)
                encrypt_vault(pw)
            elif parts[0] == "passphrase":
                new = body.get("new")
                if state["mode"] != "unlocked":
                    return self.send_json({"error": "Unlock the vault first"}, 400)
                if not isinstance(pw, str) or not isinstance(new, str) or len(new) < 8:
                    return self.send_json({"error": "Use a new passphrase of at least 8 characters"}, 400)
                change_passphrase(pw, new)
            elif parts[0] == "lock":
                if state["mode"] != "unlocked":
                    return self.send_json(vault_state())
                threading.Timer(0.3, lock_and_restart).start()      # first: it locks even if the browser is gone
                self.send_json({"mode": "locked", "migrate": None})
                self.wfile.flush()
                return
            else:
                return self.send_json({"error": "not found"}, 404)
        except vaultcrypt.WrongPassphrase:
            return self.send_json({"error": "Wrong passphrase"}, 403)
        return self.send_json(vault_state())

    def handle_one(self):
        try:
            self.route()
        except (ConnectionError, BrokenPipeError):
            self.close_connection = True
        except Exception as e:
            # The details (paths, library messages) go to the console, not to the browser.
            print(f"Error in {self.command} {self.path[:120]}: {type(e).__name__}: {e}", flush=True)
            msg = str(e) if isinstance(e, (ValueError, RuntimeError)) and len(str(e)) < 120 else "Internal error"
            try:
                self.send_json({"error": msg}, 500)
            except Exception:
                self.close_connection = True

    do_GET = do_HEAD = do_POST = do_DELETE = handle_one


class ToHttps(BaseHTTPRequestHandler):
    """Port 80 on the short name: send the browser to the HTTPS address, serve nothing."""
    server_version = "DoujinVault"
    sys_version = ""

    def log_message(self, *a):
        pass

    def redirect(self):
        path = self.path if self.path.startswith("/") and not self.path.startswith("//") else "/"
        self.send_response(308)
        self.send_header("Location", f"https://{ALIAS}{path}")
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_GET = do_HEAD = redirect


def serve_alias():
    def start(port, handler):
        s = ThreadingHTTPServer((ALIAS_IP, port), handler)
        s.daemon_threads = True
        return s

    if TLS_CERT.exists() and TLS_KEY.exists():
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(TLS_CERT, TLS_KEY)
        secure = start(443, Handler)
        # Handshake in the request thread, so a stalled client cannot hold up the others.
        secure.socket = ctx.wrap_socket(secure.socket, server_side=True, do_handshake_on_connect=False)
        threading.Thread(target=secure.serve_forever, daemon=True).start()
        print(f"Also at https://{ALIAS}/")
        plain = start(80, ToHttps)
    else:
        plain = start(80, Handler)
        print(f"Also at http://{ALIAS}/")
    threading.Thread(target=plain.serve_forever, daemon=True).start()


def start_engine():
    """Resume anything interrupted by a previous shutdown and start the download workers.
    Runs at start-up for a plain vault, and at unlock for an encrypted one."""
    for r in q("SELECT id FROM galleries WHERE status IN ('queued','downloading') ORDER BY saved_at"):
        with _pending_lock:
            _pending_g.add(r["id"])
        gallery_q.put(r["id"])
    for r in q("SELECT id FROM videos WHERE status IN ('queued','downloading') ORDER BY saved_at"):
        with _pending_lock:
            _pending_v.add(r["id"])
        video_q.put(r["id"])
    threading.Thread(target=gallery_worker, daemon=True).start()
    threading.Thread(target=video_worker, daemon=True).start()
    threading.Thread(target=shrink_worker, daemon=True).start()
    threading.Thread(target=text_worker, daemon=True).start()
    if state["mode"] == "unlocked":
        threading.Thread(target=db_saver, daemon=True).start()
        threading.Thread(target=migrate_files, daemon=True).start()


def main():
    db_init()
    if state["mode"] == "plain":
        start_engine()
    # On Windows "reuse address" would let a second copy bind the same port and share the database.
    ThreadingHTTPServer.allow_reuse_address = os.name != "nt"
    srv = None
    for _ in range(20):         # after Lock the previous process may still be letting go of the port
        try:
            srv = ThreadingHTTPServer((HOST, PORT), Handler)
            break
        except OSError:
            time.sleep(0.5)
    if srv is None:
        sys.exit(f"Port {PORT} is in use - is the vault already running?")
    srv.daemon_threads = True
    print(f"DoujinVault running at http://{HOST}:{PORT}/   (data: {DATA}, {state['mode']})")
    if ALIAS:
        try:
            serve_alias()
        except (OSError, ssl.SSLError) as e:
            print(f"Short name {ALIAS} unavailable: {e}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        if state["locking"]:                # a lock is saving right now and ends the process itself
            time.sleep(LOCK_HARD_SECONDS + 20)
        elif state["mode"] == "unlocked":   # stopped by hand: save the last changes, and don't come back
            lock_and_restart(0)


if __name__ == "__main__":
    main()
