import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from novablock import installer, live_update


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

    def test_existing_installation_uses_guarded_restart(self):
        with patch.object(installer, "_file_version", side_effect=self.version), \
             patch.object(live_update, "GuardedUpdate") as transaction:
            transaction.return_value.run.return_value = ""
            self.assertEqual(installer.prepare_update(self.source, self.installed), "")
        transaction.assert_called_once_with(self.source, self.installed)
        transaction.return_value.run.assert_called_once_with()
        self.assertEqual(self.installed.read_bytes(), b"fixture-old")

    def test_downgrade_and_existing_same_release_do_not_start_a_handoff(self):
        with patch.object(live_update, "GuardedUpdate") as transaction, \
             patch.object(installer, "_file_version", return_value=(1, 0, 40, 0)):
            with self.assertRaises(ValueError):
                installer.prepare_update(self.source, self.installed)
            self.installed.write_bytes(self.source.read_bytes())
            self.assertIn("déjà installée", installer.prepare_update(self.source, self.installed))
        transaction.assert_not_called()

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
        self.assertEqual(show.call_args.args[2], "Mettre à jour")

    def test_external_binary_offers_install_for_a_new_pc(self):
        with patch.object(installer.sys, "frozen", True, create=True), \
             patch.object(installer.sys, "executable", str(self.source)), \
             patch.object(installer.config, "is_installed", return_value=False), \
             patch.object(installer, "_show", return_value=0) as show:
            self.assertEqual(installer.route_packaged_launch(), 0)
        self.assertEqual(show.call_args.args[2], "Installer")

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
