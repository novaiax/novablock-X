"""Use the normal application restart while a second monitor covers the handoff."""
import json
import logging
import os
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

import psutil

from . import __version__, config, persistence, recovery, update_guard
from .paths import HEARTBEAT_FILE, LOGON_TASK_NAME, MAIN_PID_FILE, PROGRAM_DATA, secure_program_data

log = logging.getLogger("novablock.live_update")


@contextmanager
def installer_lock(timeout_ms: int = 0):
    import win32event

    lock = win32event.CreateMutex(None, False, "Global\\NovaBlock_Installer_SingleInstance")
    acquired = False
    try:
        acquired = win32event.WaitForSingleObject(lock, timeout_ms) in (
            win32event.WAIT_OBJECT_0, win32event.WAIT_ABANDONED,
        )
        yield acquired
    finally:
        try:
            if acquired:
                win32event.ReleaseMutex(lock)
        finally:
            lock.Close()


def _process_matches(pid: int, image: Path) -> bool:
    try:
        return Path(psutil.Process(pid).exe()) == image
    except (OSError, ValueError, TypeError, psutil.Error):
        return False


def _active_process(image: Path) -> bool:
    try:
        return _process_matches(int(MAIN_PID_FILE.read_text(encoding="ascii")), image)
    except (OSError, ValueError):
        return False


def _app_processes(image: Path) -> set[int]:
    return {
        process.pid for process in psutil.process_iter(("exe",))
        if process.info["exe"] and Path(process.info["exe"]) == image
    }


