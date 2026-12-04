import ctypes
import json
import logging
import os
import subprocess
import time
from pathlib import Path

from . import single_instance
from .paths import (
    BLOCK_MARKER_END,
    BLOCK_MARKER_START,
    BLOCKLIST_CACHE,
    HOSTS_BACKUP,
    WINDOWS_HOSTS,
    ensure_dirs,
)

log = logging.getLogger("novablock.blocker")

COMPACT_HOSTS_MARKER = "# NovaBlock compact hosts v1"
FALLBACK_DOMAINS = [
    "pornhub.com", "www.pornhub.com",
    "xvideos.com", "www.xvideos.com",
    "xhamster.com", "www.xhamster.com",
    "redtube.com", "www.redtube.com",
    "youporn.com", "www.youporn.com",
    "tube8.com", "www.tube8.com",
    "spankbang.com", "www.spankbang.com",
    "xnxx.com", "www.xnxx.com",
    "porn.com", "www.porn.com",
    "porntrex.com", "www.porntrex.com",
    "stripchat.com", "www.stripchat.com",
    "chaturbate.com", "www.chaturbate.com",
    "onlyfans.com", "www.onlyfans.com",
    "fansly.com", "www.fansly.com",
    "rule34.xxx", "www.rule34.xxx",
    "e621.net", "www.e621.net",
    "literotica.com", "www.literotica.com",
]

# Always blocked in the local list.
# Yandex is a known porn-bypass (Russian search engine that indexes content
# Google/Bing filter out). All TLD variants are listed.
EXTRA_DOMAINS = [
    # Yandex search + ecosystem
    "yandex.com", "www.yandex.com", "yandex.ru", "www.yandex.ru",
    "yandex.net", "www.yandex.net", "yandex.eu", "www.yandex.eu",
    "yandex.com.tr", "www.yandex.com.tr", "yandex.kz", "www.yandex.kz",
    "yandex.by", "www.yandex.by", "yandex.ua", "www.yandex.ua",
    "yandex.fr", "www.yandex.fr", "yandex.de", "www.yandex.de",
    "yandex.uz", "www.yandex.uz", "yandex.tj", "www.yandex.tj",
    "yandex.tm", "www.yandex.tm", "yandex.az", "www.yandex.az",
    "yandex.com.ge", "www.yandex.com.ge", "yandex.com.am", "www.yandex.com.am",
    "ya.ru", "www.ya.ru",
    "yastatic.net", "yandex-team.ru",
    "search.yandex.com", "search.yandex.ru",
    "video.yandex.com", "video.yandex.ru",
    "images.yandex.com", "images.yandex.ru",
    "m.yandex.com", "m.yandex.ru",
    "mail.yandex.com", "mail.yandex.ru",
    "passport.yandex.com", "passport.yandex.ru",
    "yandex.com.mx", "yandex.com.ar",
    # Other porn-friendly search engines that bypass safe search
    "duckduckgo.com",  # disable if user wants — but DDG safe search is off-by-default
]

# By default we DON'T block DuckDuckGo (legit privacy search) — only Yandex.
EXTRA_DOMAINS = [d for d in EXTRA_DOMAINS if "duckduckgo" not in d]


# Keep explicitly allowed domains out of the generated hosts block.
#
# Protection still applies to genuinely adult titles via the window-title
# monitor in monitor.py (porn/sex/milf/etc. in the page title triggers the
# popup regardless of which site they're on).
#
# Maintenance: add domains as users report false positives. Both the bare
# and the `www.` form should be listed to cover every redirect path.
DOMAIN_WHITELIST = {
    # Streaming platforms occasionally flagged because they index pirated
    # content (mostly mainstream films, not porn). The title monitor still
    # blocks any film with porn-keyword titles.
    "movix.cash", "www.movix.cash",
}

