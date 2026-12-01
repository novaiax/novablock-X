"""Installation and staged updates from the same signed-in Windows session."""
import ctypes
import hashlib
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
from pathlib import Path

from . import __version__, config, persistence, recovery, theme
from .paths import PROGRAM_DATA, secure_program_data

log = logging.getLogger("novablock.installer")
APP_FILENAME = "NovaBlock.exe"
STAGED_FILENAME = "NovaBlock.pending.exe"
MOVEFILE_REPLACE_EXISTING = 0x1
MOVEFILE_DELAY_UNTIL_REBOOT = 0x4
PRIVILEGED_SIDS = {
    "S-1-5-18", "S-1-5-32-544",
    "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464",
}


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _registered_app() -> Path:
    import winreg

    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                        r"Software\Microsoft\Windows\CurrentVersion\Run") as key:
        value, kind = winreg.QueryValueEx(key, "NovaBlock")
    target = Path(str(value).strip().strip('"'))
    if kind != winreg.REG_SZ or not target.is_absolute() or target.name.casefold() != APP_FILENAME.casefold():
        raise ValueError("L’installation existante doit être vérifiée par un administrateur.")
    return target


def _trusted_update_path(path: Path) -> bool:
    import win32security

    # Windows performs replacement on boot as SYSTEM. Every directory along
    # the path must prevent a standard user from redirecting the destination.
    replacement_rights = 0x10000 | 0x40000 | 0x80000 | 0x10000000 | 0x40000000
    child_rights = 0x40
    file_write_rights = 0x2 | 0x4 | 0x10 | 0x100
    for level, entry in enumerate((path, *path.parents)):
        if getattr(entry.lstat(), "st_file_attributes", 0) & 0x400:
            return False
        descriptor = win32security.GetNamedSecurityInfo(
            str(entry), win32security.SE_FILE_OBJECT,
            win32security.OWNER_SECURITY_INFORMATION | win32security.DACL_SECURITY_INFORMATION,
        )
        acl = descriptor.GetSecurityDescriptorDacl()
        owner = win32security.ConvertSidToStringSid(descriptor.GetSecurityDescriptorOwner())
        if acl is None or owner not in PRIVILEGED_SIDS:
            return False
        mask = replacement_rights | (child_rights if level else 0)
        if level <= 1:
            mask |= file_write_rights
        for index in range(acl.GetAceCount()):
            ace = acl.GetAce(index)
            ace_type, ace_flags = ace[0]
            if ace_flags & win32security.INHERIT_ONLY_ACE:
                continue
            if ace_type == win32security.ACCESS_DENIED_ACE_TYPE:
                continue
            if ace_type != win32security.ACCESS_ALLOWED_ACE_TYPE:
                return False
            if (ace[1] & mask) and win32security.ConvertSidToStringSid(ace[-1]) not in PRIVILEGED_SIDS:
                return False
    return True


def _file_version(path: Path) -> tuple[int, ...]:
    import win32api
    import pywintypes

    try:
        info = win32api.GetFileVersionInfo(str(path), "\\")
    except pywintypes.error as exc:
        if exc.winerror not in {1812, 1813, 1814, 1815}:
            raise
        return (0, 0, 0, 0)  # Legacy builds had no Windows version resource.
    high, low = info["FileVersionMS"], info["FileVersionLS"]
    return (high >> 16, high & 0xFFFF, low >> 16, low & 0xFFFF)


def _queue_windows_replace(source: Path, target: Path) -> None:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    rename = kernel.MoveFileExW
    rename.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if not rename(str(source), str(target), MOVEFILE_REPLACE_EXISTING | MOVEFILE_DELAY_UNTIL_REBOOT):
        raise ctypes.WinError(ctypes.get_last_error())


def _copy_verified(source: Path, target: Path) -> None:
    with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".tmp", delete=False) as output:
        temporary = Path(output.name)
    try:
        with temporary.open("wb") as output, source.open("rb") as input_file:
            shutil.copyfileobj(input_file, output)
            output.flush()
            os.fsync(output.fileno())
        if _digest(temporary) != _digest(source):
            raise OSError("La copie de l’exécutable a échoué.")
        temporary.rename(target)
    finally:
        temporary.unlink(missing_ok=True)


def prepare_update(source: Path, target: Path) -> str:
    if _digest(source) == _digest(target):
        return "Cette version de NovaBlock est déjà installée."
    new_version, current_version = _file_version(source), _file_version(target)
    if new_version <= current_version or new_version == (0, 0, 0, 0):
        raise ValueError("L’exécutable téléchargé n’est pas plus récent que la version installée.")
    if not _trusted_update_path(target):
        raise ValueError("Le dossier de l’ancienne installation doit être sécurisé avant la mise à jour.")
    if recovery.recovery_paused() or not recovery.fast_layer_healthy():
        raise ValueError("La récupération automatique doit être active avant la mise à jour.")
    pending = target.with_name(STAGED_FILENAME)
    if pending.exists():
        raise ValueError("Une mise à jour est déjà en attente du prochain redémarrage de Windows.")
    _copy_verified(source, pending)
    try:
        _queue_windows_replace(pending, target)
    except OSError:
        pending.unlink()
        raise
    return "Mise à jour prête. Elle s’appliquera au prochain redémarrage normal de Windows."