def _fresh_report(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if 0 <= time.monotonic() - data["at"] < 1:
            return data
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return {}


def _wait_for(check, *, timeout: float, description: str, checkpoint=None):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if checkpoint:
            checkpoint()
        if value := check():
            return value
        time.sleep(0.1)
    raise RuntimeError(description)


class GuardedUpdate:
    def __init__(self, source: Path, previous: Path):
        from .installer import APP_FILENAME

        self.source = source
        self.previous = previous
        self.candidate = PROGRAM_DATA / APP_FILENAME
        self.token = uuid.uuid4().hex
        self.folder = update_guard._session_for(self.token)
        self.image = self.folder / update_guard.GUARD_IMAGE
        self.payload = self.folder / "candidate.exe"
        self.backup = self.folder / "original.exe"
        self.command = self.folder / "guard-command"
        self.guard_ready = self.folder / "guard-ready.json"
        self.application_ready = self.folder / "application-ready.json"
        self.plan = self.folder / "plan.json"
        self.guard = None
        self.replaced_asset = False
        self.shutdown_started = False

    def _guard_has_state(self, state: str) -> bool:
        if self.guard is None or self.guard.poll() is not None:
            return False
        status = _fresh_report(self.guard_ready)
        return status.get("state") == state and _process_matches(status.get("pid", 0), self.image)

    def _guard_checkpoint(self, state: str) -> None:
        if not self._guard_has_state(state):
            raise RuntimeError("The continuity monitor stopped reporting")

    def _request(self, value: str, *, wait: bool = True) -> None:
        update_guard.atomic_write(self.command, value)
        if wait:
            _wait_for(lambda: self._guard_has_state(value), timeout=5,
                      description="The continuity monitor did not acknowledge the requested step")

    def _prepare(self) -> None:
        from .installer import _copy_verified, _digest, _trusted_update_path

        if recovery.recovery_paused() or not recovery.fast_layer_healthy() or not _active_process(self.previous):
            raise ValueError("NovaBlock doit être actif avant la mise à jour.")
        if config.load().get("_config_unreadable") or config.is_temp_unlocked():
            raise ValueError("Le blocage doit être actif avant la mise à jour.")
        if self.candidate.exists() and not _trusted_update_path(self.candidate):
            raise ValueError("L’emplacement de mise à jour doit être vérifié.")
        if self.previous != self.candidate and _app_processes(self.candidate):
            raise ValueError("Une autre version de NovaBlock est déjà en cours de démarrage.")
        self.folder.mkdir()
        _copy_verified(self.source, self.image)
        _copy_verified(self.source, self.payload)
        secure_program_data()
        if not _trusted_update_path(self.image) or not _trusted_update_path(self.payload):
            raise ValueError("La copie de mise à jour doit rester protégée.")
        if self.candidate.exists():
            _copy_verified(self.candidate, self.backup)
        update_guard.atomic_write(self.plan, json.dumps({
            "previous": str(self.previous), "candidate": str(self.candidate),
            "old_digest": _digest(self.previous), "new_digest": _digest(self.payload),
            "owner_pid": os.getpid(), "owner_started": psutil.Process().create_time(),
        }))

    def _start_guard(self) -> None:
        self.guard = subprocess.Popen(
            [str(self.image), "--update-relay", self.token],
            env=dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1"),
        )
        _wait_for(lambda: self._guard_has_state(""), timeout=15,
                  description="The second browser monitor did not become ready")

    def _wait_until_stopped(self, image: Path) -> None:
        _wait_for(lambda: not _app_processes(image), timeout=20,
                  description="The application did not exit voluntarily",
                  checkpoint=lambda: self._guard_checkpoint("stop"))

    def _replace_binary(self, source: Path) -> None:
        def replace() -> bool:
            try:
                source.replace(self.candidate)
            except PermissionError as error:
                if getattr(error, "winerror", None) not in (5, 32, 33):
                    raise
                return False
            return True

        _wait_for(replace, timeout=8,
                  description="Windows did not release the application file after it exited",
                  checkpoint=lambda: self._guard_checkpoint("stop"))

    def _switch_registration(self, *, restore: bool = False, verify_original: bool = False) -> None:
        from .installer import _legacy_update_script

        argument = f" -LiveSession '{self.token}'"
        if restore:
            argument += " -Restore"
        elif verify_original:
            argument += " -VerifyOriginal"
        result = _legacy_update_script(argument)
        if result.returncode:
            raise RuntimeError("The registered application path could not be changed safely")

    def _start_updated_app(self) -> None:
        self._request("start")
        subprocess.Popen([str(self.candidate), "--update-start", self.token],
                         env=dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1"))

    def _updated_app_ready(self) -> dict:
        ready = _fresh_report(self.application_ready)
        return (ready if ready.get("version") == __version__
                and _process_matches(ready.get("pid", 0), self.candidate)
                and _active_process(self.candidate) else {})

    def _verify_native_recovery(self) -> None:
        component = Path(sys._MEIPASS) / "update.exe"
        result = subprocess.run([str(component), "--status"], capture_output=True,
                                creationflags=subprocess.CREATE_NO_WINDOW, timeout=8)
        if result.returncode:
            raise RuntimeError("The recovery component did not recognize the updated process")

    def _restore(self) -> None:
        from .installer import _registered_app

        if not self.shutdown_started:
            return
        if self.replaced_asset:
            self._request("stop")
            self._wait_until_stopped(self.candidate)
        if self.previous != self.candidate and self.replaced_asset:
            if _registered_app() == self.candidate:
                self._switch_registration(restore=True)
            self._switch_registration(verify_original=True)
        if self.replaced_asset:
            if self.backup.is_file():
                self._replace_binary(self.backup)
            elif self.previous != self.candidate:
                self.candidate.unlink()
            self.replaced_asset = False
        self._request("start")
        started = time.time()
        if not _active_process(self.previous):
            code, _, _ = persistence._run(["schtasks", "/Run", "/TN", LOGON_TASK_NAME], timeout=10)
            if code:
                raise RuntimeError("The original application could not be restarted")
            _wait_for(lambda: _active_process(self.previous) and HEARTBEAT_FILE.is_file()
                      and HEARTBEAT_FILE.stat().st_mtime >= started - 1,
                      timeout=20, description="The original application did not report readiness",
                      checkpoint=lambda: self._guard_checkpoint("start"))

    def _finish(self) -> None:
        if self.guard is not None and self.guard.poll() is None:
            self._request("finish", wait=False)
            self.guard.wait(timeout=8)
        deadline = time.monotonic() + 2
        while True:
            try:
                for path in (self.image, self.payload, self.backup, self.plan, self.guard_ready,
                             self.application_ready, self.command):
                    path.unlink(missing_ok=True)
                if self.folder.exists():
                    self.folder.rmdir()
                return
            except OSError:
                # The last readiness callback may still be closing its file.
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)

    def run(self) -> str:
        with installer_lock() as acquired:
            if not acquired:
                raise ValueError("Une mise à jour est déjà en cours.")
            return self._run()

    def _run(self) -> str:
        try:
            self._prepare()
            self._start_guard()
            self.shutdown_started = True
            self._request("stop")
            self._wait_until_stopped(self.previous)
            self._replace_binary(self.payload)
            self.replaced_asset = True
            if self.previous != self.candidate:
                self._switch_registration()
            self._start_updated_app()
            ready = _wait_for(self._updated_app_ready, timeout=25,
                              description="The updated monitor did not report readiness",
                              checkpoint=lambda: self._guard_checkpoint("start"))
            self._verify_native_recovery()
        except Exception as exc:
            log.exception("Guarded application update failed")
            try:
                self._restore()
            except Exception:
                log.exception("Update rollback was not confirmed; the continuity monitor stays active")
                raise ValueError("La relance n’est pas encore confirmée. NovaBlock vérifie la continuité du blocage.") from exc
            try:
                self._finish()
            except (OSError, subprocess.SubprocessError):
                log.exception("Update restoration was confirmed; temporary cleanup could not be completed")
            if not self.shutdown_started:
                raise ValueError("La mise à jour s’est arrêtée avant la relance de NovaBlock.") from exc
            raise ValueError("La mise à jour n’a pas abouti. La version précédente est restée en service ou a été relancée.") from exc
        try:
            update_guard.atomic_write(PROGRAM_DATA / "last-guarded-update.json", json.dumps({
                "version": __version__,
                "session": self.token,
                "secondary_contact_visible": bool(ready.get("secondary_contact_visible", False)),
            }))
        except OSError:
            log.exception("The update receipt could not be written")
        try:
            self._finish()
        except (OSError, subprocess.SubprocessError):
            log.exception("Updated application is active but the temporary relay could not be removed")
        return ""


def run_current(*, rehearse: bool) -> int:
    """Installer entry point; rehearsal only starts and checks the temporary monitor."""
    from .installer import _registered_app, prepare_update
    from .main import current_session_id, is_admin

    if not getattr(sys, "frozen", False) or not is_admin() or not current_session_id():
        return 2
    try:
        source = Path(sys.executable)
        previous = _registered_app()
        if rehearse:
            transaction = GuardedUpdate(source, previous)
            try:
                try:
                    transaction._prepare()
                except Exception:
                    log.exception("The protected update preparation check failed")
                    return 11
                try:
                    transaction._start_guard()
                except Exception:
                    log.exception("The continuity monitor check failed")
                    return 12
            finally:
                transaction._finish()
        else:
            prepare_update(source, previous)
    except Exception:
        log.exception("The protected installer check did not succeed")
        return 1
    return 0


def signal_ready(status, monitor, token: str, show_window: bool = True) -> None:
    """Keep the readiness report fresh for as long as the handoff expects it."""
    folder = update_guard._session_for(token)
    try:
        if (folder / "guard-command").read_text(encoding="ascii").strip() != "start":
            return
        if monitor.observing():
            secondary = config.load().get("backup_friend_email", "").strip()
            visible = bool(secondary and secondary in status.contacts_lbl.cget("text"))
            update_guard.atomic_write(folder / "application-ready.json", json.dumps({
                "version": __version__, "pid": os.getpid(), "at": time.monotonic(),
                "secondary_contact_visible": visible,
            }))
            if show_window:
                status.show()
                show_window = False
    except FileNotFoundError:
        return
    status.root.after(150, signal_ready, status, monitor, token, show_window)


def recovery_handoff_complete(token: str) -> bool:
    """Only this successful update can take over the native recovery layer."""
    folder = update_guard._session_for(token)
    receipt = PROGRAM_DATA / "last-guarded-update.json"
    try:
        if folder.exists() or recovery.recovery_paused():
            return False
        result = json.loads(receipt.read_text(encoding="utf-8"))
        return (isinstance(result, dict) and result.get("session") == token
                and result.get("version") == __version__)
    except (OSError, ValueError):
        return False


def wait_for_recovery_handoff(token: str) -> bool:
    try:
        return _wait_for(lambda: recovery_handoff_complete(token), timeout=30,
                         description="The recovery handoff is not complete")
    except RuntimeError:
        log.warning("Bundled recovery repair deferred until the next regular startup")
        return False