FAMILY_DNS_PRIMARY = "1.1.1.3"
FAMILY_DNS_SECONDARY = "1.0.0.3"
# Cloudflare Family DNS in IPv6 — equivalent to 1.1.1.3 / 1.0.0.3. Required
# because Windows prefers IPv6 DNS over IPv4 when both are set. If we leave
# the DHCPv6-assigned IPv6 DNS in place (often the router's local resolver),
# resolutions go there first — and many home routers' IPv6 resolvers are
# unstable, breaking *all* internet access despite our IPv4 DNS being fine.
FAMILY_DNS_PRIMARY_V6 = "2606:4700:4700::1113"
FAMILY_DNS_SECONDARY_V6 = "2606:4700:4700::1003"

# Ordered list of verified family-safe DNS providers. All entries filter adult
# content at the DNS level on both IP stacks. Providers without their own IPv6
# Family endpoint are paired with Cloudflare Family IPv6 so Windows can never
# escape through an unfiltered DHCPv6/router resolver.
DNS_FALLBACKS = [
    # (name, v4_primary, v4_secondary, v6_primary, v6_secondary)
    ("Cloudflare Family",
     "1.1.1.3", "1.0.0.3",
     "2606:4700:4700::1113", "2606:4700:4700::1003"),
    ("CleanBrowsing Family",
     "185.228.168.168", "185.228.169.168",
     "2a0d:2a00:1::", "2a0d:2a00:2::"),
    ("OpenDNS FamilyShield",
     "208.67.222.123", "208.67.220.123",
     FAMILY_DNS_PRIMARY_V6, FAMILY_DNS_SECONDARY_V6),
]


# DNS-level SafeSearch enforcement.
# Maps the public hostname → the Google/YouTube/Bing-provided "safe variant" IP.
# Works for ALL browsers (Firefox, Edge, Chrome, Brave, etc.) because the DNS
# resolver (system → hosts file) returns the safe IP before the browser even
# tries to load the real one.
SAFESEARCH_HOSTS_MAP = [
    # Google SafeSearch — forcesafesearch.google.com
    ("www.google.com", "216.239.38.120"),
    ("google.com", "216.239.38.120"),
    ("www.google.fr", "216.239.38.120"),
    ("google.fr", "216.239.38.120"),
    ("www.google.co.uk", "216.239.38.120"),
    ("google.co.uk", "216.239.38.120"),
    ("www.google.de", "216.239.38.120"),
    ("google.de", "216.239.38.120"),
    # YouTube Restricted Mode is intentionally NOT enforced here. Google
    # disables the comments section on every video when Restricted Mode is
    # active (even Moderate), which makes normal YouTube usage broken.
    # Porn-on-YouTube is covered by the adult-keyword title monitor and
    # the hosts blocklist instead.
    # Bing SafeSearch (strict) — strict.bing.com
    ("www.bing.com", "204.79.197.220"),
    ("bing.com", "204.79.197.220"),
    # Note: DuckDuckGo and Yandex have no DNS-level safesearch.
    # DDG: not a problem (no image/video porn surfacing).
    # Yandex: blocked entirely via EXTRA_DOMAINS.
]


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _dns_reachable(ip: str, timeout: float = 2.0) -> bool:
    """Send a minimal DNS query (UDP 53) and wait briefly for a response.
    Used to pick a working family-safe DNS from the fallback list."""
    if not ip:
        return False
    import socket
    try:
        family = socket.AF_INET6 if ":" in ip else socket.AF_INET
        sock = socket.socket(family, socket.SOCK_DGRAM)
        sock.settimeout(timeout)
        # A-record query for "example.com" (0x1234 = transaction id)
        query = (
            b"\x12\x34\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00"
            b"\x07example\x03com\x00\x00\x01\x00\x01"
        )
        sock.sendto(query, (ip, 53))
        sock.recvfrom(512)
        sock.close()
        return True
    except Exception:
        return False


