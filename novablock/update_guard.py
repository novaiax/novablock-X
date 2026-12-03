"""Keep normal browser monitoring active during an authorized installer restart."""
import json
import logging
import os
import sys
import tempfile
import time
from pathlib import Path

import psutil

from . import config, recovery
from .paths import PROGRAM_DATA, SHUTDOWN_SENTINEL

log = logging.getLogger("novablock.update_guard")
SESSION_PREFIX = "update-session-"
GUARD_IMAGE = "UpdateGuard.exe"
LEASE_SECONDS = 3
MAX_MAINTENANCE_SECONDS = 120
POLL_MS = 180


def _session_for(token: str) -> Path:
    if len(token) != 32 or any(char not in "0123456789abcdef" for char in token):
        raise ValueError("Invalid update session")
    return PROGRAM_DATA / (SESSION_PREFIX + token)


def atomic_write(path: Path, text: str, *, timestamp: float | None = None) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
    try:
        temporary.write_text(text, encoding="utf-8")
        if timestamp is not None:
            os.utime(temporary, (timestamp, timestamp))
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


class UpdateLease:
    """A relay can shorten existing maintenance authority; loss restores recovery."""

    def __init__(self, token: str):
        self.tag = "verified-update-" + token
        self.stamp = ""
        self.active = False
        self.deadline = 0.0

    def start(self) -> None:
        if recovery.recovery_paused():
            raise RuntimeError("Maintenance already in progress")
        self.active = True
        self.deadline = time.monotonic() + MAX_MAINTENANCE_SECONDS

    def renew(self, *, stopping: bool, now: float) -> None:
        if not self.active or time.monotonic() >= self.deadline:
            raise RuntimeError("Update maintenance authorization expired")
        # Older recovery components use the marker age. Publish their ordinary
        # maintenance format with only a short remaining lifetime.
        expires_soon = now - recovery.MAINTENANCE_MAX_AGE + LEASE_SECONDS
        stamp = str(int(expires_soon))
        atomic_write(recovery.UPDATE_LOCK, stamp, timestamp=expires_soon)
        self.stamp = stamp
        if stopping:
            atomic_write(SHUTDOWN_SENTINEL, self.tag, timestamp=expires_soon)
        else:
            self._remove_if_owned(SHUTDOWN_SENTINEL, self.tag)

    @staticmethod
    def _remove_if_owned(file: Path, expected: str) -> None:
        try:
            if expected and file.read_text(encoding="utf-8").strip() == expected:
                file.unlink(missing_ok=True)
        except FileNotFoundError:
            pass

    def close(self) -> None:
        if self.active:
            self._remove_if_owned(SHUTDOWN_SENTINEL, self.tag)
            self._remove_if_owned(recovery.UPDATE_LOCK, self.stamp)
            self.active = False


def observe_update_command(lease: UpdateLease, state: str, now: float) -> str:
    if state == "stop" and not lease.active:
        lease.start()
    if state not in {"stop", "start"}:
        return ""
    if lease.active:
        lease.renew(stopping=state == "stop", now=now)
        return state
    # An aborted pause needs an acknowledgement even if this relay never
    # entered maintenance. It must not clear another session's markers.
    return "start" if not recovery.recovery_paused() else ""


def run_relay(token: str) -> int:
    """A second copy of the real monitor. No system or browser policy edits."""
    import tkinter as tk

    from .installer import _trusted_update_path
    from .main import current_session_id, is_admin
    from .monitor import WindowMonitor
    from .popup import BlockedPopup
    from . import process_protect

    folder = _session_for(token)
    image = Path(sys.executable)
    if (
        not getattr(sys, "frozen", False) or not is_admin() or not current_session_id()
        or image != folder / GUARD_IMAGE or not _trusted_update_path(image)
        or not config.is_installed() or config.is_temp_unlocked()
        or config.load().get("_config_unreadable")
    ):
        return 1
    plan = json.loads((folder / "plan.json").read_text(encoding="utf-8"))
    owner = psutil.Process(plan["owner_pid"])
    owner_started = plan["owner_started"]

    class UpdatePopup(BlockedPopup):
        def _request_email(self):
            self.feedback.config(text="Réessaie après la mise à jour.")

        def _enter_code(self):
            self.feedback.config(text="Réessaie après la mise à jour.")

    process_protect.harden_current_process()
    root = tk.Tk()
    root.withdraw()
    UpdatePopup.set_parent_root(root)
    monitor = WindowMonitor(on_detect=lambda title, keyword, hwnd: root.after(
        0, UpdatePopup.show, title, keyword, hwnd
    ))
    lease = UpdateLease(token)
    heartbeat = folder / "guard-ready.json"
    command = folder / "guard-command"

    def poll() -> None:
        try:
            try:
                state = command.read_text(encoding="ascii").strip()
            except FileNotFoundError:
                state = ""
            if state == "finish":
                root.quit()
                return
            if monitor.observing() and owner.is_running() and owner.create_time() == owner_started:
                observed = observe_update_command(lease, state, time.time())
                atomic_write(heartbeat, json.dumps({"pid": os.getpid(), "at": time.monotonic(),
                                                   "state": observed}))
        except (OSError, RuntimeError, psutil.Error):
            log.exception("Update continuity verification failed")
        root.after(POLL_MS, poll)

    monitor.start()
    root.after(POLL_MS, poll)
    try:
        root.mainloop()
    finally:
        lease.close()
        heartbeat.unlink(missing_ok=True)
        monitor.stop()
        root.destroy()
    return 0
