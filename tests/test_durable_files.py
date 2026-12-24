"""Picture and video files survive a power cut: a file is on the disk before it takes its name, and before the copy it
came from is deleted. A power cut cannot be made here, so these check the order of the calls. Throwaway vaults only."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SERVER = Path(__file__).resolve().parent.parent / "server"
CHILD = """
import errno, os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import vault, vaultcrypt
calls, fsync, replace, unlink = [], os.fsync, os.replace, Path.unlink
def on_fsync(fd): calls.append("flush"); fsync(fd)
def on_replace(a, b): calls.append("name"); replace(a, b)
def on_unlink(self, *a, **k): calls.append("delete"); unlink(self, *a, **k)
os.fsync, os.replace, Path.unlink = on_fsync, on_replace, on_unlink
def encrypted(): vault.store.cipher = vaultcrypt.Cipher(bytes(32))
def plain(name, data):
    p = vault.DATA / "images" / "1" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p
def stored(name): return b"".join(vault.store.cipher.read_file(vault.store.epath("images", 1, name), aad=vault.store.aad("images", 1, name)))
"""


class Durable(unittest.TestCase):
    def setUp(self):
        self.data = Path(tempfile.mkdtemp(prefix="vault-test-"))
        self.addCleanup(shutil.rmtree, self.data, ignore_errors=True)

    def run_child(self, code):
        env = {k: v for k, v in os.environ.items() if not k.startswith("VAULT_")}
        env.update(VAULT_DATA=str(self.data), VAULT_PORT="0", VAULT_ALIAS="", VAULT_OCR_DIR=str(self.data / "no-ocr"))
        done = subprocess.run([sys.executable, "-c", CHILD + code, str(SERVER)], env=env, capture_output=True, text=True,
                              timeout=180)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def test_a_written_file_is_flushed_before_it_takes_its_name(self):
        self.assertEqual(self.run_child("""
encrypted()
vault.store.write("images", 1, "a.png", b"picture")
print(*calls)"""), "flush name")

    def test_a_moved_file_is_flushed_before_the_original_is_deleted(self):
        self.assertEqual(self.run_child("""
encrypted()
src = vault.DATA / "finished"; src.write_bytes(b"video")
vault.store.put_file("images", 1, "a.mp4", src)
print(*calls, stored("a.mp4") == b"video", src.exists())"""), "flush name delete True False")

    def test_a_file_moved_into_a_plain_vault_is_flushed_first(self):
        self.assertEqual(self.run_child("""
src = vault.DATA / "finished"; src.write_bytes(b"video")
vault.store.put_file("images", 1, "a.mp4", src)
print(*calls)"""), "flush name")

    def test_first_encryption_flushes_before_deleting_the_plain_copy(self):
        self.assertEqual(self.run_child("""
encrypted()
p = plain("a.png", b"picture")
vault.migrate_files()
print(*calls, stored("a.png") == b"picture", p.exists())"""), "flush name delete True False")

    def test_a_damaged_encrypted_copy_never_costs_the_plain_one(self):
        """What a power cut during an earlier encryption left behind: the name is there, its contents are not."""
        self.assertEqual(self.run_child("""
encrypted()
p = plain("a.png", b"picture")
bad = vault.store.epath("images", 1, "a.png"); bad.parent.mkdir(parents=True)
bad.write_bytes(bytes(200))
vault.migrate_files()
print(stored("a.png") == b"picture", p.exists())"""), "True False")

    def test_a_good_encrypted_copy_is_kept(self):
        self.assertEqual(self.run_child("""
encrypted()
vault.store.write("images", 1, "a.png", b"newer")
p = plain("a.png", b"older")
vault.migrate_files()
print(stored("a.png") == b"newer", p.exists())"""), "True False")

    def test_a_file_that_does_not_fit_leaves_nothing_behind_and_the_original_alone(self):
        self.assertEqual(self.run_child("""
encrypted()
src = vault.DATA / "finished"; src.write_bytes(b"video")
def full(fd): raise OSError(errno.ENOSPC, "full")
os.fsync = full
try: vault.store.put_file("images", 1, "a.mp4", src)
except OSError as e: print(e.errno == errno.ENOSPC, src.exists(), any(vault.STORE.rglob("*.part")))"""), "True True False")


if __name__ == "__main__":
    unittest.main()