def choose_family_dns() -> tuple[str, str, str, str, str]:
    """Pick the first reachable family-safe DNS provider from DNS_FALLBACKS.
    Returns (name, v4_primary, v4_secondary, v6_primary, v6_secondary).

    If none of the fallbacks respond (e.g. captive portal, no internet),
    return Cloudflare Family anyway — the hosts file block stays in place and
    DNS will start working again once the network recovers. NEVER returns
    the user's DHCP DNS (that would defeat the family filter)."""
    for name, v4p, v4s, v6p, v6s in DNS_FALLBACKS:
        if _dns_reachable(v4p, timeout=1.5):
            log.info("DNS choice: %s (%s reachable)", name, v4p)
            return name, v4p, v4s, v6p, v6s
    log.warning("No family-safe DNS reachable — falling back to Cloudflare Family anyway")
    name, v4p, v4s, v6p, v6s = DNS_FALLBACKS[0]
    return name, v4p, v4s, v6p, v6s


def _run(cmd: list[str], check: bool = False, timeout: int = 30) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
        )
        if check and proc.returncode != 0:
            log.warning("cmd failed %s: %s", cmd, proc.stderr.strip())
        return proc.returncode, proc.stdout, proc.stderr
    except subprocess.TimeoutExpired:
        log.warning("cmd timeout %s", cmd)
        return -1, "", "timeout"
    except Exception as e:
        log.warning("cmd error %s: %s", cmd, e)
        return -1, "", str(e)


def backup_hosts(original: str) -> None:
    ensure_dirs()
    if HOSTS_BACKUP.exists():
        return
    if WINDOWS_HOSTS.exists():
        HOSTS_BACKUP.write_text(original, encoding="utf-8", errors="surrogateescape", newline="")
        log.info("Backed up hosts file")


def _hosts_parts(content: str) -> tuple[str, str, str]:
    """Keep the text before and after the one complete managed block."""
    lines = content.splitlines(keepends=True)
    starts = [index for index, line in enumerate(lines) if line.strip() == BLOCK_MARKER_START]
    ends = [index for index, line in enumerate(lines) if line.strip() == BLOCK_MARKER_END]
    if not starts and not ends:
        return content, "", ""
    if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
        raise ValueError("Invalid NovaBlock markers in hosts")
    start, end = starts[0], ends[0] + 1
    return "".join(lines[:start]), "".join(lines[start:end]), "".join(lines[end:])


def _read_hosts_text(path: Path) -> str:
    with path.open(encoding="utf-8", errors="surrogateescape", newline="") as stream:
        return stream.read()


def _build_block(domains: list[str]) -> str:
    seen: set[str] = set()
    out = [BLOCK_MARKER_START]
    # SafeSearch redirects (specific IP, not 0.0.0.0) — at the top so they take precedence
    out.append("# SafeSearch enforcement (DNS-level, all browsers)")
    for host, ip in SAFESEARCH_HOSTS_MAP:
        if not ip or "." not in ip:
            continue
        out.append(f"{ip} {host}")
        seen.add(host)
    out.append("")
    out.append("# Local blocklist. Family DNS filters the wider category.")
    for d in domains:
        d = d.strip().lower()
        if not d or d in seen or "." not in d:
            continue
        seen.add(d)
        out.append(f"0.0.0.0 {d}")
    out.extend((COMPACT_HOSTS_MARKER, BLOCK_MARKER_END))
    return "\n".join(out) + "\n"


HOSTS_ACL = ("*S-1-5-18:F", "*S-1-5-32-544:F", "*S-1-5-32-545:R")


def unlock_hosts_acl() -> None:
    """Take ownership and grant Administrators full control on hosts."""
    # takeown is required because previous install may have removed
    # WRITE_DAC permission for Administrators.
    _run(["takeown", "/f", str(WINDOWS_HOSTS)], timeout=15)
    _run(["icacls", str(WINDOWS_HOSTS), "/reset"], timeout=15)
    _run(["icacls", str(WINDOWS_HOSTS), "/grant:r", *HOSTS_ACL], timeout=15)