def _bootstrap_install(source: Path, target: Path) -> str:
    secure_program_data()
    if target.exists() and _digest(source) != _digest(target):
        raise ValueError("Un exécutable existe déjà ici. Vérifie l’installation existante.")
    if not target.exists():
        _copy_verified(source, target)
    subprocess.Popen([str(target)], env=dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1"))
    return ""


def _show(title: str, explanation: str, action: str, callback) -> int:
    root = tk.Tk()
    root.title(title)
    root.configure(bg=theme.BG)
    root.resizable(False, False)
    theme.install_styles(root)
    header = tk.Frame(root, bg=theme.HEADER, padx=26, pady=20)
    header.pack(fill="x")
    theme.brand_mark(header).pack(side="left", padx=(0, 14))
    tk.Label(header, text=title, font=theme.FONT_LG,
             fg=theme.PAPER, bg=theme.HEADER).pack(side="left")
    body = tk.Frame(root, bg=theme.BG, padx=26, pady=24)
    body.pack(fill="both", expand=True)
    tk.Label(body, text=explanation, font=theme.FONT_MD, fg=theme.INK,
             bg=theme.BG, wraplength=480, justify="left").pack(anchor="w")
    feedback = tk.Label(body, text="", font=theme.FONT_SM, fg=theme.MUTED,
                        bg=theme.BG, wraplength=480, justify="left")
    feedback.pack(anchor="w", pady=(16, 10))
    actions = tk.Frame(body, bg=theme.BG)
    actions.pack(fill="x")
    result = 0

    def finish(message: str, failed: bool = False):
        nonlocal result
        result = int(failed)
        root.protocol("WM_DELETE_WINDOW", root.destroy)
        close.state(["!disabled"])
        if not message:
            root.destroy()
            return
        feedback.config(text=message, fg=theme.PRIMARY if failed else theme.POSITIVE)

    def start():
        launch.state(["disabled"])
        close.state(["disabled"])
        root.protocol("WM_DELETE_WINDOW", lambda: None)
        feedback.config(text="Préparation en cours…")
        def work():
            try:
                message = callback()
            except ValueError as exc:
                root.after(0, finish, str(exc), True)
            except Exception:
                log.exception("Installer operation failed")
                root.after(0, finish, "La préparation a échoué. Vérifie les droits Windows et réessaie.", True)
            else:
                root.after(0, finish, message)
        threading.Thread(target=work, daemon=True).start()

    launch = theme.button(actions, action, start, kind="Primary")
    launch.pack(side="left", padx=(0, 8))
    close = theme.button(actions, "Fermer", root.destroy, kind="Quiet")
    close.pack(side="left")
    launch.focus_set()
    root.mainloop()
    return result


def route_packaged_launch() -> int | None:
    if not getattr(sys, "frozen", False):
        return None
    source = Path(sys.executable)
    home = PROGRAM_DATA / APP_FILENAME
    if source.resolve() == home.resolve():
        return None
    if config.is_installed():
        try:
            target = _registered_app()
        except (OSError, ValueError):
            log.warning("Application registration could not be verified")
            return 1
        if source.resolve() == target.resolve():
            return None
        return _show(
            f"Mise à jour vers NovaBlock {__version__}",
            "NovaBlock est déjà installé sur ce PC. Tes réglages et ton blocage restent actifs. "
            "La version préparée démarrera au prochain redémarrage de Windows.",
            "Préparer la mise à jour", lambda: prepare_update(source, target),
        )
    return _show("Installer NovaBlock", "L’assistant configure le blocage, tes contacts "
                 "et la récupération automatique dans la même installation.",
                 "Commencer", lambda: _bootstrap_install(source, home))


def install_bundled_recovery() -> None:
    if not getattr(sys, "frozen", False) or recovery.recovery_paused() or config.load().get("_config_unreadable"):
        return
    component = Path(sys._MEIPASS) / "update.exe"
    if not component.is_file() or not persistence.logon_task_matches_current_user():
        log.error("Bundled recovery cannot be installed")
        return
    receipt = PROGRAM_DATA / "bundled-recovery.sha256"
    try:
        checksum = _digest(component)
        if recovery.fast_layer_healthy() and receipt.is_file() and receipt.read_text("ascii") == checksum:
            return
        result = subprocess.run([str(component), "--repair"], timeout=90,
                                capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode or not recovery.fast_layer_healthy():
            log.error("Bundled recovery failed its health check")
            return
        receipt.write_text(checksum, encoding="ascii")
    except (OSError, subprocess.SubprocessError):
        log.exception("Bundled recovery installation failed")
