"""NovaBlock popup variant with safe, explicit one-tab dismissal."""
import threading
import tkinter as tk

from .gui import (
    BlockedPopup as BaseBlockedPopup,
    PRIMARY, ACCENT, MUTED, FONT_MD, FONT_SM,
)
from . import tab_close, theme


class BlockedPopup(BaseBlockedPopup):
    """Popup that closes only the triggering tab when the user dismisses it.

    Unlike the legacy popup, this class does not send Ctrl+W at popup creation
    and never kills the whole browser as a fallback.
    """

    @classmethod
    def set_parent_root(cls, root: tk.Tk) -> None:
        cls._parent_root = root

    def _auto_close_browser_tab(self) -> None:
        # Intentionally disabled. The user asked for the tab to close only
        # after clicking the explicit Fermer button.
        return

    def _followup_kill(self) -> None:
        # Never terminate the browser process. A failure to close one tab must
        # not destroy all Chrome/Edge/Firefox windows and tabs.
        return

    def _on_destroy(self, event=None) -> None:
        if event is not None and event.widget is not self.root:
            return
        type(self)._active = None

    def _close_triggering_tab_and_popup(self) -> None:
        """Keep the blocker visible until the targeted tab closure is confirmed."""
        try:
            import win32gui

            if self.target_hwnd and not win32gui.IsWindow(self.target_hwnd):
                self.root.destroy()
                return
        except Exception:
            pass

        # Hide the topmost popup first so Windows can make the browser the
        # foreground keyboard target. Keep the Tk object alive until the shortcut
        # has been sent.
        try:
            self.root.withdraw()
            self.root.update_idletasks()
        except Exception:
            pass
        try:
            sent = tab_close.close_one_tab(self.target_hwnd)
        except Exception:
            sent = False
        if not sent:
            self._restore_popup()
            self.feedback.config(text="La fermeture de l'onglet n'a pas été confirmée. Réessaie.")
            return
        self.root.after(150, lambda: self._confirm_tab_closed(0))

    def _restore_popup(self) -> None:
        try:
            self.root.deiconify()
            self.root.lift()
            self.root.attributes("-topmost", True)
        except Exception:
            pass

    def _confirm_tab_closed(self, attempts: int) -> None:
        try:
            import win32gui
            if (not win32gui.IsWindow(self.target_hwnd) or
                    win32gui.GetWindowText(self.target_hwnd).strip() != self.detected_title.strip()):
                self.root.destroy()
                return
        except Exception:
            pass
        if attempts == 0:
            self._restore_popup()
        if attempts >= 12:
            self.feedback.config(text="L'onglet semble encore ouvert. NovaBlock reste affiché ; réessaie.")
            return
        self.root.after(150, lambda: self._confirm_tab_closed(attempts + 1))

    def _build(self) -> None:
        unsupported_uc = self.keyword == "UC Browser non contrôlé"
        theme.install_styles(self.root)
        self.root.configure(bg=theme.HEADER)
        card = tk.Frame(self.root, bg=theme.PAPER, padx=38, pady=32)
        card.pack(expand=True, padx=24, pady=24)
        theme.brand_mark(card, size=68, background=theme.PAPER).pack(anchor="w", pady=(0, 12))
        tk.Label(card, text="Navigateur fermé" if unsupported_uc else "Contenu bloqué",
                 font=theme.FONT_HERO, fg=theme.INK, bg=theme.PAPER).pack(anchor="w")
        tk.Label(card,
                 text=f"Détection : {self.keyword}",
                 font=FONT_SM, fg=MUTED, bg=theme.PAPER,
                 wraplength=480, justify="left").pack(anchor="w", pady=(4, 16))
        tk.Label(card,
                 text="Le code de déblocage est envoyé à tes contacts de confiance.",
                 font=FONT_MD, fg=theme.INK, bg=theme.PAPER,
                 wraplength=480, justify="left").pack(anchor="w", pady=(0, 20))

        btns = tk.Frame(card, bg=theme.PAPER)
        btns.pack(anchor="w")
        close = self.root.destroy if unsupported_uc else self._close_triggering_tab_and_popup
        theme.button(btns, "Fermer" if unsupported_uc else "Fermer l’onglet",
                     close, kind="Primary").pack(side="left", padx=(0, 8))
        theme.button(btns, "Demander un code", self._request_email).pack(side="left", padx=(0, 8))
        theme.button(btns, "Saisir le code", self._enter_code, kind="Quiet").pack(side="left")

        self.feedback = tk.Label(card, text="", font=FONT_SM, fg=MUTED, bg=theme.PAPER,
                                 justify="left", wraplength=480)
        self.feedback.pack(anchor="w", pady=(14, 0))
