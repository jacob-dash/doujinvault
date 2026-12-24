"""Save, lock, crash and restore, on real engines with throwaway vaults (own folder, spare port, generated pictures).

The rule under test: an unlocked vault always locks, whatever the disk does, and changes that could not be saved in
the usual place are kept encrypted next to it or, when even that fails, reported at the next unlock.
A save is made to fail by putting a folder where its temporary file goes, which works on every system."""
import http.client
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from PIL import Image

SERVER = Path(__file__).resolve().parent.parent / "server"
PASS = "throwaway passphrase"
LOCKED = 75
SLOW = 180          # seconds: generous, because these also run at idle priority beside builds
IDLE = 0.15         # minutes: long enough that the idle lock does not come between a test's own requests
INDEX, SPARE, NOTE = "vault.db.enc", "vault.db.unsaved.enc", "vault.unsaved.json"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def picture(n):
    buf = io.BytesIO()
    Image.new("RGB", (40, 30), (n % 256, n * 7 % 256, n * 31 % 256)).save(buf, "PNG")
    return buf.getvalue()


class Vault:
    """One engine process on a data folder of its own."""

    def __init__(self, data, idle_minutes=0):
        self.data = Path(data)
        for _ in range(3):
            if self._started(idle_minutes):
                return
        raise RuntimeError("the test vault did not start")

    def _started(self, idle_minutes):
        self.port = free_port()
        self.proc = subprocess.Popen([sys.executable, str(SERVER / "vault.py")], env=environment(self.data, idle_minutes, self.port),
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        end = time.time() + SLOW
        while time.time() < end and self.proc.poll() is None:
            try:
                self.call("GET", "/healthz")
                return True
            except OSError:
                time.sleep(0.1)
            except http.client.HTTPException:   # the system gave the caller this very port: it talked to itself, and
                break                           # the engine may have found the port taken. Again on another one.
        self.kill()
        return False

    def call(self, method, path, body=None, raw=None):
        data = raw if raw is not None else json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, method=method,
                                     headers={"X-DoujinVault": "1"})
        with urllib.request.urlopen(req, timeout=SLOW) as r:
            return json.loads(r.read())

    def unlock(self):
        return self.call("POST", "/api/vault/unlock", {"passphrase": PASS})

    def add(self, n):
        return self.call("POST", f"/api/images/upload?name=generated-{n}", raw=picture(n))

    def names(self):
        with_ids = [i["id"] for i in self.call("GET", "/api/images")["result"]]
        return sorted(self.call("GET", f"/api/images/{i}")["name"] for i in with_ids)

    def exit_code(self, seconds):
        try:
            return self.proc.wait(seconds)
        except subprocess.TimeoutExpired:
            return None

    def kill(self):
        self.proc.kill()
        self.proc.wait(10)


def environment(data, idle_minutes=0, port=0):
    keep = {k: v for k, v in os.environ.items() if not k.startswith("VAULT_")}
    # The gate secret makes "away" mean "the vault is not used", not "nobody at this PC's keyboard".
    return {**keep, "VAULT_DATA": str(data), "VAULT_PORT": str(port), "VAULT_ALIAS": "", "VAULT_GATE_SECRET": "test",
            "VAULT_OCR_DIR": str(Path(data) / "no-ocr"), "VAULT_IDLE_LOCK_MINUTES": str(idle_minutes)}


class VaultTest(unittest.TestCase):
    def setUp(self):
        self.data = Path(tempfile.mkdtemp(prefix="vault-test-"))
        self.running = []
        self.addCleanup(shutil.rmtree, self.data, ignore_errors=True)
        self.addCleanup(lambda: [v.kill() for v in self.running if v.proc.poll() is None])

    def start(self, idle_minutes=0):
        v = Vault(self.data, idle_minutes)
        self.running.append(v)
        return v

    def new_vault(self):
        """An encrypted vault holding picture 1, locked again."""
        v = self.start()
        v.call("POST", "/api/vault/encrypt", {"passphrase": PASS})
        v.add(1)
        v.call("POST", "/api/vault/lock", {})
        self.assertEqual(v.exit_code(SLOW), LOCKED)

    def block(self, *names):
        for name in names:
            (self.data / f"{name}.part").mkdir()

    def unblock(self, *names):
        for name in names:
            (self.data / f"{name}.part").rmdir()

    def saved_after(self, before, seconds=SLOW):
        """Waits until the index on disk is a newer file than `before`."""
        end = time.time() + seconds
        while time.time() < end:
            if (self.data / INDEX).stat().st_mtime_ns != before:
                return
            time.sleep(0.1)
        self.fail("the index was not saved")

    def stamp(self):
        return (self.data / INDEX).stat().st_mtime_ns


