import tempfile
import unittest
from contextlib import ExitStack, nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from novablock import blocker, config


class HostsMigrationTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        directory = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.hosts = directory / "hosts"
        self.backup = directory / "hosts.original"
        self.cache = directory / "blocklist.txt"
        stack.enter_context(patch.multiple(
            blocker, WINDOWS_HOSTS=self.hosts, HOSTS_BACKUP=self.backup,
            BLOCKLIST_CACHE=self.cache,
        ))
        stack.enter_context(patch.object(blocker, "ensure_dirs"))
        stack.enter_context(patch.object(blocker, "lock_hosts_acl"))
        self.unlock_acl = stack.enter_context(patch.object(blocker, "unlock_hosts_acl"))
        stack.enter_context(patch.object(
            blocker.single_instance, "hosts_write_lock",
            return_value=nullcontext(SimpleNamespace(acquired=True)),
        ))
        self.command = stack.enter_context(patch.object(blocker, "_run"))
        self.unlocked = stack.enter_context(patch.object(config, "is_temp_unlocked", return_value=False))
        self.cache.write_text("obsolete.example\n", encoding="utf-8")
        self.prefix = b"10.0.0.8 printer.test # r\xe9seau\r\n"
        self.suffix = b"10.0.0.9 scanner.test\r\n"
        self.legacy = (
            blocker.BLOCK_MARKER_START
            + "\r\n0.0.0.0 obsolete.example\r\n"
            + blocker.BLOCK_MARKER_END
            + "\r\n"
        ).encode("ascii")
        self.hosts.write_bytes(self.prefix + self.legacy + self.suffix)

    def test_migration_retires_downloaded_rules_and_is_idempotent(self):
        blocker.migrate_legacy_hosts()
        compact = self.hosts.read_bytes()
        self.assertTrue(compact.startswith(self.prefix))
        self.assertTrue(compact.endswith(self.suffix))
        self.assertNotIn(b"obsolete.example", compact)
        self.assertIn(blocker.COMPACT_HOSTS_MARKER.encode("ascii"), compact)
        for hostname, address in blocker.SAFESEARCH_HOSTS_MAP:
            self.assertIn(f"{address} {hostname}\r\n".encode("ascii"), compact)
        for hostname in blocker.EXTRA_DOMAINS + blocker.FALLBACK_DOMAINS:
            self.assertIn(f"0.0.0.0 {hostname}\r\n".encode("ascii"), compact)
        self.assertEqual(self.backup.read_bytes(), self.prefix + self.suffix)
        self.assertFalse(self.cache.exists())
        blocker.migrate_legacy_hosts()
        self.assertEqual(self.hosts.read_bytes(), compact)
        self.command.assert_called_once_with(["ipconfig", "/flushdns"], timeout=10)

    def test_migration_respects_authorized_temporary_unlock(self):
        self.unlocked.return_value = True
        blocker.migrate_legacy_hosts()
        self.assertEqual(self.hosts.read_bytes(), self.prefix + self.legacy + self.suffix)
        self.assertTrue(self.cache.exists())
        self.command.assert_not_called()

    def test_malformed_block_preserves_nonmanaged_lines(self):
        original = self.prefix + blocker.BLOCK_MARKER_START.encode("ascii") + b"\r\n" + self.suffix
        self.hosts.write_bytes(original)
        blocker.migrate_legacy_hosts()
        self.assertEqual(blocker.apply_hosts_block(), 0)
        self.assertEqual(self.hosts.read_bytes(), original)
        self.command.assert_not_called()

    def test_fresh_install_creates_small_file_without_legacy_cache(self):
        self.hosts.write_bytes(self.prefix + self.suffix)
        self.assertGreater(blocker.apply_hosts_block(), 0)
        self.assertLess(self.hosts.stat().st_size, 8192)
        self.assertEqual(self.backup.read_bytes(), self.prefix + self.suffix)
        blocker.migrate_legacy_hosts()
        self.assertFalse(self.cache.exists())

    def test_removal_recovers_the_legacy_acl_before_reading_hosts(self):
        read_hosts = blocker._read_hosts_text

        def guarded_read(path):
            self.unlock_acl.assert_called_once_with()
            return read_hosts(path)

        with patch.object(blocker, "_read_hosts_text", side_effect=guarded_read):
            blocker.remove_hosts_block()
        self.assertEqual(self.hosts.read_bytes(), self.prefix + self.suffix)


if __name__ == "__main__":
    unittest.main()
