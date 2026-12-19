"""The idle lock waits while pages are being translated, and only while that is getting somewhere."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ["VAULT_DATA"] = tempfile.mkdtemp(prefix="vault-test-")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "server"))
import vault  # noqa: E402

HOUR = 3600


def tearDownModule():
    import shutil
    try:
        vault._db.close()
    except Exception:
        pass
    shutil.rmtree(os.environ["VAULT_DATA"], ignore_errors=True)


class IdleLockWaitsForTranslation(unittest.TestCase):
    def test_waits_while_pages_get_done(self):
        self.assertTrue(vault.translation_holds_lock(True, last_done=1000, now=1000 + 120, idle=HOUR))

    def test_waits_while_a_page_is_being_read(self):
        self.assertTrue(vault.translation_holds_lock(True, last_done=0, now=10 * HOUR, idle=HOUR, reading=True))

    def test_locks_when_nothing_got_done_for_the_idle_time(self):
        # the worker PC is off or the queue is empty: back to the normal idle lock
        self.assertFalse(vault.translation_holds_lock(True, last_done=1000, now=1000 + HOUR, idle=HOUR))
        self.assertFalse(vault.translation_holds_lock(True, last_done=0, now=10 * HOUR, idle=HOUR))

    def test_locks_when_translation_is_off(self):
        self.assertFalse(vault.translation_holds_lock(False, last_done=1000, now=1001, idle=HOUR, reading=True))


if __name__ == "__main__":
    unittest.main()