class SaveAndRestore(VaultTest):
    def test_lock_saves_and_unlock_restores(self):
        self.new_vault()
        v = self.start()
        with self.assertRaises(urllib.error.HTTPError) as refused:
            v.names()
        self.assertEqual(refused.exception.code, 423)
        with self.assertRaises(urllib.error.HTTPError) as wrong:
            v.call("POST", "/api/vault/unlock", {"passphrase": "not it at all"})
        self.assertEqual(wrong.exception.code, 403)
        self.assertEqual(v.unlock()["warning"], None)
        self.assertEqual(v.names(), ["generated-1"])

    def test_nothing_readable_on_disk(self):
        self.new_vault()
        for f in self.data.rglob("*"):
            if f.is_file():
                blob = f.read_bytes()
                self.assertNotIn(b"generated-1", blob, f.name)
                self.assertNotIn(b"SQLite format", blob, f.name)
                self.assertNotIn(b"\x89PNG", blob, f.name)
        self.assertFalse((self.data / "vault.db").exists())

    def test_killed_after_a_save_keeps_everything(self):
        self.new_vault()
        v = self.start()
        v.unlock()
        before = self.stamp()
        v.add(2)
        self.saved_after(before)
        time.sleep(3)       # the upload is several changes: let the last one be saved too
        v.kill()
        v = self.start()
        v.unlock()
        self.assertEqual(v.names(), ["generated-1", "generated-2"])

    def test_killed_in_the_middle_of_a_save_keeps_the_last_good_index(self):
        self.new_vault()
        whole = (self.data / INDEX).read_bytes()
        (self.data / f"{INDEX}.part").write_bytes(whole[:len(whole) // 2])       # what such a crash leaves behind
        v = self.start()
        v.unlock()
        self.assertEqual(v.names(), ["generated-1"])
        self.assertFalse((self.data / f"{INDEX}.part").exists())

    def test_interrupted_encryption_is_finished_at_the_next_unlock(self):
        v = self.start()
        v.add(1)
        self.block(INDEX, SPARE)
        v.call("POST", "/api/vault/encrypt", {"passphrase": PASS})
        v.kill()
        self.unblock(INDEX, SPARE)
        self.assertTrue((self.data / "vault.db").exists(), "the only saved index must not be deleted")
        v = self.start()
        v.unlock()
        self.assertEqual(v.names(), ["generated-1"])
        self.assertFalse((self.data / "vault.db").exists())


class LocksWhenSavingFails(VaultTest):
    def test_idle_lock_with_no_way_to_save(self):
        self.new_vault()
        v = self.start(idle_minutes=IDLE)
        v.unlock()
        self.block(INDEX, SPARE)
        v.add(2)
        self.assertEqual(v.exit_code(SLOW), LOCKED, "the vault stayed open")
        self.unblock(INDEX, SPARE)
        v = self.start()
        self.assertIn("could not save", v.unlock()["warning"])
        self.assertIn("could not save", v.call("GET", "/api/stats")["warning"], "shown on every page, not only on Add")
        self.assertEqual(v.names(), ["generated-1"])
        # Told once: a lock that saves normally clears it.
        v.call("POST", "/api/vault/lock", {})
        self.assertEqual(v.exit_code(SLOW), LOCKED)
        self.assertIsNone(self.start().unlock()["warning"])

    def test_manual_lock_with_no_way_to_save(self):
        self.new_vault()
        v = self.start()
        v.unlock()
        self.block(INDEX, SPARE)
        v.add(2)
        v.call("POST", "/api/vault/lock", {})
        self.assertEqual(v.exit_code(SLOW), LOCKED, "the page said locked but the vault stayed open")

    def test_unlocking_with_no_way_to_save_still_starts_the_idle_lock(self):
        self.new_vault()
        self.block(INDEX, SPARE)
        v = self.start(idle_minutes=IDLE)
        v.unlock()
        self.assertEqual(v.names(), ["generated-1"])
        self.assertEqual(v.exit_code(SLOW), LOCKED, "the vault stayed open")

    def test_encrypting_with_no_way_to_save_still_starts_the_idle_lock(self):
        v = self.start(idle_minutes=IDLE)
        self.block(INDEX, SPARE)
        v.call("POST", "/api/vault/encrypt", {"passphrase": PASS})
        self.assertEqual(v.exit_code(SLOW), LOCKED, "the vault stayed open")

    def test_changes_are_kept_encrypted_beside_an_index_that_cannot_be_replaced(self):
        self.new_vault()
        v = self.start()
        v.unlock()
        self.block(INDEX)
        v.add(2)
        v.call("POST", "/api/vault/lock", {})
        self.assertEqual(v.exit_code(SLOW), LOCKED)
        for f in self.data.rglob("*"):
            if f.is_file():
                self.assertNotIn(b"generated", f.read_bytes(), f.name)
                self.assertNotIn(b"SQLite format", f.read_bytes(), f.name)
        self.unblock(INDEX)
        v = self.start()
        self.assertIsNone(v.unlock()["warning"], "nothing was lost")
        self.assertEqual(v.names(), ["generated-1", "generated-2"])
        self.assertFalse((self.data / SPARE).exists(), "put back into the index")

    def test_an_old_spare_copy_never_replaces_a_newer_index(self):
        self.new_vault()
        v = self.start()
        v.unlock()
        self.block(INDEX)
        v.add(2)
        end = time.time() + SLOW
        while not (self.data / SPARE).exists() and time.time() < end:
            time.sleep(0.1)
        time.sleep(3)
        old = (self.data / SPARE).read_bytes()
        self.unblock(INDEX)
        v.add(3)
        v.call("POST", "/api/vault/lock", {})
        self.assertEqual(v.exit_code(SLOW), LOCKED)
        (self.data / SPARE).write_bytes(old)        # as if deleting it had failed
        v = self.start()
        v.unlock()
        self.assertEqual(v.names(), ["generated-1", "generated-2", "generated-3"])

    def test_a_failed_save_is_tried_again_and_shown_meanwhile(self):
        self.new_vault()
        v = self.start()
        v.unlock()
        time.sleep(3)
        self.block(INDEX, SPARE)
        before = self.stamp()
        v.add(2)
        time.sleep(4)
        self.assertIn("cannot save", v.call("GET", "/api/vault/state")["warning"])
        self.unblock(INDEX, SPARE)
        self.saved_after(before)        # no further change was made
        self.assertIsNone(v.call("GET", "/api/vault/state")["warning"])
        self.assertFalse((self.data / NOTE).exists())


CHILD = """
import sys, threading, time
sys.path.insert(0, sys.argv[1])
import vault
vault.db_init()
vault.encrypt_vault("throwaway passphrase")
vault.x("INSERT INTO settings(key, value) VALUES('probe', 'yes')")
def boom(*a, **k): raise RuntimeError("broken")
"""


class LocksWhateverElseBreaks(VaultTest):
    def child(self, code):
        done = subprocess.run([sys.executable, "-c", CHILD + code, str(SERVER)], env=environment(self.data),
                              capture_output=True, text=True, timeout=SLOW)
        return done.returncode, done.stdout + done.stderr

    def probe(self):
        code, out = self.child_unlock()
        self.assertEqual(code, 0, out)
        return "probe=yes" in out

    def child_unlock(self):
        done = subprocess.run([sys.executable, "-c", """
import sys
sys.path.insert(0, sys.argv[1])
import vault
vault.db_init()
vault.unlock("throwaway passphrase")
print("probe=" + str(vault.setting("probe")), vault.vault_state()["warning"], flush=True)
""", str(SERVER)], env=environment(self.data), capture_output=True, text=True, timeout=SLOW)
        return done.returncode, done.stdout + done.stderr

    def test_helper_programs_that_cannot_be_stopped(self):
        code, out = self.child("vault.llm.stop_now = boom\nvault.lock_and_restart()")
        self.assertEqual(code, LOCKED, out)
        self.assertTrue(self.probe())

    def test_a_save_that_hangs(self):
        code, out = self.child("vault.LOCK_HARD_SECONDS = 4\nvault.vaultcrypt.write_atomic = lambda *a: time.sleep(600)\nvault.lock_and_restart()")
        self.assertEqual(code, LOCKED, out)
        self.assertIn("could not save", self.child_unlock()[1])

    def test_helpers_are_stopped_even_when_the_save_hangs(self):
        code, out = self.child("""
vault.LOCK_HARD_SECONDS = 4
vault.vaultcrypt.write_atomic = lambda *a: time.sleep(600)
vault.llm.stop_now = lambda: print("helpers stopped", flush=True)
vault.lock_and_restart()
""")
        self.assertEqual(code, LOCKED, out)
        self.assertIn("helpers stopped", out)

    def only_the_spare(self):
        """A vault whose one index is the spare copy."""
        self.block(INDEX)
        code, out = self.child("vault.lock_and_restart()")
        self.assertEqual(code, LOCKED, out)
        self.unblock(INDEX)
        self.assertEqual([(self.data / n).exists() for n in (INDEX, SPARE, "vault.db")], [False, True, False])

    def open_with(self, code):
        done = subprocess.run([sys.executable, "-c", f"""
import os, sys
sys.path.insert(0, sys.argv[1])
import vault
vault.db_init()
try:
    {code}
except Exception as e:
    print("refused", type(e).__name__)
print("mode", vault.state["mode"], flush=True)
""", str(SERVER)], env=environment(self.data), capture_output=True, text=True, timeout=SLOW)
        return done.stdout + done.stderr

    def test_a_wrong_key_cannot_replace_an_index_that_is_only_in_the_spare(self):
        self.only_the_spare()
        spare = (self.data / SPARE).read_bytes()
        self.assertIn("mode locked", self.open_with("vault._open_with(os.urandom(32))"))
        self.assertEqual((self.data / SPARE).read_bytes(), spare)
        self.assertFalse((self.data / INDEX).exists())
        self.assertTrue(self.probe(), "the right passphrase still opens it")

    def test_a_damaged_only_copy_is_left_alone(self):
        self.only_the_spare()
        damaged = (self.data / SPARE).read_bytes()[:-1] + b"x"
        (self.data / SPARE).write_bytes(damaged)
        self.assertIn("mode locked", self.open_with("vault.unlock('throwaway passphrase')"))
        self.assertEqual((self.data / SPARE).read_bytes(), damaged)

    def test_a_damaged_spare_beside_a_good_index_is_kept_and_reported(self):
        self.child("vault.lock_and_restart()")
        (self.data / SPARE).write_bytes(b"DVE2" + bytes(60))
        self.assertIn("was damaged", self.child_unlock()[1])
        self.assertEqual((self.data / (SPARE + ".damaged")).read_bytes(), b"DVE2" + bytes(60))
        self.assertTrue(self.probe())

    def test_no_index_at_all_needs_the_passphrase(self):
        """Without an index nothing proves this Windows account's copy of the key is the right one."""
        self.child("vault.lock_and_restart()")
        (self.data / INDEX).unlink()
        out = self.open_with("print('opened', vault.GATED and vault.unlock_device())")
        self.assertIn("opened False", out)
        self.assertIn("mode locked", out)

    def test_the_inbox_is_kept_until_its_links_are_saved(self):
        code, out = self.child("""
assert vault.save_locked("123456")
vault._pending_g.add(123456)        # nothing is fetched: no worker runs here anyway
vault.state.update(mode="locked", locking=True)     # a lock began while the unlock was queueing them
vault.drain_inbox()
print("kept", vault.INBOX.exists(), flush=True)
try: vault.unlock("throwaway passphrase")
except RuntimeError as e: print(e, flush=True)
""")
        self.assertIn("kept True", out)
        self.assertIn("The vault is locking", out)

    def test_stopping_by_hand_during_a_lock_lets_it_finish(self):
        code, out = self.child("""
real = vault.vaultcrypt.write_atomic
def slow(*a):
    time.sleep(2)
    real(*a)
vault.vaultcrypt.write_atomic = slow
def stop(self):
    threading.Thread(target=vault.lock_and_restart, daemon=True).start()
    time.sleep(0.5)
    raise KeyboardInterrupt
vault.ThreadingHTTPServer.serve_forever = stop
vault.db_init = lambda: None
vault.main()
""")
        self.assertEqual(code, LOCKED, out)
        self.assertTrue(self.probe())

    def test_an_idle_check_that_breaks_once(self):
        code, out = self.child("""
vault.IDLE_LOCK_SECONDS = 1
calls = []
def away():
    calls.append(1)
    if len(calls) == 1: raise OSError("broken")
    return 99
vault.away_seconds = away
vault.start_idle_locker()
time.sleep(20)
""")
        self.assertEqual(code, LOCKED, out)

    def test_a_full_disk_is_named(self):
        code, out = self.child("""
import errno
def full(*a): raise OSError(errno.ENOSPC, "No space left on device", "C:/somewhere/private")
vault.vaultcrypt.write_atomic = full
vault.LOCK_SAVE_SECONDS = 1
vault.lock_and_restart()
""")
        self.assertEqual(code, LOCKED, out)
        out = self.child_unlock()[1]
        self.assertIn("because the disk is full", out)
        self.assertNotIn("somewhere", out + (self.data / INDEX).name)

    def test_stopping_by_hand_saves(self):
        code, out = self.child("""
def stop(self): raise KeyboardInterrupt
vault.ThreadingHTTPServer.serve_forever = stop
vault.db_init = lambda: None
vault.main()
""")
        self.assertEqual(code, 0, out)
        self.assertTrue(self.probe())

    def test_the_browser_hanging_up_does_not_cancel_a_lock(self):
        code, out = self.child("""
class Gone(vault.Handler):
    def __init__(self): self.headers = {}
    def send_json(self, *a, **k): raise ConnectionAbortedError()
try: Gone().vault_api("POST", ["lock"], {})
except ConnectionError: pass
time.sleep(20)
""")
        self.assertEqual(code, LOCKED, out)
        self.assertTrue(self.probe())


if __name__ == "__main__":
    unittest.main()
