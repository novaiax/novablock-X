import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from novablock import live_update, recovery, update_guard


class UpdateLeaseTests(unittest.TestCase):
    def test_relay_acknowledges_start_when_no_maintenance_was_entered(self):
        lease = update_guard.UpdateLease("sample")
        with patch.object(recovery, "recovery_paused", return_value=False):
            self.assertEqual(update_guard.observe_update_command(lease, "start", time.time()), "start")
        self.assertFalse(lease.active)

    def test_relay_does_not_acknowledge_conflicting_maintenance(self):
        lease = update_guard.UpdateLease("sample")
        with patch.object(recovery, "recovery_paused", return_value=True):
            self.assertEqual(update_guard.observe_update_command(lease, "start", time.time()), "")
        self.assertFalse(lease.active)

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
    def test_native_repair_cannot_overlap_another_installer(self):
        import win32event

        lock = Mock()
        with patch.object(win32event, "CreateMutex", return_value=lock), \
             patch.object(win32event, "WaitForSingleObject", return_value=win32event.WAIT_TIMEOUT), \
             patch.object(win32event, "ReleaseMutex") as release:
            with live_update.installer_lock(2000) as acquired:
                self.assertFalse(acquired)
        release.assert_not_called()
        lock.Close.assert_called_once_with()

    def test_native_recovery_waits_for_matching_receipt_and_released_relay(self):
        update = self.transaction
        receipt = live_update.PROGRAM_DATA / "last-guarded-update.json"

        def verify(finished, **_kwargs):
            self.assertFalse(finished())
            receipt.write_text(json.dumps({
                "session": "past", "version": live_update.__version__,
            }), encoding="utf-8")
            self.assertFalse(finished())
            receipt.write_text(json.dumps({
                "session": update.token, "version": live_update.__version__,
            }), encoding="utf-8")
            update.folder.mkdir()
            self.assertFalse(finished())
            update.folder.rmdir()
            maintenance.return_value = True
            self.assertFalse(finished())
            maintenance.return_value = False
            return finished()

        with patch.object(recovery, "recovery_paused", return_value=False) as maintenance, \
             patch.object(live_update, "_wait_for", side_effect=verify):
            self.assertTrue(live_update.wait_for_recovery_handoff(update.token))

    def test_application_readiness_is_refreshed_while_handoff_is_active(self):
        update = self.transaction
        update.folder.mkdir()
        update.command.write_text("start", encoding="ascii")
        status = Mock()
        monitor = Mock()
        monitor.observing.return_value = True
        with patch.object(live_update.config, "load", return_value={}):
            live_update.signal_ready(status, monitor, update.token)
            self.assertTrue(update.application_ready.is_file())
            callback = status.root.after.call_args.args[1]
            args = status.root.after.call_args.args[2:]
            update.application_ready.unlink()
            callback(*args)
            self.assertTrue(update.application_ready.is_file())
            self.assertEqual(status.show.call_count, 1)
            update.command.write_text("finish", encoding="ascii")
            update.application_ready.unlink()
            callback(*args)
            self.assertFalse(update.application_ready.exists())

    def test_delayed_cleanup_does_not_report_unconfirmed_restart(self):
        update = self.transaction
        with patch.object(update, "_prepare"), \
             patch.object(update, "_start_guard"), \
             patch.object(update, "_request"), \
             patch.object(update, "_wait_until_stopped", side_effect=OSError), \
             patch.object(update, "_restore") as restore, \
             patch.object(update, "_finish", side_effect=OSError):
            with self.assertRaisesRegex(ValueError, "La version précédente"):
                update._run()
        restore.assert_called_once_with()

    def test_readiness_cleanup_retries_a_transient_windows_file_lock(self):
        update = self.transaction
        update.folder.mkdir()
        original_rmdir = Path.rmdir
        calls = 0

        def rmdir(path):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise PermissionError("readiness callback is finishing")
            return original_rmdir(path)

        with patch.object(Path, "rmdir", rmdir), patch.object(live_update.time, "sleep"):
            update._finish()
        self.assertFalse(update.folder.exists())

    def test_swap_waits_for_windows_to_release_the_executable(self):
        update = self.transaction
        update.folder.mkdir()
        update.candidate.write_bytes(b"old")
        update.payload.write_bytes(b"new")
        original_replace = Path.replace
        attempts = 0

        def replace(source, target):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                self.assertEqual(update.candidate.read_bytes(), b"old")
                raise PermissionError(13, "Windows has not released the image", str(target), 5)
            return original_replace(source, target)

        with patch.object(Path, "replace", replace), \
             patch.object(update, "_guard_checkpoint") as checkpoint, \
             patch.object(live_update.time, "sleep"):
            update._replace_binary(update.payload)
        self.assertEqual(update.candidate.read_bytes(), b"new")
        self.assertEqual(attempts, 2)
        self.assertEqual(checkpoint.call_args_list, [(("stop",), {}), (("stop",), {})])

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
            with self.assertRaisesRegex(ValueError, "avant la relance"):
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
