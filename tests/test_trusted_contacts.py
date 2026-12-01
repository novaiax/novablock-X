import unittest
from types import SimpleNamespace
from unittest.mock import patch

from novablock import config, mailer, tamper


class TrustedContactTests(unittest.TestCase):
    primary = {"friend_email": "first@example.org", "friend_name": "Premier"}
    backup = {"backup_friend_email": "second@example.org", "backup_friend_name": "Second"}

    def test_existing_installation_keeps_its_single_contact(self):
        self.assertEqual(config.trusted_contacts(self.primary), [("first@example.org", "Premier")])

    def test_contact_change_requires_the_current_code(self):
        with patch.object(config, "load", return_value=self.primary.copy()), \
             patch.object(config, "save") as save:
            self.assertFalse(config.update_contact_settings(self.backup))
            save.assert_not_called()

    def test_contact_change_revokes_the_previous_code_and_preserves_filter_settings(self):
        installed = dict(self.primary, code_hash="old", temp_unlock_until=0,
                         uninstall_initiated_at=24, custom_popup_domains=["example.org"])
        contacts = {"friend_email": "replacement@example.org", "friend_name": "Nouveau"} | self.backup
        with patch.object(config, "load", return_value=installed.copy()), \
             patch.object(config, "verify_current_code", return_value=True) as verify, \
             patch.object(config.crypto, "hash_code", return_value="revoked"), \
             patch.object(config, "save") as save:
            self.assertTrue(config.update_contact_settings(contacts, code="test"))
            verify.assert_called_once()
            self.assertEqual(save.call_args.args[0], installed | contacts | {"code_hash": "revoked"})

    def test_duplicate_addresses_are_rejected(self):
        with patch.object(config, "load", return_value=self.primary.copy()), \
             patch.object(config, "verify_current_code", return_value=True), \
             patch.object(config, "save") as save:
            with self.assertRaises(ValueError):
                config.update_contact_settings({"backup_friend_email": "FIRST@example.org"}, code="test")
            save.assert_not_called()

    def test_one_request_notifies_each_contact_and_keeps_a_delivered_code_valid(self):
        cfg = self.primary | self.backup
        with patch.object(config, "load", return_value=cfg), \
             patch.object(config.trusted_clock, "verified_now", return_value=100), \
             patch.object(config, "record_unlock_request", return_value=1) as record, \
             patch.object(config, "count_requests_total", return_value=1), \
             patch.object(config, "save") as save, \
             patch.object(mailer, "send_unlock_request", side_effect=[True, False]) as send:
            self.assertEqual(mailer.request_unlock_code(), (1, 2))
            self.assertEqual([call.args[2] for call in send.call_args_list], ["first@example.org", "second@example.org"])
            code = send.call_args_list[0].kwargs["code"]
            self.assertEqual(code, send.call_args_list[1].kwargs["code"])
            self.assertTrue(config.crypto.verify_code(code, save.call_args.args[0]["code_hash"]))
            record.assert_called_once()

    def test_failed_delivery_preserves_the_previous_code(self):
        with patch.object(config, "load", return_value=self.primary), \
             patch.object(config.trusted_clock, "verified_now", return_value=100), \
             patch.object(config, "record_unlock_request", return_value=1), \
             patch.object(config, "count_requests_total", return_value=1), \
             patch.object(config, "save") as save, \
             patch.object(mailer, "send_unlock_request", return_value=False):
            self.assertEqual(mailer.request_unlock_code(), (0, 1))
            save.assert_not_called()

    def test_delivery_cannot_activate_a_code_for_contacts_that_were_replaced(self):
        replacement = dict(self.primary, friend_email="replacement@example.org")
        with patch.object(config, "load", side_effect=[self.primary, replacement]), \
             patch.object(config.trusted_clock, "verified_now", return_value=100), \
             patch.object(config, "record_unlock_request", return_value=1), \
             patch.object(config, "count_requests_total", return_value=1), \
             patch.object(config, "save") as save, \
             patch.object(mailer, "send_unlock_request", return_value=True):
            self.assertEqual(mailer.request_unlock_code(), (0, 1))
            save.assert_not_called()

    def test_tamper_alerts_do_not_share_contact_addresses(self):
        cfg = self.primary | self.backup | {"resend_api_key": "fake"}
        with patch.object(config, "load", return_value=cfg), \
             patch.object(tamper, "_should_send", return_value=True), \
             patch.object(tamper.requests, "post", return_value=SimpleNamespace(status_code=200)) as send:
            self.assertTrue(tamper.send_tamper_alert(tamper.WRONG_CODE_FLOOD))
            self.assertEqual([call.kwargs["json"]["to"] for call in send.call_args_list],
                             [["first@example.org"], ["second@example.org"]])


if __name__ == "__main__":
    unittest.main()