def lock_hosts_acl() -> None:
    code, _, _ = _run(["icacls", str(WINDOWS_HOSTS), "/grant:r", *HOSTS_ACL], check=True, timeout=15)
    if code == 0:
        _run(["icacls", str(WINDOWS_HOSTS), "/inheritance:r"], check=True, timeout=15)


def _atomic_write_hosts(content: str) -> None:
    """Write hosts robustly. Tries three strategies in order, each more
    forgiving of file locks held by other processes (Chrome routinely keeps
    a read handle on hosts open):

      1) write to temp + os.replace — fast atomic swap when nothing holds
         the destination with FILE_SHARE_DELETE=0.
      2) MoveFileEx with MOVEFILE_REPLACE_EXISTING — same as above but
         goes through a different Win32 codepath that handles some lock
         scenarios os.replace fails on.
      3) in-place truncate-and-write — works even when another process
         holds a read handle (FILE_SHARE_READ), at the cost of being
         non-atomic. Used only as a last resort because a crash mid-write
         leaves a partial hosts file.

    Previous version stopped at (1), which made apply_hosts_block fail
    three times in a row whenever Chrome was open (very common case) —
    each failure cascaded into the watchdog hammering the file in a loop
    and degraded the whole DNS pipeline for ~3 minutes."""
    temp = WINDOWS_HOSTS.with_name(WINDOWS_HOSTS.name + ".novablock.tmp")
    temp.write_text(content, encoding="utf-8", errors="surrogateescape", newline="")

    # Strategy 1: os.replace (preferred — atomic)
    try:
        os.replace(str(temp), str(WINDOWS_HOSTS))
        return
    except PermissionError as e_replace:
        pass

    # Strategy 2: MoveFileEx with MOVEFILE_REPLACE_EXISTING + WRITE_THROUGH
    try:
        import ctypes
        MOVEFILE_REPLACE_EXISTING = 0x1
        MOVEFILE_WRITE_THROUGH    = 0x8
        ok = ctypes.windll.kernel32.MoveFileExW(
            str(temp), str(WINDOWS_HOSTS),
            MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH,
        )
        if ok:
            return
    except Exception:
        pass

    # Strategy 3: in-place truncate + write (non-atomic, but works under
    # FILE_SHARE_READ locks held by Chrome / Edge / Firefox).
    with open(WINDOWS_HOSTS, "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
        f.write(content)
    try:
        os.unlink(temp)
    except OSError:
        pass


def _read_hosts_safe() -> str:
    """Reuse the backup only when the live file is missing."""
    try:
        return _read_hosts_text(WINDOWS_HOSTS)
    except FileNotFoundError:
        if HOSTS_BACKUP.exists():
            return _read_hosts_text(HOSTS_BACKUP)
    # Last resort: minimal default that Windows ships with
    return (
        "# Copyright (c) 1993-2009 Microsoft Corp.\n"
        "# (Restored by NovaBlock — original hosts was missing.)\n"
        "127.0.0.1 localhost\n"
        "::1 localhost\n"
    )


def apply_hosts_block() -> int:
    """Apply the local block while holding the cross-process hosts lock."""
    with single_instance.hosts_write_lock() as owner:
        if not owner.acquired:
            log.warning("Could not lock hosts for repair")
            return 0
        return _apply_hosts_block_locked()


def _apply_hosts_block_locked() -> int:
    domains = sorted(set(FALLBACK_DOMAINS + EXTRA_DOMAINS) - DOMAIN_WHITELIST)

    last_err: Exception | None = None
    for attempt in (1, 2, 3):
        try:
            if attempt > 1 and WINDOWS_HOSTS.exists():
                unlock_hosts_acl()
            existing = _read_hosts_safe()
            before, _, after = _hosts_parts(existing)
            newline = "\r\n" if "\r\n" in existing else "\n"
            original = before + after
            if before and not before.endswith("\n"):
                before += newline
            new_content = before + _build_block(domains).replace("\n", newline) + after
            # Skip the write + flushdns entirely if nothing actually changed.
            # `ipconfig /flushdns` is expensive (5–10s on a saturated DNS
            # Client service) and forces every browser tab to re-resolve
            # every hostname, which is what made apply_hosts_block at
            # startup feel like a 3-minute outage. With this guard, the
            # watchdog tick on a healthy install is a no-op read.
            if WINDOWS_HOSTS.exists() and existing == new_content:
                log.debug("hosts block already up-to-date — skip write+flush")
                return len(domains)
            backup_hosts(original)
            _atomic_write_hosts(new_content)
            lock_hosts_acl()
            _run(["ipconfig", "/flushdns"], timeout=10)
            log.info("Applied hosts block: %d domains (attempt %d)",
                     len(domains), attempt)
            return len(domains)
        except ValueError as e:
            log.error("Could not repair hosts: %s", e)
            return 0
        except OSError as e:
            last_err = e
            log.warning("hosts write OSError (attempt %d): %s", attempt, e)
            time.sleep(1.5)
    log.error("Failed to apply hosts block after 3 attempts: %s", last_err)
    return 0


def migrate_legacy_hosts() -> bool:
    """Replace the old generated block and discard its downloaded cache."""
    from . import config

    with single_instance.hosts_write_lock() as owner:
        if not owner.acquired or config.is_temp_unlocked():
            return False
        try:
            try:
                content = _read_hosts_text(WINDOWS_HOSTS)
            except PermissionError:
                unlock_hosts_acl()
                content = _read_hosts_text(WINDOWS_HOSTS)
            _, managed, _ = _hosts_parts(content)
            if managed and COMPACT_HOSTS_MARKER not in managed.splitlines():
                if not _apply_hosts_block_locked():
                    return False
            BLOCKLIST_CACHE.unlink(missing_ok=True)
            return True
        except (OSError, ValueError) as e:
            log.warning("Could not migrate legacy hosts: %s", e)
            return False


def remove_hosts_block() -> None:
    with single_instance.hosts_write_lock() as owner:
        if not owner.acquired or not WINDOWS_HOSTS.exists():
            return
        unlock_hosts_acl()
        before, managed, after = _hosts_parts(_read_hosts_text(WINDOWS_HOSTS))
        if managed:
            _atomic_write_hosts(before + after)
            _run(["ipconfig", "/flushdns"], timeout=10)


def hosts_block_present() -> bool:
    """Check if the NovaBlock marker is in the hosts file. Optimised: reads
    only the last 4KB instead of the full ~2.5MB file (the END marker is at
    the very end, so finding it there proves the block is in place).

    IMPORTANT — "unreadable" is NOT "absent". lock_hosts_acl() can leave the
    file readable by SYSTEM only (its Administrators/Users grants are no-ops
    on a non-English Windows, where those built-in groups have localised
    names). The elevated main app then gets PermissionError here. Returning
    False in that case made the watchdog conclude the block had been removed
    on EVERY tick, firing a full apply_full_block() — a 2MB hosts rewrite
    plus browser policies plus firewall — every 30 seconds. That starved the
    Windows DNS client (Dnscache) and made boot-time name resolution take
    minutes. Only a successful read that lacks the marker proves the block
    is really gone."""
    if not WINDOWS_HOSTS.exists():
        return False
    try:
        size = WINDOWS_HOSTS.stat().st_size
        with open(WINDOWS_HOSTS, "rb") as f:
            f.seek(max(0, size - 4096))
            tail = f.read().decode("utf-8", errors="ignore")
        if BLOCK_MARKER_END in tail:
            return True
        _, managed, _ = _hosts_parts(_read_hosts_text(WINDOWS_HOSTS))
        return bool(managed)
    except (PermissionError, OSError) as e:
        # Cannot verify. Assume intact: re-applying blindly here is far more
        # damaging (rewrite storm) than skipping one verification round.
        log.debug("hosts_block_present: unreadable (%s) — assuming intact", e)
        return True
    except ValueError as e:
        log.warning("hosts_block_present: %s", e)
        return True


def list_active_interfaces() -> list[str]:
    code, out, _ = _run(
        ["powershell", "-NoProfile", "-Command",
         "Get-NetAdapter | Where-Object {$_.Status -eq 'Up'} | Select-Object -ExpandProperty Name"],
        timeout=15,
    )
    if code != 0:
        return []
    return [ln.strip() for ln in out.splitlines() if ln.strip()]


def set_family_dns() -> int:
    """Force a reachable family-safe DNS on BOTH IPv4 and IPv6 stacks of each
    active interface. Tries Cloudflare Family first, then verified family-only
    CleanBrowsing and OpenDNS endpoints.

    Critical: if `netsh set dns` times out (the Windows DNS Client service is
    saturated — happens during heavy network load like OBS streaming), we
    abort immediately without touching the rest. A timeout mid-way leaves
    the interface with NO DNS configured (old removed, new not applied),
    which kills all internet for the user. Better to keep whatever DNS is
    currently active and retry on the next tick.

    Never leaves the user's DHCP DNS in place — that would defeat the family
    filter. If absolutely nothing is reachable, sets Cloudflare anyway and
    relies on the hosts file block alone until the network recovers."""
    name, v4p, v4s, v6p, v6s = choose_family_dns()
    n = 0
    for iface in list_active_interfaces():
        code_v4, _, err_v4 = _run(
            ["netsh", "interface", "ipv4", "set", "dns",
             f"name={iface}", "static", v4p, "primary"],
            timeout=20,
        )
        if err_v4 == "timeout":
            # DNS Client service saturated. Don't touch the rest — that would
            # leave us with no DNS at all. Retry next tick.
            log.warning("netsh ipv4 set dns timed out on %s — aborting DNS set this tick", iface)
            return 0
        if code_v4 == 0 and v4s:
            _run(
                ["netsh", "interface", "ipv4", "add", "dns",
                 f"name={iface}", v4s, "index=2"],
                timeout=20,
            )
        # IPv6 — only set if the chosen provider offers it AND v4 already
        # succeeded (we don't want to half-configure during saturation).
        code_v6 = -1
        if v6p and code_v4 == 0:
            code_v6, _, err_v6 = _run(
                ["netsh", "interface", "ipv6", "set", "dns",
                 f"name={iface}", "static", v6p, "primary"],
                timeout=20,
            )
            if err_v6 == "timeout":
                log.warning("netsh ipv6 set dns timed out on %s — v6 left as-is", iface)
            elif code_v6 == 0 and v6s:
                _run(
                    ["netsh", "interface", "ipv6", "add", "dns",
                     f"name={iface}", v6s, "index=2"],
                    timeout=20,
                )
        if code_v4 == 0 or code_v6 == 0:
            n += 1
    if n:
        # Only flush after a real change — `ipconfig /flushdns` itself can
        # take >10s when the DNS Client service is saturated, and flushing
        # during saturation makes resolution worse.
        _run(["ipconfig", "/flushdns"], timeout=10)
        log.info("Set %s DNS (v4+v6) on %d interface(s)", name, n)
    return n


def reset_dns() -> int:
    n = 0
    for iface in list_active_interfaces():
        code_v4, _, _ = _run(
            ["netsh", "interface", "ipv4", "set", "dns", f"name={iface}", "dhcp"],
            timeout=15,
        )
        _run(
            ["netsh", "interface", "ipv6", "set", "dns", f"name={iface}", "dhcp"],
            timeout=15,
        )
        if code_v4 == 0:
            n += 1
    if n:
        _run(["ipconfig", "/flushdns"], timeout=10)
    return n


def _active_dns_rows() -> list[dict] | None:
    """Read effective DNS servers for every connected adapter, not stale NICs."""
    script = (
        "$rows=foreach($a in @(Get-NetAdapter | Where-Object Status -eq Up)){"
        "$dns=@(Get-DnsClientServerAddress -InterfaceIndex $a.ifIndex);"
        "$v4=@($dns | Where-Object AddressFamily -eq 2 | ForEach-Object {$_.ServerAddresses});"
        "$v6=@($dns | Where-Object AddressFamily -eq 23 | ForEach-Object {$_.ServerAddresses});"
        "$binding=Get-NetAdapterBinding -Name $a.Name -ComponentID ms_tcpip6 -ErrorAction SilentlyContinue;"
        "[pscustomobject]@{name=$a.Name;v4=$v4;v6=$v6;"
        "v6Enabled=if($binding){[bool]$binding.Enabled}else{$true}}};"
        "ConvertTo-Json -InputObject @($rows) -Depth 4 -Compress"
    )
    code, output, error = _run(["powershell", "-NoProfile", "-Command", script], timeout=15)
    if code != 0:
        log.warning("Could not verify active DNS adapters: %s", error.strip())
        return None
    try:
        rows = json.loads(output)
        return rows if isinstance(rows, list) else [rows]
    except (ValueError, TypeError):
        log.warning("Could not parse active DNS adapter state")
        return None


def dns_is_locked() -> bool | None:
    """Require family-only DNS on every active adapter and enabled IP stack.

    None means the probe failed or no adapter is active; callers retry later
    without rewriting DNS based on an unknown state.
    """
    rows = _active_dns_rows()
    if not rows:
        return None
    family_v4 = {ip for _name, v4p, v4s, _v6p, _v6s in DNS_FALLBACKS
                 for ip in (v4p, v4s) if ip}
    family_v6 = {ip.lower() for _name, _v4p, _v4s, v6p, v6s in DNS_FALLBACKS
                 for ip in (v6p, v6s) if ip}
    for row in rows:
        v4 = [str(ip).strip() for ip in row.get("v4", []) if ip]
        v6 = [str(ip).strip().lower() for ip in row.get("v6", []) if ip]
        if not v4 or any(ip not in family_v4 for ip in v4):
            log.warning("Active adapter %s has non-family IPv4 DNS", row.get("name"))
            return False
        if row.get("v6Enabled", True) and (
            not v6 or any(ip not in family_v6 for ip in v6)
        ):
            log.warning("Active adapter %s has non-family IPv6 DNS", row.get("name"))
            return False
    return True


def apply_full_block(kill_browsers: bool = True) -> dict:
    if not is_admin():
        log.warning("apply_full_block called without admin")
        return {"hosts": 0, "dns": 0, "admin": False}
    from . import browser_policies, firewall, browser_kill, config
    n_hosts = apply_hosts_block()
    # Only touch DNS if it's actually not locked. Re-applying when it's already
    # correct wastes time and (worse) risks leaving the interface mid-config
    # if `netsh` times out under load (OBS streaming, heavy disk I/O, etc.).
    dns_state = dns_is_locked()
    if dns_state is True:
        n_dns = 0
        log.debug("DNS already locked — skipping set_family_dns")
    elif dns_state is False:
        n_dns = set_family_dns()
    else:
        n_dns = 0
        log.warning("DNS state unknown — leaving adapters unchanged until next check")
    pol = browser_policies.apply_all_browser_policies()
    n_fw = firewall.block_doh_endpoints()
    n_killed = browser_kill.kill_all_browsers() if kill_browsers else 0
    return {"hosts": n_hosts, "dns": n_dns, "policies": pol,
            "firewall": n_fw, "browsers_killed": n_killed,
            "custom": len(config.get_custom_domains()), "admin": True}


def remove_full_block() -> None:
    if not is_admin():
        log.warning("remove_full_block called without admin")
        return
    from . import browser_policies, firewall
    remove_hosts_block()
    reset_dns()
    browser_policies.remove_all_browser_policies()
    firewall.unblock_doh_endpoints()
