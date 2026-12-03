import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from novablock import live_update, recovery, update_guard


class UpdateLeaseTests(unittest.TestCase):
    def test_lost_relay_cannot_hold_legacy_maintenance_open(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            lock, stop = base / "lock", base / "stop"
            with patch.object(recovery, "UPDATE_LOCK", lock), \
                 patch.object(recovery, "SHUTDOWN_SENTINEL", stop), \
                 patch.object(update_guard, "SHUTDOWN_SENTINEL", stop):
                lease = update_guard.UpdateLease("sample")
                lease.start()
                now = time.time()
                lease.renew(stopping=True, now=now)
                self.assertTrue(recovery.update_in_progress())
                self.assertTrue(recovery.shutdown_requested())
                self.assertLess(lock.stat().st_mtime, now - 1700)
                with patch.object(recovery.time, "time", return_value=now + 5):
                    self.assertFalse(recovery.update_in_progress())
                    self.assertFalse(recovery.shutdown_requested())

    def test_start_acknowledgement_keeps_relay_lease_until_app_is_ready(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            lock, stop = base / "lock", base / "stop"
            with patch.object(recovery, "UPDATE_LOCK", lock), \
                 patch.object(recovery, "SHUTDOWN_SENTINEL", stop), \
                 patch.object(update_guard, "SHUTDOWN_SENTINEL", stop):
                lease = update_guard.UpdateLease("sample")
                lease.start()
                lease.renew(stopping=True, now=time.time())
                lease.renew(stopping=False, now=time.time())
                self.assertFalse(recovery.shutdown_requested())
                self.assertTrue(recovery.update_in_progress())
                lease.close()
                self.assertFalse(recovery.update_in_progress())

    def test_relay_cannot_extend_a_stuck_installation_indefinitely(self):
        lease = update_guard.UpdateLease("sample")
        with patch.object(recovery, "recovery_paused", return_value=False):
            lease.start()
        with patch.object(update_guard.time, "monotonic", return_value=lease.deadline):
            with self.assertRaises(RuntimeError):
                lease.renew(stopping=True, now=time.time())


class GuardedUpdateTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        root = Path(temporary)
        for module in (live_update, update_guard):
            self.enterContext(patch.object(module, "PROGRAM_DATA", root))
        self.previous = root / "legacy.exe"
        self.previous.write_bytes(b"old")
        self.transaction = live_update.GuardedUpdate(root / "source.exe", self.previous)

    def test_failed_monitor_does_not_request_app_shutdown(self):
        with patch.object(self.transaction, "_prepare"), \
             patch.object(self.transaction, "_start_guard", side_effect=RuntimeError), \
             patch.object(self.transaction, "_request") as request:
            with self.assertRaises(ValueError):
                self.transaction._run()
        request.assert_not_called()
        self.assertEqual(self.previous.read_bytes(), b"old")
        self.assertFalse(self.transaction.candidate.exists())

    def test_application_takeover_precedes_release_of_relay(self):
        update = self.transaction
        update.folder.mkdir()
        update.payload.write_bytes(b"new")
        events = []
        with patch.object(update, "_prepare"), \
             patch.object(update, "_start_guard", side_effect=lambda: events.append("relay ready")), \
             patch.object(update, "_request", side_effect=lambda phase: events.append(phase)), \
             patch.object(update, "_wait_until_stopped", side_effect=lambda _: events.append("old exited")), \
             patch.object(update, "_switch_registration", side_effect=lambda: events.append("registered")), \
             patch.object(update, "_start_updated_app", side_effect=lambda: events.append("launched")), \
             patch.object(update, "_guard_checkpoint"), \
             patch.object(update, "_updated_app_ready", side_effect=lambda: (events.append("new ready"), {"secondary_contact_visible": True})[1]), \
             patch.object(update, "_verify_native_recovery", side_effect=lambda: events.append("recovery ready")), \
             patch.object(update, "_finish", side_effect=lambda: events.append("relay released")):
            self.assertEqual(update._run(), "")
        self.assertEqual(events, ["relay ready", "stop", "old exited", "registered",
                                  "launched", "new ready", "recovery ready", "relay released"])
        self.assertEqual(update.candidate.read_bytes(), b"new")
        self.assertEqual(self.previous.read_bytes(), b"old")

    def test_failure_after_relay_request_checks_that_original_app_is_active(self):
        update = self.transaction
        with patch.object(update, "_prepare"), patch.object(update, "_start_guard"), \
             patch.object(update, "_request", side_effect=RuntimeError), \
             patch.object(update, "_restore") as restore, patch.object(update, "_finish"):
            with self.assertRaises(ValueError):
                update._run()
        self.assertTrue(update.shutdown_started)
        restore.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
