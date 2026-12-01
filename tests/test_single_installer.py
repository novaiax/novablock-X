import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from novablock import installer


class SingleInstallerTests(unittest.TestCase):
    def setUp(self):
        trial = self.enterContext(tempfile.TemporaryDirectory())
        root = Path(trial)
        self.source = root / "download.exe"
        self.source.write_bytes(b"fixture-new")
        self.installed = root / "NovaBlock.exe"
        self.installed.write_bytes(b"fixture-old")

    def version(self, file):
        return (1, 0, 40, 0) if file == self.source else (1, 0, 39, 0)

    def test_existing_installation_is_staged_without_touching_running_executable(self):
        with patch.object(installer, "_file_version", side_effect=self.version), \
             patch.object(installer, "_trusted_update_path", return_value=True), \
             patch.object(installer.recovery, "recovery_paused", return_value=False), \
             patch.object(installer.recovery, "fast_layer_healthy", return_value=True), \
             patch.object(installer, "_queue_windows_replace") as queue:
            installer.prepare_update(self.source, self.installed)
        pending = self.installed.with_name(installer.STAGED_FILENAME)
        self.assertEqual(pending.read_bytes(), self.source.read_bytes())
        self.assertEqual(self.installed.read_bytes(), b"fixture-old")
        queue.assert_called_once_with(pending, self.installed)

    def test_unsafe_legacy_destination_does_not_schedule_a_replacement(self):
        with patch.object(installer, "_file_version", side_effect=self.version), \
             patch.object(installer, "_trusted_update_path", return_value=False), \
             patch.object(installer, "_queue_windows_replace") as queue:
            with self.assertRaises(ValueError):
                installer.prepare_update(self.source, self.installed)
        queue.assert_not_called()
        self.assertFalse(self.installed.with_name(installer.STAGED_FILENAME).exists())

    def test_downgrade_and_existing_same_release_do_not_touch_disk(self):
        with patch.object(installer, "_queue_windows_replace") as queue, \
             patch.object(installer, "_file_version", return_value=(1, 0, 40, 0)):
            with self.assertRaises(ValueError):
                installer.prepare_update(self.source, self.installed)
            self.installed.write_bytes(self.source.read_bytes())
            self.assertIn("déjà installée", installer.prepare_update(self.source, self.installed))
        queue.assert_not_called()

    def test_failed_registration_rolls_back_the_candidate(self):
        with patch.object(installer, "_file_version", side_effect=self.version), \
             patch.object(installer, "_trusted_update_path", return_value=True), \
             patch.object(installer.recovery, "recovery_paused", return_value=False), \
             patch.object(installer.recovery, "fast_layer_healthy", return_value=True), \
             patch.object(installer, "_queue_windows_replace", side_effect=OSError):
            with self.assertRaises(OSError):
                installer.prepare_update(self.source, self.installed)
        self.assertEqual(self.installed.read_bytes(), b"fixture-old")
        self.assertFalse(self.installed.with_name(installer.STAGED_FILENAME).exists())

    def test_clean_install_launches_the_protected_copy(self):
        target = self.installed.with_name("new.exe")
        with patch.object(installer, "secure_program_data") as secure, \
             patch.object(installer.subprocess, "Popen") as launch:
            self.assertEqual(installer._bootstrap_install(self.source, target), "")
        secure.assert_called_once()
        self.assertEqual(target.read_bytes(), self.source.read_bytes())
        self.assertEqual(launch.call_args.args[0], [str(target)])

    def test_external_binary_selects_update_when_an_installation_exists(self):
        with patch.object(installer.sys, "frozen", True, create=True), \
             patch.object(installer.sys, "executable", str(self.source)), \
             patch.object(installer.config, "is_installed", return_value=True), \
             patch.object(installer, "_registered_app", return_value=self.installed), \
             patch.object(installer, "_show", return_value=0) as show:
            self.assertEqual(installer.route_packaged_launch(), 0)
        self.assertIn("Mise à jour", show.call_args.args[0])

    def test_installed_binary_starts_normally_instead_of_prompting_for_update(self):
        with patch.object(installer.sys, "frozen", True, create=True), \
             patch.object(installer.sys, "executable", str(self.installed)), \
             patch.object(installer.config, "is_installed", return_value=True), \
             patch.object(installer, "_registered_app", return_value=self.installed), \
             patch.object(installer, "_show") as show:
            self.assertIsNone(installer.route_packaged_launch())
        show.assert_not_called()


if __name__ == "__main__":
    unittest.main()
