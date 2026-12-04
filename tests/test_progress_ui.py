from copy import deepcopy
from datetime import date, datetime, timedelta
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import patch

from novablock import config, streaks, theme
from novablock.progress_ui import ProgressPanel


def descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from descendants(child)


class FailurePersistenceTests(unittest.TestCase):
    def test_confirmed_failure_is_saved_once_and_preserves_protected_settings(self):
        installed = {
            "install_ts": datetime(2026, 1, 1).timestamp(),
            "friend_email": "contact@example.org", "code_hash": "unchanged",
            "temp_unlock_until": 0, "uninstall_initiated_at": 123,
            "custom_popup_domains": ["example.org"], "failure_history": [],
        }
        original = deepcopy(installed)
        chosen = date.today() - timedelta(days=3)
        with patch.object(config, "load", return_value=installed), patch.object(config, "save") as save:
            updated = config.record_failure(chosen)
        save.assert_called_once_with(updated)
        self.assertEqual(installed, original)
        self.assertEqual(updated["streak_start_date"], chosen.isoformat())
        self.assertEqual(len(updated["failure_history"]), 1)
        for key in original.keys() - {"failure_history"}:
            self.assertEqual(updated[key], original[key])

    def test_unreadable_configuration_cannot_be_overwritten(self):
        with patch.object(config, "load", return_value={"_config_unreadable": True}), \
             patch.object(config, "save") as save:
            with self.assertRaises(ValueError):
                config.record_failure(date.today())
        save.assert_not_called()

    def test_future_date_cannot_be_saved(self):
        with patch.object(config, "load", return_value={}), patch.object(config, "save") as save:
            with self.assertRaises(ValueError):
                config.record_failure(date.today() + timedelta(days=1))
        save.assert_not_called()

    def test_persistence_error_is_not_reported_as_success(self):
        with patch.object(config, "load", return_value={}), \
             patch.object(config, "save", side_effect=OSError("disk unavailable")):
            with self.assertRaises(OSError):
                config.record_failure(date.today())


class ProgressWidgetTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        self.root.withdraw()
        theme.install_styles(self.root)
        self.callback_errors = []
        self.root.report_callback_exception = lambda *error: self.callback_errors.append(error)
        self.cfg = {
            "install_ts": (datetime.now() - timedelta(days=20)).timestamp(),
            "streak_start_date": (date.today() - timedelta(days=7)).isoformat(),
            "failure_history": [],
        }
        self.load = patch.object(config, "load", side_effect=lambda: deepcopy(self.cfg))
        self.load.start()
        self.addCleanup(self.load.stop)
        self.save = patch.object(config, "save")
        self.saved = self.save.start()
        self.addCleanup(self.save.stop)
        self.panel = ProgressPanel(self.root, window=self.root,
                                   center=lambda widget, width, height: widget.geometry(f"{width}x{height}"))
        self.panel.pack(fill="both", expand=True)
        self.panel.refresh(self.cfg)

    def tearDown(self):
        if hasattr(self, "root"):
            self.root.destroy()

    def button(self, dialog, text):
        return next(widget for widget in descendants(dialog)
                    if isinstance(widget, (tk.Button, ttk.Button)) and widget.cget("text") == text)

    def entry(self, dialog):
        return next(widget for widget in descendants(dialog) if isinstance(widget, tk.Entry))

    def test_opening_and_cancelling_reset_does_not_save_or_change_counter(self):
        original = deepcopy(self.cfg)
        before = self.panel.counter.cget("text")
        self.panel.reset_button.invoke()
        dialog = self.panel._reset_dialog
        self.assertEqual(self.entry(dialog).get(), date.today().strftime("%d/%m/%Y"))
        self.button(dialog, "Annuler").invoke()
        self.saved.assert_not_called()
        self.assertEqual(self.cfg, original)
        self.assertEqual(self.panel.counter.cget("text"), before)

    def test_invalid_or_future_date_keeps_dialog_open_without_saving(self):
        self.panel.open_reset()
        dialog = self.panel._reset_dialog
        entry = self.entry(dialog)
        for value in ("31/02/2026", (date.today() + timedelta(days=1)).strftime("%d/%m/%Y")):
            entry.delete(0, "end")
            entry.insert(0, value)
            self.button(dialog, "Enregistrer l’échec").invoke()
            self.assertTrue(dialog.winfo_exists())
            self.saved.assert_not_called()
        self.assertFalse(self.callback_errors)

    def test_backdated_confirmation_saves_one_failure_and_updates_counter(self):
        self.panel.open_reset()
        dialog = self.panel._reset_dialog
        chosen = date.today() - timedelta(days=3)
        entry = self.entry(dialog)
        entry.delete(0, "end")
        entry.insert(0, chosen.strftime("%d/%m/%Y"))
        with patch.object(self.panel, "show_failure") as popup:
            self.button(dialog, "Enregistrer l’échec").invoke()
        self.saved.assert_called_once()
        saved = self.saved.call_args.args[0]
        self.assertEqual(saved["failure_history"][0]["failure_date"], chosen.isoformat())
        self.assertEqual(len(saved["failure_history"]), 1)
        self.assertEqual(self.panel.counter.cget("text"), "3 jours")
        self.assertFalse(dialog.winfo_exists())
        popup.assert_called_once_with(chosen)
        self.assertFalse(self.callback_errors)

    def test_failed_save_keeps_existing_counter_and_does_not_show_failure(self):
        self.panel.open_reset()
        dialog = self.panel._reset_dialog
        self.saved.side_effect = OSError("disk unavailable")
        before = self.panel.counter.cget("text")
        with patch.object(self.panel, "show_failure") as popup:
            self.button(dialog, "Enregistrer l’échec").invoke()
        self.assertTrue(dialog.winfo_exists())
        self.assertEqual(self.panel.counter.cget("text"), before)
        popup.assert_not_called()
        self.assertFalse(self.callback_errors)

    def test_failure_popup_animation_stops_cleanly_when_closed(self):
        self.panel.show_failure(date.today())
        self.root.update()
        popup = next(widget for widget in self.root.winfo_children()
                     if isinstance(widget, tk.Toplevel))
        self.assertTrue(any(isinstance(widget, tk.Label) and widget.cget("text") == "Tu as perdu."
                            for widget in descendants(popup)))
        canvas = next(widget for widget in descendants(popup) if isinstance(widget, tk.Canvas))
        self.assertEqual(len(canvas.find_withtag("rain")), 20)
        popup.destroy()
        self.root.update()
        self.assertFalse(self.callback_errors)

    def test_history_period_selection_is_read_only(self):
        self.panel.open_history()
        history = self.panel._history
        selectors = [widget for widget in descendants(history) if isinstance(widget, ttk.Combobox)]
        selectors[0].set("Mois")
        selectors[0].event_generate("<<ComboboxSelected>>")
        self.root.update()
        self.assertEqual(str(selectors[2].cget("state")), "readonly")
        selectors[0].set("Année")
        selectors[0].event_generate("<<ComboboxSelected>>")
        self.root.update()
        self.assertEqual(str(selectors[2].cget("state")), "disabled")
        self.saved.assert_not_called()
        self.assertFalse(self.callback_errors)

    def test_small_history_keeps_chart_and_dates_accessible_by_scrolling(self):
        self.root.deiconify()
        self.panel.open_history()
        history = self.panel._history
        history.geometry("740x580")
        self.root.update()
        canvases = [widget for widget in descendants(history) if isinstance(widget, tk.Canvas)]
        viewport, chart = canvases[0], canvases[-1]
        self.assertTrue(chart.winfo_ismapped())
        self.assertGreaterEqual(chart.winfo_height(), 140)
        region = [float(value) for value in viewport.cget("scrollregion").split()]
        self.assertGreater(region[3] - region[1], viewport.winfo_height())
        viewport.yview_moveto(1)
        self.root.update()
        table = next(widget for widget in descendants(history) if isinstance(widget, ttk.Treeview))
        table_top = table.winfo_rooty() - history.winfo_rooty()
        self.assertGreaterEqual(table_top, 0)
        self.assertLessEqual(table_top + table.winfo_height(), history.winfo_height())
        self.saved.assert_not_called()
        self.assertFalse(self.callback_errors)


if __name__ == "__main__":
    unittest.main()
