"""Platform pieces of the vault engine: the device-key copy behind GitHub unlock and stopping helper trees.

    python -m unittest discover -s tests

Never touches a real vault: VAULT_DATA points at a temporary folder before vault.py is imported.
"""
import os
import secrets
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_TMP = tempfile.TemporaryDirectory()
os.environ["VAULT_DATA"] = os.path.join(_TMP.name, "data")
os.environ["VAULT_ALIAS"] = ""
sys.path.insert(0, str(ROOT / "server"))

import vaultcrypt  # noqa: E402
import vault  # noqa: E402


class DeviceKey(unittest.TestCase):
    def setUp(self):
        self._env = {k: os.environ.get(k) for k in ("VAULT_DEVICE_KEY_FILE", "CREDENTIALS_DIRECTORY")}
        for k in self._env:
            os.environ.pop(k, None)
        self.dir = tempfile.TemporaryDirectory()

    def tearDown(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.dir.cleanup()

    def key_file(self, name="device.key", content=None):
        p = Path(self.dir.name) / name
        p.write_bytes(content if content is not None else secrets.token_hex(32).encode() + b"\n")
        return p

    def test_round_trip(self):
        if os.name != "nt":
            os.environ["VAULT_DEVICE_KEY_FILE"] = str(self.key_file())
        self.assertTrue(vaultcrypt.device_available())
        data = secrets.token_bytes(32)
        blob = vaultcrypt.device_protect(data)
        self.assertNotIn(data, blob)
        self.assertEqual(vaultcrypt.device_unprotect(blob), data)

    @unittest.skipIf(os.name == "nt", "DPAPI is used on Windows")
    def test_off_without_a_key_file(self):
        self.assertFalse(vaultcrypt.device_available())
        os.environ["VAULT_DEVICE_KEY_FILE"] = str(Path(self.dir.name) / "missing")
        self.assertFalse(vaultcrypt.device_available())
        with self.assertRaises(OSError):
            vaultcrypt.device_protect(b"x" * 32)

    @unittest.skipIf(os.name == "nt", "DPAPI is used on Windows")
    def test_systemd_credential_and_raw_bytes(self):
        self.key_file("vault-device-key", secrets.token_bytes(32))
        os.environ["CREDENTIALS_DIRECTORY"] = self.dir.name
        self.assertTrue(vaultcrypt.device_available())
        self.assertEqual(vaultcrypt.device_unprotect(vaultcrypt.device_protect(b"k" * 32)), b"k" * 32)

    @unittest.skipIf(os.name == "nt", "DPAPI is used on Windows")
    def test_wrong_or_bad_key(self):
        os.environ["VAULT_DEVICE_KEY_FILE"] = str(self.key_file("a"))
        blob = vaultcrypt.device_protect(b"k" * 32)
        os.environ["VAULT_DEVICE_KEY_FILE"] = str(self.key_file("b"))
        with self.assertRaises(OSError):
            vaultcrypt.device_unprotect(blob)
        with self.assertRaises(OSError):            # a Windows DPAPI blob carried over
            vaultcrypt.device_unprotect(b"\x01\x00\x00\x00" + b"\x00" * 60)
        os.environ["VAULT_DEVICE_KEY_FILE"] = str(self.key_file("short", b"tooshort"))
        self.assertFalse(vaultcrypt.device_available())

    def test_device_copy_name(self):
        self.assertEqual(vault.DEVICE_KEY.name, "vault.key.dpapi" if os.name == "nt" else "vault.key.device")


class KillTree(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "taskkill /T covers this on Windows")
    def test_grandchild_is_stopped(self):
        pidfile = Path(_TMP.name) / "grandchild.pid"
        proc = subprocess.Popen(["sh", "-c", f"sleep 300 & echo $! > {pidfile}; wait"], **vault.CHILD_OPTS)
        for _ in range(100):
            if pidfile.exists() and pidfile.read_text().strip():
                break
            time.sleep(0.05)
        grandchild = int(pidfile.read_text())
        vault.kill_tree(proc)
        proc.wait(timeout=10)
        for _ in range(100):
            try:
                os.kill(grandchild, 0)
            except ProcessLookupError:
                break
            # a zombie reparented to init counts as gone once reaped; give it a moment
            time.sleep(0.05)
        else:
            stat = Path(f"/proc/{grandchild}/stat")
            if stat.exists():
                self.assertIn(" Z ", stat.read_text(), "grandchild still running after kill_tree")


if __name__ == "__main__":
    unittest.main()
