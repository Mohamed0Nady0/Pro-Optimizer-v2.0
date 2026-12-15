"""
Windows 10 Pro Optimizer  -  Universal Edition
Professional build with built-in auto-update.
"""
import os
import re
import sys
import json
import time
import glob
import queue
import shutil
import hashlib
import logging
import winreg
import ctypes
from ctypes import wintypes
import threading
import subprocess
import urllib.parse
import urllib.request
from logging.handlers import RotatingFileHandler
from collections import deque
import tkinter as tk
from tkinter import messagebox, filedialog
import psutil
import customtkinter as ctk
from PIL import Image, ImageDraw, ImageTk
import pystray

# ==============================================================================
# Configuration, Universal Paths & Constants
# ==============================================================================
APP_NAME = "Windows 10 Pro Optimizer"
APP_VERSION = "2.0.3"  # <- bump this on every release (see publish_update.py)

# Auto-update source. Leave empty and set it from Settings, or hard-code your version.json link here
# so every copy of the program knows where to look.
DEFAULT_UPDATE_MANIFEST_URL = "https://raw.githubusercontent.com/Mohamed0Nady0/Pro-Optimizer-v2.0/main/version.json"
UPDATE_CHECK_INTERVAL_HOURS = 3
MAX_UPDATE_BYTES = 300 * 1024 * 1024

SYSTEM_DRIVE = os.environ.get("SystemDrive", "C:").rstrip("\\") + "\\"
SYSTEM_ROOT = os.environ.get("SystemRoot", os.path.join(SYSTEM_DRIVE, "Windows"))

CONFIG_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "Win10ProOptimizer")
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")

REG_RUN_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
REG_DISABLED_BASE = r"Software\Win10ProOptimizer\DisabledStartup"
REG_AUTOSTART_NAME = "Win10ProOptimizer"
TASK_NAME = "Win10ProOptimizer"
MUTEX_NAME = "Local\\Win10ProOptimizer_SingleInstance"
LOG_FILE = os.path.join(CONFIG_DIR, "optimizer.log")
UPDATES_DIR = os.path.join(CONFIG_DIR, "updates")
UPDATE_FAIL_FLAG = os.path.join(UPDATES_DIR, "update_failed.flag")


class C:
    """Design tokens - one place to restyle the whole app."""
    BG = "#0b1020"
    SIDEBAR = "#0a0f1c"
    PANEL = "#161b26"
    ROW = "#1e293b"
    ROW_H = "#334155"
    DEEP = "#0f172a"
    NAV_ACTIVE = "#13233b"
    BANNER = "#0c4a6e"
    ACCENT = "#38bdf8"
    TEXT = "#e2e8f0"
    TEXT2 = "#cbd5e1"
    MUTED = "#94a3b8"
    OK = "#86efac"
    WARN = "#fdba74"
    ERR = "#fca5a5"
    PRIMARY = "#0284c7"
    PRIMARY_H = "#0369a1"
    GOOD = "#16a34a"
    GOOD_H = "#15803d"
    DANGER = "#dc2626"
    DANGER_H = "#b91c1c"
    BTN2 = "#334155"
    BTN2_H = "#475569"

POWER_HIGH_PERF = "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c"
POWER_BALANCED = "381b4222-f694-41f0-9685-ff5bb260df2e"

DEFAULT_GAME_PROCESSES = [
    "Albion-Online.exe",
    "AndroidEmulatorEn.exe",
    "AndroidEmulatorEx.exe",
    "aow_exe.exe",
]

PROTECTED_PROCESSES = {
    "system",
    "system idle process",
    "registry",
    "smss.exe",
    "csrss.exe",
    "wininit.exe",
    "services.exe",
    "lsass.exe",
    "lsm.exe",
    "svchost.exe",
    "winlogon.exe",
    "explorer.exe",
    "dwm.exe",
    "fontdrvhost.exe",
    "memory compression",
    "audiodg.exe",
    "sihost.exe",
    "taskhostw.exe",
    "ctfmon.exe",
    "securityhealthservice.exe",
    "msmpeng.exe",
}

# Win32 API setup (64-bit safe)
psapi = ctypes.WinDLL("psapi.dll", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32.dll", use_last_error=True)
shell32 = ctypes.WinDLL("shell32.dll", use_last_error=True)

PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_SET_QUOTA = 0x0100

kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE

kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL

psapi.EmptyWorkingSet.argtypes = [wintypes.HANDLE]
psapi.EmptyWorkingSet.restype = wintypes.BOOL


# ==============================================================================
# Privilege & System Helpers
# ==============================================================================
def is_admin() -> bool:
    try:
        return bool(shell32.IsUserAnAdmin())
    except Exception:
        return False


def run_as_admin() -> None:
    """Attempt UAC elevation on startup; gracefully fall back to Standard Mode if declined."""
    if is_admin():
        return
    try:
        if getattr(sys, "frozen", False):
            executable = sys.executable
            params = " ".join(f'"{arg}"' for arg in sys.argv[1:])
        else:
            executable = sys.executable
            script = os.path.abspath(sys.argv[0])
            extra_args = " ".join(f'"{arg}"' for arg in sys.argv[1:])
            params = f'"{script}" {extra_args}'.strip()

        ret = shell32.ShellExecuteW(None, "runas", executable, params, None, 1)
        if int(ret) > 32:
            sys.exit(0)
    except Exception:
        pass


def run_cmd(cmd, shell: bool = False, timeout: int = 25) -> tuple[int, str, str]:
    """Execute a system command silently without flashing a console window."""
    try:
        result = subprocess.run(
            cmd,
            shell=shell,
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        return result.returncode, (result.stdout or "").strip(), (result.stderr or "").strip()
    except Exception as e:
        return -1, "", str(e)


def format_bytes(num_bytes: float) -> str:
    value = float(max(0.0, num_bytes))
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if value < 1024.0:
            return f"{value:.2f} {unit}"
        value /= 1024.0
    return f"{value:.2f} PB"


def empty_all_working_sets() -> int:
    """Reclaim unused working set memory across accessible processes."""
    cleaned = 0
    for proc in psutil.process_iter(["pid"]):
        pid = proc.info.get("pid")
        if not pid or pid <= 4:
            continue
        handle = None
        try:
            handle = kernel32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_SET_QUOTA, False, int(pid))
            if handle and psapi.EmptyWorkingSet(handle):
                cleaned += 1
        except Exception:
            pass
        finally:
            if handle:
                try:
                    kernel32.CloseHandle(handle)
                except Exception:
                    pass
    return cleaned


def fetch_hardware_specs() -> dict:
    """Query static hardware details (Motherboard, BIOS, CPU, RAM Sticks & Speed, GPU, Disk SMART) via PowerShell/CIM."""
    specs = {
        "cpu_name": "Detecting...",
        "board": "Unknown",
        "bios": "Unknown",
        "ram_speed": "",
        "ram_details": "",
        "ram_count": 0,
        "gpu_name": "Integrated / Standard Display",
        "disks_smart": [],
    }
    ps_script = r"""
    $ErrorActionPreference = 'SilentlyContinue'
    $cpu = Get-CimInstance Win32_Processor | Select-Object -First 1 Name, MaxClockSpeed
    $bb = Get-CimInstance Win32_BaseBoard | Select-Object -First 1 Manufacturer, Product
    $bios = Get-CimInstance Win32_BIOS | Select-Object -First 1 SMBIOSBIOSVersion, ReleaseDate
    $rams = @(Get-CimInstance Win32_PhysicalMemory | Select-Object Capacity, Speed, ConfiguredClockSpeed)
    $gpu = Get-CimInstance Win32_VideoController | Select-Object -First 1 Name, AdapterRAM
    $disks = Get-PhysicalDisk | Select-Object FriendlyName, MediaType, HealthStatus, Size
    $obj = [PSCustomObject]@{
        cpu_name = if ($cpu.Name) { $cpu.Name.Trim() } else { "Unknown CPU" }
        cpu_max_mhz = $cpu.MaxClockSpeed
        board = if ($bb) { "$($bb.Manufacturer) $($bb.Product)".Trim() } else { "Unknown" }
        bios_ver = if ($bios.SMBIOSBIOSVersion) { $bios.SMBIOSBIOSVersion.Trim() } else { "Unknown" }
        bios_date = if ($bios.ReleaseDate) { $bios.ReleaseDate.ToString("yyyy-MM-dd") } else { "" }
        rams = @($rams | ForEach-Object {
            $spd = if ($_.ConfiguredClockSpeed) { $_.ConfiguredClockSpeed } else { $_.Speed }
            [PSCustomObject]@{
                cap = $_.Capacity
                speed = $spd
            }
        })
        gpu_name = if ($gpu.Name) { $gpu.Name.Trim() } else { "Standard GPU" }
        disks = @($disks | ForEach-Object {
            [PSCustomObject]@{
                name = $_.FriendlyName
                media = "$($_.MediaType)"
                health = "$($_.HealthStatus)"
                size = $_.Size
            }
        })
    }
    $obj | ConvertTo-Json -Compress -Depth 3
    """
    rc, out, _ = run_cmd(["powershell", "-NoProfile", "-Command", ps_script], timeout=18)
    if rc == 0 and out:
        try:
            data = json.loads(out)
            specs["cpu_name"] = data.get("cpu_name") or "Unknown CPU"
            specs["board"] = data.get("board") or "Unknown"
            b_ver = data.get("bios_ver") or "Unknown"
            b_date = data.get("bios_date") or ""
            specs["bios"] = f"{b_ver} ({b_date})" if b_date else b_ver

            raw_rams = data.get("rams") or []
            if isinstance(raw_rams, dict):
                raw_rams = [raw_rams]
            specs["ram_count"] = len(raw_rams)
            if raw_rams:
                stick_strs = []
                speeds = []
                for r in raw_rams:
                    cap_gb = round((r.get("cap") or 0) / (1024**3))
                    spd = r.get("speed") or 0
                    if spd:
                        speeds.append(spd)
                        stick_strs.append(f"{cap_gb}GB@{spd}MHz")
                    else:
                        stick_strs.append(f"{cap_gb}GB")
                unique_speeds = sorted(list(set(speeds)))
                specs["ram_speed"] = "/".join(f"{s} MHz" for s in unique_speeds) if unique_speeds else ""
                specs["ram_details"] = " + ".join(stick_strs)

            specs["gpu_name"] = data.get("gpu_name") or "Standard GPU"
            raw_disks = data.get("disks") or []
            if isinstance(raw_disks, dict):
                raw_disks = [raw_disks]
            specs["disks_smart"] = raw_disks
        except Exception:
            pass
    return specs


# ==============================================================================
# Logging, Single-Instance, Power & GPU Helpers
# ==============================================================================
log = logging.getLogger("Win10ProOptimizer")
_GUID_RE = re.compile(r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})")


def setup_logging() -> None:
    """Rotating log file in %APPDATA%\\Win10ProOptimizer + global exception hooks."""
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        handler = RotatingFileHandler(LOG_FILE, maxBytes=512 * 1024, backupCount=2, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(threadName)s: %(message)s"))
        log.setLevel(logging.INFO)
        log.addHandler(handler)
    except Exception:
        pass

    def _excepthook(exc_type, exc, tb):
        log.critical("Unhandled exception", exc_info=(exc_type, exc, tb))

    sys.excepthook = _excepthook
    try:
        threading.excepthook = lambda a: log.critical(
            "Thread exception in %s", getattr(a.thread, "name", "?"),
            exc_info=(a.exc_type, a.exc_value, a.exc_traceback),
        )
    except Exception:
        pass


_instance_mutex = None


def acquire_single_instance() -> bool:
    """Return False if another copy of the app is already running in this session."""
    global _instance_mutex
    try:
        kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        _instance_mutex = kernel32.CreateMutexW(None, False, MUTEX_NAME)
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            return False
    except Exception:
        pass
    return True


def message_box(title: str, text: str) -> None:
    try:
        ctypes.windll.user32.MessageBoxW(None, text, title, 0x40)
    except Exception:
        pass


def get_active_power_scheme() -> str:
    _, out, _ = run_cmd(["powercfg", "/getactivescheme"])
    m = _GUID_RE.search(out or "")
    return m.group(1).lower() if m else ""


_high_plan_alt = ""  # GUID of a duplicated High-Performance plan (for PCs where it is hidden)


def activate_power_plan(guid: str) -> tuple[bool, str]:
    """Activate a power plan. If High Performance is missing, duplicate it once and use the copy."""
    global _high_plan_alt
    guid = guid.lower()
    target = _high_plan_alt if (guid == POWER_HIGH_PERF and _high_plan_alt) else guid
    rc, _, err = run_cmd(["powercfg", "/setactive", target])
    if rc == 0:
        return True, ""
    if guid == POWER_HIGH_PERF:
        rc2, out, err2 = run_cmd(["powercfg", "-duplicatescheme", POWER_HIGH_PERF])
        m = _GUID_RE.search(out or "")
        if rc2 == 0 and m:
            _high_plan_alt = m.group(1).lower()
            rc3, _, err3 = run_cmd(["powercfg", "/setactive", _high_plan_alt])
            return (rc3 == 0), (err3 if rc3 != 0 else "")
        return False, err2 or err
    return False, err


def read_nvidia_gpu_usage():
    """Real GPU utilisation via nvidia-smi when available; None otherwise."""
    rc, out, _ = run_cmd(
        ["nvidia-smi", "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"], timeout=3
    )
    if rc == 0 and out:
        try:
            return max(0.0, min(100.0, float(out.splitlines()[0].strip())))
        except ValueError:
            return None
    return None


# ------------------------------------------------------------------------------
# Auto-start: Scheduled Task (no UAC prompt at logon) with Run-key fallback
# ------------------------------------------------------------------------------
def _ps_quote(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def _remove_run_key() -> None:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_RUN_PATH, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, REG_AUTOSTART_NAME)
    except Exception:
        pass


def autostart_is_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_RUN_PATH, 0, winreg.KEY_READ) as key:
            winreg.QueryValueEx(key, REG_AUTOSTART_NAME)
            return True
    except Exception:
        pass
    rc, _, _ = run_cmd(["schtasks", "/Query", "/TN", TASK_NAME], timeout=8)
    return rc == 0


def autostart_set(enable: bool, exe: str, args: str) -> tuple[bool, str]:
    if not enable:
        run_cmd(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"], timeout=10)
        _remove_run_key()
        return True, ""

    err = ""
    if is_admin():
        ps = (
            "$ErrorActionPreference='Stop'; "
            "$u=[Security.Principal.WindowsIdentity]::GetCurrent().Name; "
            f"$a=New-ScheduledTaskAction -Execute {_ps_quote(exe)} -Argument {_ps_quote(args)}; "
            "$t=New-ScheduledTaskTrigger -AtLogOn -User $u; $t.Delay='PT20S'; "
            "$p=New-ScheduledTaskPrincipal -UserId $u -RunLevel Highest -LogonType Interactive; "
            "$s=New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries "
            "-ExecutionTimeLimit ([TimeSpan]::Zero); "
            f"Register-ScheduledTask -TaskName {_ps_quote(TASK_NAME)} -Action $a -Trigger $t "
            "-Principal $p -Settings $s -Force | Out-Null"
        )
        rc, _, e = run_cmd(["powershell", "-NoProfile", "-Command", ps], timeout=40)
        if rc == 0:
            _remove_run_key()
            return True, ""
        err = e
    try:  # fallback: classic HKCU Run key
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, REG_RUN_PATH) as key:
            winreg.SetValueEx(key, REG_AUTOSTART_NAME, 0, winreg.REG_SZ, f'"{exe}" {args}')
        return True, err
    except Exception as e:
        return False, str(e)


# ==============================================================================
# Auto-Updater Engine (GUI-independent)
# ------------------------------------------------------------------------------
# The app reads a small "version.json" manifest. If its version is newer, the new
# file is downloaded, SHA-256 verified, syntax-checked, staged, and then swapped in
# by a tiny helper .bat after the app exits (so Windows file-locking is no problem).
# ==============================================================================
class UpdateError(Exception):
    pass


def parse_version(v) -> tuple:
    nums = [int(n) for n in re.findall(r"\d+", str(v))][:4]
    return tuple(nums + [0] * (4 - len(nums)))


def is_newer(remote, local=APP_VERSION) -> bool:
    return parse_version(remote) > parse_version(local)


def _is_url(src: str) -> bool:
    return re.match(r"^[a-zA-Z][a-zA-Z0-9+.\-]*://", src or "") is not None


def _silent_remove(path: str) -> None:
    try:
        os.remove(path)
    except Exception:
        pass


def _open_update_source(src: str, timeout: float = 20.0):
    """Open an update source: HTTPS URL, file:// URL, or a local / network path."""
    src = (src or "").strip().strip('"')
    if not src:
        raise UpdateError("Update source is empty.")
    if _is_url(src):
        parsed = urllib.parse.urlparse(src)
        scheme = parsed.scheme.lower()
        if scheme == "file":
            return open(urllib.request.url2pathname(parsed.path), "rb")
        if scheme != "https":
            raise UpdateError("Only HTTPS (or local file) update sources are allowed.")
        req = urllib.request.Request(
            src, headers={"User-Agent": f"{REG_AUTOSTART_NAME}/{APP_VERSION}", "Cache-Control": "no-cache"}
        )
        return urllib.request.urlopen(req, timeout=timeout)
    return open(src, "rb")


def fetch_manifest(src: str) -> dict:
    src = (src or "").strip().strip('"')
    fetch_src = src
    if src.lower().startswith("https://"):  # cache-buster so CDNs return the newest manifest
        fetch_src = f"{src}{'&' if '?' in src else '?'}cb={int(time.time())}"
    try:
        with _open_update_source(fetch_src) as r:
            raw = r.read(1024 * 1024 + 1)
    except UpdateError:
        raise
    except Exception as e:
        raise UpdateError(f"Cannot reach update source: {e}") from e
    if len(raw) > 1024 * 1024:
        raise UpdateError("Manifest is too large.")
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except Exception as e:
        raise UpdateError(f"Invalid manifest JSON: {e}") from e
    if not isinstance(data, dict) or not str(data.get("version", "")).strip():
        raise UpdateError("Manifest has no 'version' field.")
    return data


def resolve_asset(manifest: dict, manifest_src: str) -> tuple[str, str]:
    kind = "exe" if getattr(sys, "frozen", False) else "py"
    asset = str(manifest.get(f"{kind}_url") or "").strip()
    sha = str(manifest.get(f"{kind}_sha256") or "").strip().lower()
    if not asset:
        raise UpdateError(f"Manifest has no '{kind}_url'.")
    if not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise UpdateError(f"Manifest has no valid '{kind}_sha256'.")
    if not _is_url(asset) and not os.path.isabs(asset):
        manifest_src = manifest_src.strip().strip('"')
        if _is_url(manifest_src):
            asset = urllib.parse.urljoin(manifest_src, asset)
        else:
            asset = os.path.join(os.path.dirname(os.path.abspath(manifest_src)), asset)
    return asset, sha


def download_update(src, dest, sha256, expected_version="", progress=None, cancel=None) -> str:
    """Download -> verify SHA-256 -> sanity-check -> atomically move into place."""
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    part = dest + ".part"
    digest = hashlib.sha256()
    done = 0
    try:
        with _open_update_source(src, timeout=30) as r, open(part, "wb") as f:
            total = 0
            try:
                if hasattr(r, "headers"):
                    total = int(r.headers.get("Content-Length") or 0)
                else:
                    total = os.fstat(r.fileno()).st_size
            except Exception:
                total = 0
            while True:
                if cancel is not None and cancel.is_set():
                    raise UpdateError("Download cancelled.")
                chunk = r.read(65536)
                if not chunk:
                    break
                f.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                if done > MAX_UPDATE_BYTES:
                    raise UpdateError("Update file is unexpectedly large.")
                if progress and total:
                    progress(min(1.0, done / total))
    except UpdateError:
        _silent_remove(part)
        raise
    except Exception as e:
        _silent_remove(part)
        raise UpdateError(f"Download failed: {e}") from e

    if digest.hexdigest().lower() != sha256.lower():
        _silent_remove(part)
        raise UpdateError("Checksum mismatch - the download was rejected.")

    try:  # sanity checks so a broken upload can never replace a working install
        with open(part, "rb") as f:
            blob = f.read()
        if getattr(sys, "frozen", False):
            if blob[:2] != b"MZ":
                raise UpdateError("Downloaded file is not a valid Windows executable.")
        else:
            code = blob.decode("utf-8-sig")
            compile(code, os.path.basename(dest), "exec")
            m = re.search(r"^APP_VERSION\s*=\s*[\"']([^\"']+)[\"']", code, re.M)
            if m and expected_version and parse_version(m.group(1)) != parse_version(expected_version):
                raise UpdateError(
                    f"Version mismatch: manifest says {expected_version} but the file contains {m.group(1)}."
                )
    except UpdateError:
        _silent_remove(part)
        raise
    except Exception as e:
        _silent_remove(part)
        raise UpdateError(f"Downloaded file failed validation: {e}") from e

    os.replace(part, dest)
    return dest


def get_install_target() -> str:
    return sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__)


def _bat_escape(s: str) -> str:
    return s.replace("%", "%%")


def launch_apply_script(staged_path: str, relaunch: bool, extra_args=()) -> None:
    """Spawn a detached helper that waits for this process to exit, swaps the file, and relaunches."""
    dst = get_install_target()
    bak = dst + ".bak"
    work_dir = os.path.dirname(dst)
    os.makedirs(UPDATES_DIR, exist_ok=True)
    bat_path = os.path.join(UPDATES_DIR, f"apply_update_{int(time.time())}.bat")
    args = " ".join(extra_args)

    if relaunch:
        if getattr(sys, "frozen", False):
            launch = f'start "" "{dst}" {args}'
        else:
            exe = sys.executable
            pyw = os.path.join(os.path.dirname(exe), "pythonw.exe")
            if os.path.exists(pyw):
                exe = pyw
            launch = f'start "" "{exe}" "{dst}" {args}'
    else:
        launch = "rem (no relaunch)"

    lines = [
        "@echo off",
        "chcp 65001 >nul",
        f'set "PID={os.getpid()}"',
        f'set "SRC={_bat_escape(staged_path)}"',
        f'set "DST={_bat_escape(dst)}"',
        f'set "BAK={_bat_escape(bak)}"',
        "set TRIES=0",
        ":wait",
        'tasklist /FI "PID eq %PID%" 2>nul | find " %PID% " >nul',
        "if errorlevel 1 goto replace",
        "set /a TRIES+=1",
        "if %TRIES% GEQ 90 goto replace",
        "ping -n 2 127.0.0.1 >nul",
        "goto wait",
        ":replace",
        "set TRIES=0",
        ":retry",
        'copy /y "%DST%" "%BAK%" >nul 2>&1',
        'move /y "%SRC%" "%DST%" >nul 2>&1',
        "if not errorlevel 1 goto launch",
        "set /a TRIES+=1",
        "if %TRIES% GEQ 30 goto fail",
        "ping -n 2 127.0.0.1 >nul",
        "goto retry",
        ":fail",
        f'echo failed>"{_bat_escape(UPDATE_FAIL_FLAG)}"',
        ":launch",
        f'cd /d "{_bat_escape(work_dir)}"',
        _bat_escape(launch),
        '(goto) 2>nul & del "%~f0"',
    ]
    with open(bat_path, "w", encoding="utf-8", newline="") as f:
        f.write("\r\n".join(lines) + "\r\n")

    subprocess.Popen(
        ["cmd.exe", "/c", bat_path],
        creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )


def cleanup_updates_dir() -> None:
    """Remove stale partial / staged downloads (never touches a running helper .bat)."""
    try:
        now = time.time()
        for name in os.listdir(UPDATES_DIR):
            if name.endswith(".part") or name.startswith("staged_"):
                p = os.path.join(UPDATES_DIR, name)
                if now - os.path.getmtime(p) > 600:
                    _silent_remove(p)
    except Exception:
        pass


# ==============================================================================
# Bilingual Translations Dictionary (Native Unicode AR / EN)
# ==============================================================================
TRANSLATIONS = {
    "en": {
        "app_title": "🛡️ Windows 10 Pro Optimizer — Universal Edition",
        "header_title": "🛡️ Windows 10 Pro Optimizer",
        "header_sub": "⚡ Task Manager Performance Monitor, Hardware Specs & System Control Suite",
        "badge_admin": "🛡️ Admin Mode",
        "badge_standard": "⚠️ Standard Mode",
        "lang_btn": "🌐 العربية",
        "switch_autostart": "🚀 Start with Windows (Minimized)",
        "switch_autoclean": "🤖 Auto-Clean Background (RAM >85% / 24h)",
        "game_badge_off": "🎮 Game Mode: Idle",
        "game_badge_on": "🔥 Game Mode: ACTIVE",
        # Tabs
        "tab_dashboard": "📊 Performance & Specs",
        "tab_cleaner": "🧹 Cleaner",
        "tab_ram": "⚡ RAM Booster",
        "tab_startup": "🚀 Startup",
        "tab_gamemode": "🎮 Auto Game Mode",
        "tab_largefiles": "📁 Large Files",
        "tab_syscontrol": "⚙️ System Control",
        # Dashboard Performance Monitor
        "perf_sidebar_title": "📈 Performance",
        "nav_cpu": "⚙️ CPU",
        "nav_ram": "🧠 Memory",
        "nav_disk": "💾 Disks",
        "nav_net": "🌐 Network",
        "nav_gpu": "🎮 GPU",
        "graph_60s": "60 seconds",
        "graph_0s": "0",
        "ram_alert_high": "⚠️ High RAM Usage (>85%) — Quick Boost Recommended!",
        "sys_info": "💻 Hardware & Motherboard Overview",
        "btn_copy_specs": "📋 Copy Specs",
        "btn_export_specs": "💾 Export TXT",
        "specs_copied_msg": "✅ Hardware specs copied to clipboard!",
        "quick_actions": "⚡ Quick Optimization",
        "btn_quick_boost": "⚡ Quick RAM Boost",
        "btn_quick_clean": "🧹 Quick Temp Clean",
        "btn_power_high": "🚀 High Performance Plan",
        "btn_power_bal": "⚖️ Balanced Power Plan",
        "status_ready": "✅ Ready",
        # Cleaner
        "cleaner_title": "🧹 Deep Junk & Cache Cleaner",
        "chk_user_temp": "🗂️ User Temp Files (%TEMP%)",
        "chk_win_temp": "🪟 Windows Temp (SystemRoot\\Temp)",
        "chk_prefetch": "⚡ Windows Prefetch Cache",
        "chk_recycle": "🗑️ Empty Recycle Bin",
        "chk_browsers": "🌐 Browser Cache (Chrome / Edge — All Profiles)",
        "btn_scan_junk": "🔍 Scan Junk",
        "btn_clean_junk": "🧹 Clean Selected",
        "btn_flush_dns": "🌐 Flush DNS",
        "cleaner_idle": "ℹ️ Select targets and click Scan or Clean.",
        # RAM Booster
        "ram_tab_title": "⚡ Memory Optimization & Top 20 Processes",
        "btn_boost_ram": "⚡ Boost RAM Now (EmptyWorkingSet)",
        "btn_refresh_procs": "🔄 Refresh List",
        "btn_end_task": "❌ Kill",
        "btn_protected": "🔒 Protected",
        "ram_idle": "ℹ️ Click 'Boost RAM Now' to reclaim unused working set memory.",
        # Startup
        "startup_title": "🚀 Windows Startup Manager (HKCU / HKLM)",
        "btn_refresh_startup": "🔄 Refresh Startup",
        "btn_delete_startup": "🗑️ Delete",
        "sw_enabled": "✅ Enabled",
        "sw_disabled": "⛔ Disabled",
        "startup_hint": "ℹ️ Toggle switch to safely disable/enable, or Delete to remove permanently.",
        # Auto Game Mode
        "gm_title": "🎮 Auto Game Mode Monitor (3s Interval)",
        "gm_switch": "🔥 Enable Auto Game Mode",
        "gm_desc": "⚡ Automatically frees RAM, sets HIGH priority, and switches to High Performance Power Plan when listed games run.",
        "gm_add_placeholder": "Enter process name (e.g. game.exe)",
        "gm_btn_add": "➕ Add Process",
        "gm_btn_remove": "🗑️ Remove",
        "gm_status_waiting": "⏸️ Monitor stopped.",
        "gm_status_watching": "👀 Watching background processes every 3 seconds...",
        # Large Files
        "lf_title": "📁 Large File Finder (Top 20 Largest Files)",
        "lf_drive": "💿 Partition:",
        "lf_btn_scan": "🔍 Scan Partition",
        "lf_btn_open": "📂 Open Folder",
        "lf_btn_delete": "🗑️ Delete",
        "lf_idle": "ℹ️ Choose a drive partition and click Scan Partition.",
        "lf_scanning": "⏳ Scanning partition (skipping protected system folders)...",
        "lf_confirm_del": "⚠️ Permanently delete this file?\nThis cannot be undone:",
        # System Control & Repair
        "sc_title": "⚙️ Windows Update, Defender & System Repair",
        "wu_card_title": "🔄 Windows Update Control",
        "wu_desc": "Controls wuauserv, bits, dosvc services and NoAutoUpdate policy.",
        "wu_btn_disable": "🛑 Disable Updates",
        "wu_btn_enable": "✅ Enable Updates",
        "wd_card_title": "🛡️ Windows Defender Antivirus",
        "wd_desc": "Controls Realtime Monitoring and DisableAntiSpyware policy.",
        "wd_btn_disable": "🛑 Disable Defender",
        "wd_btn_enable": "✅ Enable Defender",
        "wd_btn_tamper": "⚙️ Open Threat Settings (Tamper Protection)",
        "repair_card_title": "🛠️ Quick System & Network Repair",
        "repair_desc": "One-click fixes for corrupted system files, stuck network sockets, or frozen desktop shell.",
        "btn_net_reset": "🌐 Network Reset",
        "btn_sfc_scan": "🩺 Repair System (SFC)",
        "btn_restart_exp": "🔄 Restart Explorer",
        "status_active": "✅ Active",
        "status_disabled": "⛔ Disabled",
        "admin_required_msg": "⚠️ Administrator privileges are required for this action.",
        # Tray
        "tray_show": "🖥️ Show Window",
        "tray_boost": "⚡ Quick RAM Boost",
        "tray_clean": "🧹 Quick Temp Clean",
        "tray_exit": "❌ Exit",
        "tray_update": "⬆️ Check for Updates",
        # Settings & Updates
        "tab_settings": "⚙️ Settings & Updates",
        "set_general": "🧩 General",
        "set_updates": "⬆️ Software Updates",
        "set_about": "ℹ️ About & Diagnostics",
        "upd_auto": "🔄 Check & download updates automatically",
        "upd_auto_install": "🚀 Install silently while minimized to tray",
        "upd_url_label": "Update source (link to version.json, or a local / network path):",
        "upd_url_placeholder": "https://raw.githubusercontent.com/USER/REPO/main/version.json",
        "upd_btn_save": "💾 Save & Check",
        "upd_btn_check": "🔍 Check for Updates",
        "upd_btn_install": "⬆️ Install & Restart",
        "upd_btn_later": "Later",
        "upd_status_idle": "ℹ️ Not checked yet.",
        "upd_no_url": "⚠️ No update source set. Paste your version.json link above, then click Save & Check.",
        "btn_open_logs": "📄 Show Log File",
        "btn_open_config": "📂 Open Config Folder",
    },
    "ar": {
        "app_title": "🛡️ محسن ويندوز 10 الاحترافي — النسخة الشاملة",
        "header_title": "🛡️ محسن ويندوز 10 الاحترافي",
        "header_sub": "⚡ مراقب الأداء الحي، مواصفات البوردة والهاردوير، والتحكم الكامل بالنظام",
        "badge_admin": "🛡️ صلاحيات المدير",
        "badge_standard": "⚠️ وضع قياسي",
        "lang_btn": "🌐 English",
        "switch_autostart": "🚀 التشغيل مع الويندوز (مصغراً)",
        "switch_autoclean": "🤖 تنظيف تلقائي بالخلفية (رام >85% / 24س)",
        "game_badge_off": "🎮 وضع الألعاب: متوقف",
        "game_badge_on": "🔥 وضع الألعاب: نشط",
        # Tabs
        "tab_dashboard": "📊 الأداء والمواصفات",
        "tab_cleaner": "🧹 منظف النظام",
        "tab_ram": "⚡ مسرع الرام",
        "tab_startup": "🚀 بدء التشغيل",
        "tab_gamemode": "🎮 وضع الألعاب",
        "tab_largefiles": "📁 الملفات الكبيرة",
        "tab_syscontrol": "⚙️ التحكم والإصلاح",
        # Dashboard Performance Monitor
        "perf_sidebar_title": "📈 مراقب الأداء",
        "nav_cpu": "⚙️ المعالج",
        "nav_ram": "🧠 الرامات",
        "nav_disk": "💾 الأقراص",
        "nav_net": "🌐 الشبكة",
        "nav_gpu": "🎮 كرت الشاشة",
        "graph_60s": "60 ثانية",
        "graph_0s": "الآن",
        "ram_alert_high": "⚠️ تنبيه: استهلاك الرامات تجاوز 85% — يُنصح بالتحرير الآن!",
        "sys_info": "💻 مواصفات الجهاز والبوردة والبيوس",
        "btn_copy_specs": "📋 نسخ التقرير",
        "btn_export_specs": "💾 حفظ ملف TXT",
        "specs_copied_msg": "✅ تم نسخ مواصفات الجهاز إلى الحافظة!",
        "quick_actions": "⚡ تحسين سريع",
        "btn_quick_boost": "⚡ تحرير الرامات فوراً",
        "btn_quick_clean": "🧹 تنظيف الملفات المؤقتة",
        "btn_power_high": "🚀 خطة الأداء العالي",
        "btn_power_bal": "⚖️ الخطة المتوازنة",
        "status_ready": "✅ جاهز",
        # Cleaner
        "cleaner_title": "🧹 التنظيف العميق للملفات المؤقتة والكاش",
        "chk_user_temp": "🗂️ ملفات المستخدم المؤقتة (%TEMP%)",
        "chk_win_temp": "🪟 ملفات ويندوز المؤقتة (Windows\\Temp)",
        "chk_prefetch": "⚡ ملفات الجلب المسبق (Prefetch)",
        "chk_recycle": "🗑️ إفراغ سلة المهملات",
        "chk_browsers": "🌐 كاش المتصفحات (Chrome / Edge — كل البروفايلات)",
        "btn_scan_junk": "🔍 فحص المخلفات",
        "btn_clean_junk": "🧹 تنظيف المحدد",
        "btn_flush_dns": "🌐 مسح كاش الـ DNS",
        "cleaner_idle": "ℹ️ اختر العناصر واضغط فحص أو تنظيف.",
        # RAM Booster
        "ram_tab_title": "⚡ تحسين الذاكرة وأعلى 20 عملية استهلاكاً",
        "btn_boost_ram": "⚡ تحرير الرامات الآن (EmptyWorkingSet)",
        "btn_refresh_procs": "🔄 تحديث القائمة",
        "btn_end_task": "❌ إنهاء",
        "btn_protected": "🔒 محمية",
        "ram_idle": "ℹ️ اضغط على تحرير الرامات الآن لاستعادة الذاكرة غير المستخدمة.",
        # Startup
        "startup_title": "🚀 مدير برامج بدء التشغيل (HKCU / HKLM)",
        "btn_refresh_startup": "🔄 تحديث القائمة",
        "btn_delete_startup": "🗑️ حذف نهائي",
        "sw_enabled": "✅ مفعّل",
        "sw_disabled": "⛔ معطّل",
        "startup_hint": "ℹ️ استخدم مفتاح التبديل للإيقاف/التشغيل بأمان، أو حذف نهائي لإزالته.",
        # Auto Game Mode
        "gm_title": "🎮 مراقب وضع الألعاب التلقائي (كل 3 ثوانٍ)",
        "gm_switch": "🔥 تفعيل وضع الألعاب التلقائي",
        "gm_desc": "⚡ يحرر الرامات ويرفع أولوية اللعبة ويفعّل خطة الأداء العالي تلقائياً عند تشغيل أي لعبة بالقائمة.",
        "gm_add_placeholder": "أدخل اسم العملية (مثل game.exe)",
        "gm_btn_add": "➕ إضافة عملية",
        "gm_btn_remove": "🗑️ حذف",
        "gm_status_waiting": "⏸️ المراقب متوقف.",
        "gm_status_watching": "👀 جاري مراقبة العمليات بالخلفية كل 3 ثوانٍ...",
        # Large Files
        "lf_title": "📁 صائد الملفات الكبيرة (أكبر 20 ملفاً)",
        "lf_drive": "💿 البارتشن:",
        "lf_btn_scan": "🔍 فحص البارتشن",
        "lf_btn_open": "📂 فتح المجلد",
        "lf_btn_delete": "🗑️ حذف نهائي",
        "lf_idle": "ℹ️ اختر البارتشن واضغط على فحص البارتشن.",
        "lf_scanning": "⏳ جاري الفحص (مع تجاهل مجلدات النظام المحمية)...",
        "lf_confirm_del": "⚠️ هل أنت متأكد من حذف هذا الملف نهائياً؟\nلا يمكن التراجع عن الحذف:",
        # System Control & Repair
        "sc_title": "⚙️ التحكم في التحديثات، الحماية وإصلاح النظام",
        "wu_card_title": "🔄 التحكم في تحديثات الويندوز",
        "wu_desc": "يتحكم في خدمات wuauserv و bits و dosvc ومفتاح منع التحديثات التلقائية.",
        "wu_btn_disable": "🛑 إيقاف التحديثات",
        "wu_btn_enable": "✅ تشغيل التحديثات",
        "wd_card_title": "🛡️ حماية الويندوز (Windows Defender)",
        "wd_desc": "يتحكم في الحماية الفورية وسياسة DisableAntiSpyware.",
        "wd_btn_disable": "🛑 إيقاف الحماية",
        "wd_btn_enable": "✅ تفعيل الحماية",
        "wd_btn_tamper": "⚙️ فتح إعدادات الحماية (Tamper Protection)",
        "repair_card_title": "🛠️ أدوات إصلاح الويندوز والشبكة",
        "repair_desc": "حلول سريعة بضغطة واحدة لمشاكل الشبكة، تلف ملفات النظام، أو تهنيج سطح المكتب.",
        "btn_net_reset": "🌐 إعادة ضبط الشبكة",
        "btn_sfc_scan": "🩺 إصلاح ملفات النظام (SFC)",
        "btn_restart_exp": "🔄 إعادة تشغيل Explorer",
        "status_active": "✅ نشط",
        "status_disabled": "⛔ معطل",
        "admin_required_msg": "⚠️ يتطلب هذا الإجراء تشغيل البرنامج بصلاحيات المدير.",
        # Tray
        "tray_show": "🖥️ إظهار النافذة",
        "tray_boost": "⚡ تحرير الرامات فوراً",
        "tray_clean": "🧹 تنظيف سريع",
        "tray_exit": "❌ خروج نهائي",
        "tray_update": "⬆️ البحث عن تحديثات",
        # Settings & Updates
        "tab_settings": "⚙️ الإعدادات والتحديثات",
        "set_general": "🧩 عام",
        "set_updates": "⬆️ تحديثات البرنامج",
        "set_about": "ℹ️ حول البرنامج والتشخيص",
        "upd_auto": "🔄 البحث عن التحديثات وتنزيلها تلقائياً",
        "upd_auto_install": "🚀 التثبيت بصمت عندما يكون البرنامج مصغراً بجوار الساعة",
        "upd_url_label": "مصدر التحديث (رابط version.json أو مسار محلي / شبكة):",
        "upd_url_placeholder": "https://raw.githubusercontent.com/USER/REPO/main/version.json",
        "upd_btn_save": "💾 حفظ وفحص",
        "upd_btn_check": "🔍 البحث عن تحديث",
        "upd_btn_install": "⬆️ تثبيت وإعادة التشغيل",
        "upd_btn_later": "لاحقاً",
        "upd_status_idle": "ℹ️ لم يتم الفحص بعد.",
        "upd_no_url": "⚠️ لم يتم تحديد مصدر التحديث. الصق رابط version.json بالأعلى ثم اضغط حفظ وفحص.",
        "btn_open_logs": "📄 عرض ملف السجل",
        "btn_open_config": "📂 فتح مجلد الإعدادات",
    },
}


# ==============================================================================
# Main Application Class
# ==============================================================================
class Win10OptimizerApp(ctk.CTk):
    def __init__(self, start_minimized: bool = False):
        super().__init__()

        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")

        self.start_minimized = start_minimized
        self._user_opened = not start_minimized
        if start_minimized:
            self.withdraw()  # never flash the window when launched with Windows

        self.stop_event = threading.Event()
        self._ui_queue: "queue.Queue" = queue.Queue()
        self._cfg_lock = threading.Lock()
        self.config_data = self._load_config()
        self.lang = self.config_data.get("lang", "en")

        # Runtime states
        self.game_mode_active_now = False
        self.active_games_detected = set()
        self.prev_power_guid = ""
        self.last_autoclean_ts = 0.0
        self.last_ram_alert_ts = 0.0
        self.large_files_results = []
        self.tray_icon = None
        self.is_scanning_large_files = False
        self.current_page = "tab_dashboard"

        # Auto-update state
        self.staged_update = None  # {"version","path","notes","notes_ar"} once downloaded & verified
        self._update_lock = threading.Lock()

        # Task-Manager Style Graph Histories (60 points)
        self.selected_perf_metric = "cpu"  # cpu, ram, disk, net, gpu
        self.hist_cpu = deque([0.0] * 60, maxlen=60)
        self.hist_ram = deque([0.0] * 60, maxlen=60)
        self.hist_disk = deque([0.0] * 60, maxlen=60)
        self.hist_net = deque([0.0] * 60, maxlen=60)
        self.hist_gpu = deque([0.0] * 60, maxlen=60)

        self.hw_specs = {
            "cpu_name": "Loading...",
            "board": "Loading...",
            "bios": "Loading...",
            "ram_speed": "",
            "ram_details": "",
            "ram_count": 0,
            "gpu_name": "Loading...",
            "disks_smart": [],
        }
        self.latest_specs_report_text = ""

        # Flexible window geometry for DPI & screen compatibility
        self.geometry("1240x800")
        self.minsize(1040, 700)
        self.protocol("WM_DELETE_WINDOW", self.hide_to_tray)
        self._set_window_icon()

        # Build UI & Apply Language
        self._build_ui()
        self.apply_language()

        # Setup System Tray
        self._init_tray()

        # Sync initial statuses & launch monitors
        self._sync_autostart_switch()
        self.after(40, self._drain_ui_queue)
        self.after(150, self._load_hardware_specs_async)
        self.after(250, self._refresh_system_control_status)
        self.after(350, self._refresh_startup_list)
        self.after(450, self._refresh_top_processes)
        self.after(2500, self._post_start_checks)

        self._start_background_threads()

        if self.start_minimized:
            # customtkinter re-shows the window shortly after creation on Windows; hide it again.
            self.after(120, self._enforce_hidden)
            self.after(600, self._enforce_hidden)

    # --------------------------------------------------------------------------
    # Thread-safe UI bridge (background threads must never touch Tk directly)
    # --------------------------------------------------------------------------
    def ui(self, fn, *args) -> None:
        """Schedule fn(*args) on the Tk main thread. Safe to call from any thread."""
        self._ui_queue.put((fn, args))

    def ui_later(self, seconds: float, fn, *args) -> None:
        t = threading.Timer(seconds, lambda: self.ui(fn, *args))
        t.daemon = True
        t.start()

    def _drain_ui_queue(self) -> None:
        try:
            for _ in range(200):
                fn, args = self._ui_queue.get_nowait()
                try:
                    fn(*args)
                except Exception:
                    log.exception("UI callback failed")
        except queue.Empty:
            pass
        if not self.stop_event.is_set():
            self.after(40, self._drain_ui_queue)

    def report_callback_exception(self, exc, val, tb) -> None:
        log.error("Tk callback exception", exc_info=(exc, val, tb))

    def _enforce_hidden(self) -> None:
        if not self._user_opened:
            self.withdraw()

    def _set_window_icon(self) -> None:
        try:
            self._icon_photo = ImageTk.PhotoImage(self._create_tray_image())
            self.after(300, lambda: self.iconphoto(False, self._icon_photo))
        except Exception:
            pass

    def _post_start_checks(self) -> None:
        try:
            if os.path.exists(UPDATE_FAIL_FLAG):
                _silent_remove(UPDATE_FAIL_FLAG)
                self._notify_tray(
                    self.txt("⚠️ Update failed", "⚠️ فشل التحديث"),
                    self.txt(
                        f"Could not replace the old version. Still running v{APP_VERSION}.",
                        f"تعذر استبدال النسخة القديمة. ما زلت تعمل على v{APP_VERSION}.",
                    ),
                )
            last = self.config_data.get("last_run_version", "")
            if last and last != APP_VERSION and is_newer(APP_VERSION, last):
                self._notify_tray(
                    self.txt("✅ Updated successfully", "✅ تم التحديث بنجاح"),
                    self.txt(f"Now running v{APP_VERSION} (was v{last}).", f"الإصدار الحالي v{APP_VERSION} (كان v{last})."),
                )
            if last != APP_VERSION:
                self.config_data["last_run_version"] = APP_VERSION
                self._save_config()
            cleanup_updates_dir()
        except Exception:
            log.exception("post-start checks failed")

    # --------------------------------------------------------------------------
    # Config & Localization
    # --------------------------------------------------------------------------
    def _load_config(self) -> dict:
        default = {
            "lang": "en",
            "auto_game_mode": False,
            "auto_clean": False,
            "game_processes": list(DEFAULT_GAME_PROCESSES),
            "auto_update": True,
            "auto_install_hidden": True,
            "update_url": "",
            "update_interval_hours": UPDATE_CHECK_INTERVAL_HOURS,
            "last_run_version": "",
        }
        try:
            os.makedirs(CONFIG_DIR, exist_ok=True)
            if os.path.exists(CONFIG_FILE):
                with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                    if isinstance(loaded, dict):
                        default.update(loaded)
        except Exception:
            pass
        if not default.get("game_processes"):
            default["game_processes"] = list(DEFAULT_GAME_PROCESSES)
        return default

    def _save_config(self) -> None:
        try:
            with self._cfg_lock:
                os.makedirs(CONFIG_DIR, exist_ok=True)
                tmp = CONFIG_FILE + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self.config_data, f, indent=2, ensure_ascii=False)
                os.replace(tmp, CONFIG_FILE)  # atomic: never leaves a half-written config
        except Exception:
            log.exception("could not save config")

    def tr(self, key: str) -> str:
        return TRANSLATIONS.get(self.lang, TRANSLATIONS["en"]).get(key, key)

    def txt(self, en_text: str, ar_text: str) -> str:
        return ar_text if self.lang == "ar" else en_text

    def toggle_language(self) -> None:
        self.lang = "ar" if self.lang == "en" else "en"
        self.config_data["lang"] = self.lang
        self._save_config()
        self.apply_language()
        self._update_tray_menu()

    # --------------------------------------------------------------------------
    # UI Construction
    # --------------------------------------------------------------------------
    def _build_ui(self) -> None:
        self.configure(fg_color=C.BG)
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        # ---------------------------------------------------------------- Sidebar
        self.sidebar = ctk.CTkFrame(self, width=244, corner_radius=0, fg_color=C.SIDEBAR)
        self.sidebar.grid(row=0, column=0, sticky="nsew")
        self.sidebar.grid_propagate(False)
        self.sidebar.grid_columnconfigure(0, weight=1)
        self.sidebar.grid_rowconfigure(1, weight=1)

        brand = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        brand.grid(row=0, column=0, sticky="ew", padx=16, pady=(20, 8))
        self.lbl_header_title = ctk.CTkLabel(
            brand, text="", font=ctk.CTkFont(size=17, weight="bold"), text_color=C.ACCENT,
            justify="left", anchor="w", wraplength=208,
        )
        self.lbl_header_title.pack(anchor="w", fill="x")
        self.lbl_header_sub = ctk.CTkLabel(
            brand, text="", font=ctk.CTkFont(size=11), text_color=C.MUTED,
            justify="left", anchor="w", wraplength=208,
        )
        self.lbl_header_sub.pack(anchor="w", fill="x", pady=(3, 0))

        nav = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        nav.grid(row=1, column=0, sticky="new", padx=10, pady=(8, 0))
        self.page_keys = [
            "tab_dashboard", "tab_cleaner", "tab_ram", "tab_startup",
            "tab_gamemode", "tab_largefiles", "tab_syscontrol", "tab_settings",
        ]
        self.nav_buttons = {}
        for k in self.page_keys:
            btn = ctk.CTkButton(
                nav, text="", anchor="w", height=40, corner_radius=8,
                fg_color="transparent", hover_color=C.ROW, text_color=C.TEXT,
                font=ctk.CTkFont(size=13, weight="bold"),
                command=lambda key=k: self.show_page(key),
            )
            btn.pack(fill="x", pady=2)
            self.nav_buttons[k] = btn

        foot = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        foot.grid(row=2, column=0, sticky="ew", padx=12, pady=(6, 14))

        self.lbl_gamemode_badge = ctk.CTkLabel(
            foot, text="", corner_radius=8, padx=10, pady=5, fg_color=C.ROW, text_color=C.MUTED,
            font=ctk.CTkFont(size=12, weight="bold"),
        )
        self.lbl_gamemode_badge.pack(fill="x", pady=3)

        admin_flag = is_admin()
        self.lbl_admin_badge = ctk.CTkLabel(
            foot, text="", corner_radius=8, padx=10, pady=5,
            fg_color="#14532d" if admin_flag else "#7c2d12",
            text_color=C.OK if admin_flag else C.WARN,
            font=ctk.CTkFont(size=12, weight="bold"),
        )
        self.lbl_admin_badge.pack(fill="x", pady=3)

        self.btn_lang = ctk.CTkButton(
            foot, text="", height=34, fg_color=C.ROW, hover_color=C.ROW_H,
            border_width=1, border_color=C.ACCENT, command=self.toggle_language,
        )
        self.btn_lang.pack(fill="x", pady=(8, 0))

        # ------------------------------------------------------------ Main area
        self.main = ctk.CTkFrame(self, fg_color="transparent", corner_radius=0)
        self.main.grid(row=0, column=1, sticky="nsew")
        self.main.grid_columnconfigure(0, weight=1)
        self.main.grid_rowconfigure(2, weight=1)

        topbar = ctk.CTkFrame(self.main, fg_color="transparent")
        topbar.grid(row=0, column=0, sticky="ew", padx=18, pady=(14, 4))
        self.lbl_page_title = ctk.CTkLabel(
            topbar, text="", font=ctk.CTkFont(size=22, weight="bold"), text_color=C.TEXT
        )
        self.lbl_page_title.pack(side="left")

        # Update banner (row 1) - only shown when a verified update is ready
        self.update_banner = ctk.CTkFrame(self.main, corner_radius=10, fg_color=C.BANNER)
        self.lbl_banner = ctk.CTkLabel(
            self.update_banner, text="", text_color="#e0f2fe", anchor="w", justify="left",
            font=ctk.CTkFont(size=13, weight="bold"),
        )
        self.lbl_banner.pack(side="left", padx=14, pady=9)
        self.btn_banner_later = ctk.CTkButton(
            self.update_banner, text="", width=90, height=30, fg_color="transparent",
            border_width=1, border_color=C.ACCENT, hover_color="#0b5a87", command=self._hide_update_banner,
        )
        self.btn_banner_later.pack(side="right", padx=(6, 12), pady=9)
        self.btn_banner_install = ctk.CTkButton(
            self.update_banner, text="", width=150, height=30, fg_color=C.PRIMARY,
            hover_color=C.PRIMARY_H, command=self.install_staged_update,
        )
        self.btn_banner_install.pack(side="right", pady=9)

        # Pages (row 2)
        self.page_container = ctk.CTkFrame(self.main, fg_color="transparent", corner_radius=0)
        self.page_container.grid(row=2, column=0, sticky="nsew", padx=8, pady=(0, 4))
        self.page_container.grid_columnconfigure(0, weight=1)
        self.page_container.grid_rowconfigure(0, weight=1)
        self.tabs = {}
        for k in self.page_keys:
            frame = ctk.CTkFrame(self.page_container, fg_color="transparent", corner_radius=0)
            frame.grid(row=0, column=0, sticky="nsew")
            frame.grid_remove()
            self.tabs[k] = frame

        # Status bar (row 3)
        status = ctk.CTkFrame(self.main, height=28, corner_radius=0, fg_color=C.SIDEBAR)
        status.grid(row=3, column=0, sticky="ew")
        self.lbl_statusbar_left = ctk.CTkLabel(status, text="", font=ctk.CTkFont(size=11), text_color=C.MUTED)
        self.lbl_statusbar_left.pack(side="left", padx=14, pady=3)
        self.lbl_statusbar_update = ctk.CTkLabel(
            status, text=f"v{APP_VERSION}", font=ctk.CTkFont(size=11), text_color=C.MUTED
        )
        self.lbl_statusbar_update.pack(side="right", padx=14, pady=3)

        self._build_dashboard_tab()
        self._build_cleaner_tab()
        self._build_ram_tab()
        self._build_startup_tab()
        self._build_gamemode_tab()
        self._build_largefiles_tab()
        self._build_syscontrol_tab()
        self._build_settings_tab()

        self.show_page(self.current_page)

    def show_page(self, key: str) -> None:
        self.current_page = key
        for k, frame in self.tabs.items():
            if k == key:
                frame.grid()
            else:
                frame.grid_remove()
        for k, btn in self.nav_buttons.items():
            if k == key:
                btn.configure(fg_color=C.NAV_ACTIVE, text_color=C.ACCENT)
            else:
                btn.configure(fg_color="transparent", text_color=C.TEXT)
        self.lbl_page_title.configure(text=self.tr(key))
        if key == "tab_dashboard":
            self.after(60, self._draw_perf_graph)

    # --- Tab 1: Task Manager Style Performance & Hardware Specs ---
    def _build_dashboard_tab(self) -> None:
        tab = self.tabs["tab_dashboard"]
        tab.grid_columnconfigure(0, weight=1)
        tab.grid_rowconfigure(0, weight=3)
        tab.grid_rowconfigure(2, weight=2)

        # Row 0: Task Manager Style Split Panel (Left Selector + Right Live Graph)
        perf_container = ctk.CTkFrame(tab, corner_radius=12, fg_color=C.PANEL)
        perf_container.grid(row=0, column=0, padx=6, pady=(4, 6), sticky="nsew")
        perf_container.grid_columnconfigure(1, weight=1)
        perf_container.grid_rowconfigure(0, weight=1)

        # Left Navigation Sidebar (CPU, Memory, Disks, Network, GPU)
        sidebar = ctk.CTkFrame(perf_container, width=210, corner_radius=10, fg_color=C.DEEP)
        sidebar.grid(row=0, column=0, padx=(10, 6), pady=10, sticky="ns")
        sidebar.grid_propagate(False)

        self.perf_nav_buttons = {}
        self.perf_nav_sublabels = {}

        metrics_order = [
            ("cpu", C.ACCENT),
            ("ram", "#a855f7"),
            ("disk", "#10b981"),
            ("net", "#f59e0b"),
            ("gpu", "#ec4899"),
        ]
        for m_key, accent in metrics_order:
            item_frame = ctk.CTkFrame(sidebar, corner_radius=8, fg_color=C.ROW)
            item_frame.pack(fill="x", padx=8, pady=4)

            btn = ctk.CTkButton(
                item_frame,
                text="",
                anchor="w",
                height=26,
                fg_color="transparent",
                hover_color=C.BTN2,
                text_color=accent,
                font=ctk.CTkFont(size=13, weight="bold"),
                command=lambda k=m_key: self._select_perf_metric(k),
            )
            btn.pack(fill="x", padx=6, pady=(4, 0))

            sub = ctk.CTkLabel(
                item_frame,
                text="0%",
                anchor="w",
                font=ctk.CTkFont(size=11),
                text_color=C.TEXT2,
            )
            sub.pack(fill="x", padx=14, pady=(0, 4))

            self.perf_nav_buttons[m_key] = (item_frame, btn, accent)
            self.perf_nav_sublabels[m_key] = sub

        # Right Live Graph & Telemetry Stats Panel
        graph_panel = ctk.CTkFrame(perf_container, corner_radius=10, fg_color=C.DEEP)
        graph_panel.grid(row=0, column=1, padx=(4, 10), pady=10, sticky="nsew")
        graph_panel.grid_columnconfigure(0, weight=1)
        graph_panel.grid_rowconfigure(2, weight=1)

        # Graph Header (Title + Hardware Model Name)
        g_head = ctk.CTkFrame(graph_panel, fg_color="transparent")
        g_head.grid(row=0, column=0, padx=14, pady=(10, 2), sticky="ew")

        self.lbl_graph_title = ctk.CTkLabel(
            g_head, text="CPU", font=ctk.CTkFont(size=20, weight="bold"), text_color=C.ACCENT
        )
        self.lbl_graph_title.pack(side="left")

        self.lbl_graph_hw_model = ctk.CTkLabel(
            g_head, text="", font=ctk.CTkFont(size=12, weight="bold"), text_color=C.TEXT2
        )
        self.lbl_graph_hw_model.pack(side="right")

        # Graph Axis Top Label
        axis_top = ctk.CTkFrame(graph_panel, fg_color="transparent")
        axis_top.grid(row=1, column=0, padx=14, sticky="ew")
        self.lbl_graph_scale_left = ctk.CTkLabel(axis_top, text="% Utilization", font=ctk.CTkFont(size=10), text_color="#64748b")
        self.lbl_graph_scale_left.pack(side="left")
        self.lbl_graph_scale_right = ctk.CTkLabel(axis_top, text="100%", font=ctk.CTkFont(size=10), text_color="#64748b")
        self.lbl_graph_scale_right.pack(side="right")

        # Live Canvas Chart (60-second grid + filled area)
        self.perf_canvas = tk.Canvas(
            graph_panel,
            height=155,
            bg="#090d16",
            highlightthickness=1,
            highlightbackground=C.ROW,
        )
        self.perf_canvas.grid(row=2, column=0, padx=14, pady=2, sticky="nsew")
        self.perf_canvas.bind("<Configure>", lambda e: self._draw_perf_graph())

        # Graph Axis Bottom Label (60 seconds -> 0)
        axis_bot = ctk.CTkFrame(graph_panel, fg_color="transparent")
        axis_bot.grid(row=3, column=0, padx=14, sticky="ew")
        self.lbl_graph_60s = ctk.CTkLabel(axis_bot, text="60 seconds", font=ctk.CTkFont(size=10), text_color="#64748b")
        self.lbl_graph_60s.pack(side="left")
        self.lbl_graph_0s = ctk.CTkLabel(axis_bot, text="0", font=ctk.CTkFont(size=10), text_color="#64748b")
        self.lbl_graph_0s.pack(side="right")

        # Bottom Live Stats Strip under Graph (Utilization, Speed, Processes, Threads, Uptime, Disks)
        self.lbl_graph_stats = ctk.CTkLabel(
            graph_panel,
            text="",
            justify="left",
            anchor="w",
            font=ctk.CTkFont(family="Consolas", size=12),
            text_color="#e2e8f0",
        )
        self.lbl_graph_stats.grid(row=4, column=0, padx=14, pady=(4, 10), sticky="ew")

        # Row 1: RAM High Alert Banner (hidden unless RAM > 85%)
        self.lbl_ram_alert = ctk.CTkLabel(
            tab,
            text="",
            corner_radius=8,
            fg_color="#7f1d1d",
            text_color="#fecaca",
            font=ctk.CTkFont(size=12, weight="bold"),
            height=28,
        )

        # Row 2: Hardware Overview (Motherboard, BIOS, GPU, SMART) & Quick Actions
        bottom_split = ctk.CTkFrame(tab, fg_color="transparent")
        bottom_split.grid(row=2, column=0, padx=6, pady=(2, 4), sticky="nsew")
        bottom_split.grid_columnconfigure(0, weight=3)
        bottom_split.grid_columnconfigure(1, weight=2)
        bottom_split.grid_rowconfigure(0, weight=1)

        info_frame = ctk.CTkFrame(bottom_split, corner_radius=12, fg_color=C.PANEL)
        info_frame.grid(row=0, column=0, padx=(0, 6), sticky="nsew")

        info_hdr = ctk.CTkFrame(info_frame, fg_color="transparent")
        info_hdr.pack(fill="x", padx=14, pady=(10, 4))

        self.lbl_sys_info_title = ctk.CTkLabel(
            info_hdr, text="", font=ctk.CTkFont(size=15, weight="bold"), text_color=C.ACCENT
        )
        self.lbl_sys_info_title.pack(side="left")

        self.btn_export_specs = ctk.CTkButton(
            info_hdr,
            text="",
            width=105,
            height=26,
            fg_color=C.ROW,
            hover_color=C.BTN2,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self.action_export_specs_txt,
        )
        self.btn_export_specs.pack(side="right", padx=(6, 0))

        self.btn_copy_specs = ctk.CTkButton(
            info_hdr,
            text="",
            width=105,
            height=26,
            fg_color=C.PRIMARY,
            hover_color=C.PRIMARY_H,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self.action_copy_specs_clipboard,
        )
        self.btn_copy_specs.pack(side="right")

        self.lbl_sys_info_body = ctk.CTkLabel(
            info_frame, text="", justify="left", anchor="w", font=ctk.CTkFont(size=12), text_color=C.TEXT2
        )
        self.lbl_sys_info_body.pack(fill="both", expand=True, padx=14, pady=(2, 10))

        actions_frame = ctk.CTkFrame(bottom_split, corner_radius=12, fg_color=C.PANEL)
        actions_frame.grid(row=0, column=1, padx=(6, 0), sticky="nsew")

        self.lbl_quick_actions = ctk.CTkLabel(
            actions_frame, text="", font=ctk.CTkFont(size=15, weight="bold"), text_color=C.ACCENT
        )
        self.lbl_quick_actions.pack(anchor="w", padx=14, pady=(10, 6))

        qa_grid = ctk.CTkFrame(actions_frame, fg_color="transparent")
        qa_grid.pack(fill="x", padx=12, pady=2)
        qa_grid.grid_columnconfigure((0, 1), weight=1)

        self.btn_quick_boost = ctk.CTkButton(
            qa_grid, height=34, fg_color=C.PRIMARY, hover_color=C.PRIMARY_H, command=self.action_boost_ram
        )
        self.btn_quick_boost.grid(row=0, column=0, padx=4, pady=4, sticky="ew")

        self.btn_quick_clean = ctk.CTkButton(
            qa_grid, height=34, fg_color="#0d9488", hover_color="#0f766e", command=self.action_quick_clean
        )
        self.btn_quick_clean.grid(row=0, column=1, padx=4, pady=4, sticky="ew")

        self.btn_power_high = ctk.CTkButton(
            qa_grid,
            height=34,
            fg_color="#7c3aed",
            hover_color="#6d28d9",
            command=lambda: self._set_power_plan(POWER_HIGH_PERF),
        )
        self.btn_power_high.grid(row=1, column=0, padx=4, pady=4, sticky="ew")

        self.btn_power_bal = ctk.CTkButton(
            qa_grid,
            height=34,
            fg_color=C.BTN2,
            hover_color=C.BTN2_H,
            command=lambda: self._set_power_plan(POWER_BALANCED),
        )
        self.btn_power_bal.grid(row=1, column=1, padx=4, pady=4, sticky="ew")

        self.lbl_dash_status = ctk.CTkLabel(actions_frame, text="", text_color=C.OK, wraplength=340)
        self.lbl_dash_status.pack(padx=14, pady=(6, 8))

        self._select_perf_metric("cpu")

    def _select_perf_metric(self, metric_key: str) -> None:
        self.selected_perf_metric = metric_key
        for k, (frame, _, accent) in self.perf_nav_buttons.items():
            if k == metric_key:
                frame.configure(fg_color=C.ROW, border_width=1, border_color=accent)
            else:
                frame.configure(fg_color="#131c2e", border_width=0)
        self._draw_perf_graph()

    def _draw_perf_graph(self) -> None:
        canvas = self.perf_canvas
        w = canvas.winfo_width()
        h = canvas.winfo_height()
        if w < 20 or h < 20:
            return

        canvas.delete("all")

        # Color & dataset selection
        palette = {
            "cpu": (self.hist_cpu, C.ACCENT, "#0c4a6e"),
            "ram": (self.hist_ram, "#a855f7", "#3b0764"),
            "disk": (self.hist_disk, "#10b981", "#064e3b"),
            "net": (self.hist_net, "#f59e0b", "#451a03"),
            "gpu": (self.hist_gpu, "#ec4899", "#500724"),
        }
        series, line_col, fill_col = palette.get(self.selected_perf_metric, palette["cpu"])

        # Draw subtle Task-Manager grid lines
        cols = 12
        rows = 5
        for i in range(1, cols):
            x = int(w * i / cols)
            canvas.create_line(x, 0, x, h, fill="#162033", width=1)
        for j in range(1, rows):
            y = int(h * j / rows)
            canvas.create_line(0, y, w, y, fill="#162033", width=1)

        pts_list = list(series)
        n = len(pts_list)
        if n < 2:
            return

        coords = []
        for idx, val in enumerate(pts_list):
            clamped = max(0.0, min(100.0, float(val)))
            x = (idx / (n - 1)) * w
            y = h - (clamped / 100.0) * (h - 6) - 3
            coords.append((x, y))

        # Filled polygon beneath curve
        poly_pts = [(0, h)] + coords + [(w, h)]
        flat_poly = [coord for pair in poly_pts for coord in pair]
        canvas.create_polygon(flat_poly, fill=fill_col, outline="")

        # Crisp top stroke
        flat_line = [coord for pair in coords for coord in pair]
        canvas.create_line(flat_line, fill=line_col, width=2, smooth=False)

    # --- Tab 2: Cleaner ---
    def _build_cleaner_tab(self) -> None:
        tab = self.tabs["tab_cleaner"]
        tab.grid_columnconfigure(0, weight=1)

        self.lbl_cleaner_title = ctk.CTkLabel(tab, text="", font=ctk.CTkFont(size=18, weight="bold"))
        self.lbl_cleaner_title.pack(anchor="w", padx=16, pady=(12, 8))

        opts_frame = ctk.CTkFrame(tab, corner_radius=12, fg_color=C.PANEL)
        opts_frame.pack(fill="x", padx=16, pady=6)

        self.var_chk_user_temp = ctk.BooleanVar(value=True)
        self.var_chk_win_temp = ctk.BooleanVar(value=True)
        self.var_chk_prefetch = ctk.BooleanVar(value=False)
        self.var_chk_recycle = ctk.BooleanVar(value=True)
        self.var_chk_browsers = ctk.BooleanVar(value=True)

        self.chk_user_temp = ctk.CTkCheckBox(opts_frame, text="", variable=self.var_chk_user_temp)
        self.chk_win_temp = ctk.CTkCheckBox(opts_frame, text="", variable=self.var_chk_win_temp)
        self.chk_prefetch = ctk.CTkCheckBox(opts_frame, text="", variable=self.var_chk_prefetch)
        self.chk_recycle = ctk.CTkCheckBox(opts_frame, text="", variable=self.var_chk_recycle)
        self.chk_browsers = ctk.CTkCheckBox(opts_frame, text="", variable=self.var_chk_browsers)

        for chk in [self.chk_user_temp, self.chk_win_temp, self.chk_prefetch, self.chk_recycle, self.chk_browsers]:
            chk.pack(anchor="w", padx=18, pady=7)

        btn_row = ctk.CTkFrame(tab, fg_color="transparent")
        btn_row.pack(fill="x", padx=16, pady=10)

        self.btn_scan_junk = ctk.CTkButton(btn_row, height=38, command=self.action_scan_junk)
        self.btn_scan_junk.pack(side="left", padx=(0, 10))

        self.btn_clean_junk = ctk.CTkButton(
            btn_row, height=38, fg_color="#0d9488", hover_color="#0f766e", command=self.action_clean_junk
        )
        self.btn_clean_junk.pack(side="left", padx=(0, 10))

        self.btn_flush_dns = ctk.CTkButton(
            btn_row, height=38, fg_color="#4f46e5", hover_color="#4338ca", command=self.action_flush_dns
        )
        self.btn_flush_dns.pack(side="left")

        self.lbl_cleaner_status = ctk.CTkLabel(tab, text="", text_color=C.ACCENT, font=ctk.CTkFont(size=13))
        self.lbl_cleaner_status.pack(anchor="w", padx=16, pady=4)

        self.txt_cleaner_log = ctk.CTkTextbox(tab, height=200, corner_radius=10)
        self.txt_cleaner_log.pack(fill="both", expand=True, padx=16, pady=(4, 14))

    # --- Tab 3: RAM Booster ---
    def _build_ram_tab(self) -> None:
        tab = self.tabs["tab_ram"]
        tab.grid_columnconfigure(0, weight=1)
        tab.grid_rowconfigure(2, weight=1)

        top_bar = ctk.CTkFrame(tab, corner_radius=12, fg_color=C.PANEL)
        top_bar.grid(row=0, column=0, padx=16, pady=(12, 8), sticky="ew")

        self.lbl_ram_tab_title = ctk.CTkLabel(top_bar, text="", font=ctk.CTkFont(size=17, weight="bold"))
        self.lbl_ram_tab_title.pack(anchor="w", padx=16, pady=(10, 4))

        self.lbl_ram_summary = ctk.CTkLabel(top_bar, text="", font=ctk.CTkFont(size=13), text_color=C.ACCENT)
        self.lbl_ram_summary.pack(anchor="w", padx=16, pady=(0, 10))

        btn_bar = ctk.CTkFrame(tab, fg_color="transparent")
        btn_bar.grid(row=1, column=0, padx=16, pady=6, sticky="ew")

        self.btn_boost_ram = ctk.CTkButton(
            btn_bar, height=38, fg_color=C.PRIMARY, hover_color=C.PRIMARY_H, command=self.action_boost_ram
        )
        self.btn_boost_ram.pack(side="left", padx=(0, 10))

        self.btn_refresh_procs = ctk.CTkButton(
            btn_bar, height=38, fg_color=C.BTN2, hover_color=C.BTN2_H, command=self._refresh_top_processes
        )
        self.btn_refresh_procs.pack(side="left", padx=(0, 10))

        self.lbl_ram_status = ctk.CTkLabel(btn_bar, text="", text_color=C.OK)
        self.lbl_ram_status.pack(side="left", padx=10)

        self.proc_scroll = ctk.CTkScrollableFrame(tab, corner_radius=10, fg_color=C.PANEL)
        self.proc_scroll.grid(row=2, column=0, padx=16, pady=(4, 14), sticky="nsew")

    # --- Tab 4: Startup Manager ---
    def _build_startup_tab(self) -> None:
        tab = self.tabs["tab_startup"]
        tab.grid_columnconfigure(0, weight=1)
        tab.grid_rowconfigure(2, weight=1)

        self.lbl_startup_title = ctk.CTkLabel(tab, text="", font=ctk.CTkFont(size=17, weight="bold"))
        self.lbl_startup_title.grid(row=0, column=0, padx=16, pady=(12, 6), sticky="w")

        btn_bar = ctk.CTkFrame(tab, fg_color="transparent")
        btn_bar.grid(row=1, column=0, padx=16, pady=4, sticky="ew")

        self.btn_refresh_startup = ctk.CTkButton(
            btn_bar, height=34, fg_color=C.BTN2, hover_color=C.BTN2_H, command=self._refresh_startup_list
        )
        self.btn_refresh_startup.pack(side="left", padx=(0, 10))

        self.lbl_startup_hint = ctk.CTkLabel(btn_bar, text="", text_color=C.MUTED)
        self.lbl_startup_hint.pack(side="left")

        self.startup_scroll = ctk.CTkScrollableFrame(tab, corner_radius=10, fg_color=C.PANEL)
        self.startup_scroll.grid(row=2, column=0, padx=16, pady=(6, 14), sticky="nsew")

    # --- Tab 5: Auto Game Mode ---
    def _build_gamemode_tab(self) -> None:
        tab = self.tabs["tab_gamemode"]
        tab.grid_columnconfigure(0, weight=1)
        tab.grid_rowconfigure(2, weight=1)

        card = ctk.CTkFrame(tab, corner_radius=12, fg_color=C.PANEL)
        card.grid(row=0, column=0, padx=16, pady=(12, 8), sticky="ew")

        self.lbl_gm_title = ctk.CTkLabel(card, text="", font=ctk.CTkFont(size=17, weight="bold"), text_color=C.ACCENT)
        self.lbl_gm_title.pack(anchor="w", padx=16, pady=(12, 4))

        self.lbl_gm_desc = ctk.CTkLabel(card, text="", wraplength=840, justify="left", text_color=C.TEXT2)
        self.lbl_gm_desc.pack(anchor="w", padx=16, pady=(0, 8))

        sw_row = ctk.CTkFrame(card, fg_color="transparent")
        sw_row.pack(fill="x", padx=16, pady=(0, 12))

        self.var_gamemode = ctk.BooleanVar(value=bool(self.config_data.get("auto_game_mode", False)))
        self.sw_gamemode = ctk.CTkSwitch(
            sw_row, text="", variable=self.var_gamemode, command=self.on_toggle_gamemode
        )
        self.sw_gamemode.pack(side="left")

        self.lbl_gm_status = ctk.CTkLabel(sw_row, text="", text_color=C.OK)
        self.lbl_gm_status.pack(side="left", padx=20)

        add_bar = ctk.CTkFrame(tab, fg_color="transparent")
        add_bar.grid(row=1, column=0, padx=16, pady=6, sticky="ew")

        self.entry_gm_proc = ctk.CTkEntry(add_bar, width=320, height=36)
        self.entry_gm_proc.pack(side="left", padx=(0, 10))

        self.btn_gm_add = ctk.CTkButton(
            add_bar, height=36, fg_color=C.PRIMARY, hover_color=C.PRIMARY_H, command=self.action_add_game_proc
        )
        self.btn_gm_add.pack(side="left")

        self.gm_scroll = ctk.CTkScrollableFrame(tab, corner_radius=10, fg_color=C.PANEL)
        self.gm_scroll.grid(row=2, column=0, padx=16, pady=(6, 14), sticky="nsew")

        self._render_game_process_list()

    # --- Tab 6: Large File Finder ---
    def _build_largefiles_tab(self) -> None:
        tab = self.tabs["tab_largefiles"]
        tab.grid_columnconfigure(0, weight=1)
        tab.grid_rowconfigure(2, weight=1)

        top_card = ctk.CTkFrame(tab, corner_radius=12, fg_color=C.PANEL)
        top_card.grid(row=0, column=0, padx=16, pady=(12, 8), sticky="ew")

        self.lbl_lf_title = ctk.CTkLabel(top_card, text="", font=ctk.CTkFont(size=17, weight="bold"), text_color=C.ACCENT)
        self.lbl_lf_title.pack(anchor="w", padx=16, pady=(12, 8))

        ctrl_row = ctk.CTkFrame(top_card, fg_color="transparent")
        ctrl_row.pack(fill="x", padx=16, pady=(0, 12))

        self.lbl_lf_drive = ctk.CTkLabel(ctrl_row, text="")
        self.lbl_lf_drive.pack(side="left", padx=(0, 8))

        drives = self._get_available_drives()
        self.opt_lf_drive = ctk.CTkOptionMenu(ctrl_row, values=drives, width=120)
        if drives:
            self.opt_lf_drive.set(drives[0])
        self.opt_lf_drive.pack(side="left", padx=(0, 12))

        self.btn_lf_scan = ctk.CTkButton(
            ctrl_row, height=34, fg_color=C.PRIMARY, hover_color=C.PRIMARY_H, command=self.action_scan_large_files
        )
        self.btn_lf_scan.pack(side="left", padx=(0, 12))

        self.lbl_lf_status = ctk.CTkLabel(ctrl_row, text="", text_color=C.MUTED)
        self.lbl_lf_status.pack(side="left")

        self.lf_scroll = ctk.CTkScrollableFrame(tab, corner_radius=10, fg_color=C.PANEL)
        self.lf_scroll.grid(row=2, column=0, padx=16, pady=(4, 14), sticky="nsew")

    # --- Tab 7: System Control & Quick System/Network Repair ---
    def _build_syscontrol_tab(self) -> None:
        tab = self.tabs["tab_syscontrol"]
        tab.grid_columnconfigure((0, 1), weight=1)
        tab.grid_rowconfigure(1, weight=1)

        self.lbl_sc_title = ctk.CTkLabel(tab, text="", font=ctk.CTkFont(size=18, weight="bold"))
        self.lbl_sc_title.grid(row=0, column=0, columnspan=2, padx=16, pady=(10, 6), sticky="w")

        # Card 1: Windows Update
        self.wu_card = ctk.CTkFrame(tab, corner_radius=12, fg_color=C.PANEL)
        self.wu_card.grid(row=1, column=0, padx=(16, 8), pady=(4, 8), sticky="nsew")

        self.lbl_wu_title = ctk.CTkLabel(
            self.wu_card, text="", font=ctk.CTkFont(size=16, weight="bold"), text_color=C.ACCENT
        )
        self.lbl_wu_title.pack(anchor="w", padx=18, pady=(14, 4))

        self.lbl_wu_status_badge = ctk.CTkLabel(
            self.wu_card, text="", corner_radius=8, padx=12, pady=4, fg_color=C.ROW, font=ctk.CTkFont(weight="bold")
        )
        self.lbl_wu_status_badge.pack(anchor="w", padx=18, pady=4)

        self.lbl_wu_desc = ctk.CTkLabel(self.wu_card, text="", wraplength=400, justify="left", text_color=C.TEXT2)
        self.lbl_wu_desc.pack(anchor="w", padx=18, pady=6)

        wu_btns = ctk.CTkFrame(self.wu_card, fg_color="transparent")
        wu_btns.pack(fill="x", padx=18, pady=8)

        self.btn_wu_disable = ctk.CTkButton(
            wu_btns, height=36, fg_color=C.DANGER, hover_color=C.DANGER_H, command=lambda: self.action_windows_update(False)
        )
        self.btn_wu_disable.pack(side="left", padx=(0, 10))

        self.btn_wu_enable = ctk.CTkButton(
            wu_btns, height=36, fg_color=C.GOOD, hover_color=C.GOOD_H, command=lambda: self.action_windows_update(True)
        )
        self.btn_wu_enable.pack(side="left")

        self.lbl_wu_msg = ctk.CTkLabel(self.wu_card, text="", wraplength=400, justify="left", text_color=C.MUTED)
        self.lbl_wu_msg.pack(anchor="w", padx=18, pady=6)

        # Card 2: Windows Defender
        self.wd_card = ctk.CTkFrame(tab, corner_radius=12, fg_color=C.PANEL)
        self.wd_card.grid(row=1, column=1, padx=(8, 16), pady=(4, 8), sticky="nsew")

        self.lbl_wd_title = ctk.CTkLabel(
            self.wd_card, text="", font=ctk.CTkFont(size=16, weight="bold"), text_color=C.ACCENT
        )
        self.lbl_wd_title.pack(anchor="w", padx=18, pady=(14, 4))

        self.lbl_wd_status_badge = ctk.CTkLabel(
            self.wd_card, text="", corner_radius=8, padx=12, pady=4, fg_color=C.ROW, font=ctk.CTkFont(weight="bold")
        )
        self.lbl_wd_status_badge.pack(anchor="w", padx=18, pady=4)

        self.lbl_wd_desc = ctk.CTkLabel(self.wd_card, text="", wraplength=400, justify="left", text_color=C.TEXT2)
        self.lbl_wd_desc.pack(anchor="w", padx=18, pady=6)

        wd_btns = ctk.CTkFrame(self.wd_card, fg_color="transparent")
        wd_btns.pack(fill="x", padx=18, pady=8)

        self.btn_wd_disable = ctk.CTkButton(
            wd_btns, height=36, fg_color=C.DANGER, hover_color=C.DANGER_H, command=lambda: self.action_windows_defender(False)
        )
        self.btn_wd_disable.pack(side="left", padx=(0, 10))

        self.btn_wd_enable = ctk.CTkButton(
            wd_btns, height=36, fg_color=C.GOOD, hover_color=C.GOOD_H, command=lambda: self.action_windows_defender(True)
        )
        self.btn_wd_enable.pack(side="left")

        self.btn_wd_tamper = ctk.CTkButton(
            self.wd_card,
            height=34,
            fg_color="#d97706",
            hover_color="#b45309",
            command=self.action_open_defender_settings,
        )
        self.btn_wd_tamper.pack(anchor="w", padx=18, pady=(2, 6))

        self.lbl_wd_msg = ctk.CTkLabel(self.wd_card, text="", wraplength=400, justify="left", text_color=C.MUTED)
        self.lbl_wd_msg.pack(anchor="w", padx=18, pady=6)

        # Card 3: Quick System & Network Repair (Full Width Bottom)
        self.repair_card = ctk.CTkFrame(tab, corner_radius=12, fg_color=C.PANEL)
        self.repair_card.grid(row=2, column=0, columnspan=2, padx=16, pady=(4, 14), sticky="ew")

        self.lbl_repair_title = ctk.CTkLabel(
            self.repair_card, text="", font=ctk.CTkFont(size=16, weight="bold"), text_color=C.ACCENT
        )
        self.lbl_repair_title.pack(anchor="w", padx=18, pady=(12, 2))

        self.lbl_repair_desc = ctk.CTkLabel(
            self.repair_card, text="", text_color=C.TEXT2, font=ctk.CTkFont(size=12)
        )
        self.lbl_repair_desc.pack(anchor="w", padx=18, pady=(0, 8))

        rep_btns = ctk.CTkFrame(self.repair_card, fg_color="transparent")
        rep_btns.pack(fill="x", padx=18, pady=(0, 8))

        self.btn_net_reset = ctk.CTkButton(
            rep_btns, height=36, fg_color=C.PRIMARY, hover_color=C.PRIMARY_H, command=self.action_network_reset
        )
        self.btn_net_reset.pack(side="left", padx=(0, 10))

        self.btn_sfc_scan = ctk.CTkButton(
            rep_btns, height=36, fg_color="#7c3aed", hover_color="#6d28d9", command=self.action_sfc_scan
        )
        self.btn_sfc_scan.pack(side="left", padx=(0, 10))

        self.btn_restart_exp = ctk.CTkButton(
            rep_btns, height=36, fg_color="#0d9488", hover_color="#0f766e", command=self.action_restart_explorer
        )
        self.btn_restart_exp.pack(side="left")

        self.lbl_repair_msg = ctk.CTkLabel(self.repair_card, text="", text_color=C.OK, wraplength=880)
        self.lbl_repair_msg.pack(anchor="w", padx=18, pady=(0, 10))

    # --- Tab 8: Settings & Software Updates (NEW) ---
    def _build_settings_tab(self) -> None:
        tab = self.tabs["tab_settings"]
        tab.grid_columnconfigure(0, weight=1)
        tab.grid_rowconfigure(0, weight=1)

        scroll = ctk.CTkScrollableFrame(tab, fg_color="transparent", corner_radius=0)
        scroll.grid(row=0, column=0, sticky="nsew")

        def make_card(title_attr: str) -> ctk.CTkFrame:
            frame = ctk.CTkFrame(scroll, corner_radius=12, fg_color=C.PANEL)
            frame.pack(fill="x", padx=10, pady=(6, 8))
            lbl = ctk.CTkLabel(frame, text="", font=ctk.CTkFont(size=15, weight="bold"), text_color=C.ACCENT)
            lbl.pack(anchor="w", padx=18, pady=(14, 6))
            setattr(self, title_attr, lbl)
            return frame

        # ---- General ----
        gen = make_card("lbl_set_general")
        self.var_autostart = ctk.BooleanVar(value=False)
        self.sw_autostart = ctk.CTkSwitch(gen, text="", variable=self.var_autostart, command=self.on_toggle_autostart)
        self.sw_autostart.pack(anchor="w", padx=20, pady=6)
        self.var_autoclean = ctk.BooleanVar(value=bool(self.config_data.get("auto_clean", False)))
        self.sw_autoclean = ctk.CTkSwitch(gen, text="", variable=self.var_autoclean, command=self.on_toggle_autoclean)
        self.sw_autoclean.pack(anchor="w", padx=20, pady=(6, 16))

        # ---- Software Updates ----
        upd = make_card("lbl_set_updates")
        self.lbl_upd_version = ctk.CTkLabel(upd, text="", text_color=C.TEXT2, font=ctk.CTkFont(size=13, weight="bold"))
        self.lbl_upd_version.pack(anchor="w", padx=20, pady=(0, 8))

        self.var_upd_auto = ctk.BooleanVar(value=bool(self.config_data.get("auto_update", True)))
        self.sw_upd_auto = ctk.CTkSwitch(upd, text="", variable=self.var_upd_auto, command=self.on_toggle_upd_auto)
        self.sw_upd_auto.pack(anchor="w", padx=20, pady=5)
        self.var_upd_auto_install = ctk.BooleanVar(value=bool(self.config_data.get("auto_install_hidden", True)))
        self.sw_upd_auto_install = ctk.CTkSwitch(
            upd, text="", variable=self.var_upd_auto_install, command=self.on_toggle_upd_auto_install
        )
        self.sw_upd_auto_install.pack(anchor="w", padx=20, pady=5)

        self.lbl_upd_url = ctk.CTkLabel(upd, text="", text_color=C.TEXT2)
        self.lbl_upd_url.pack(anchor="w", padx=20, pady=(10, 2))
        url_row = ctk.CTkFrame(upd, fg_color="transparent")
        url_row.pack(fill="x", padx=20, pady=(0, 6))
        self.entry_upd_url = ctk.CTkEntry(url_row, height=34)
        self.entry_upd_url.pack(side="left", fill="x", expand=True, padx=(0, 8))
        saved_url = self.config_data.get("update_url", "") or DEFAULT_UPDATE_MANIFEST_URL
        if saved_url:
            self.entry_upd_url.insert(0, saved_url)
        self.btn_upd_save = ctk.CTkButton(
            url_row, width=110, height=34, fg_color=C.BTN2, hover_color=C.BTN2_H, command=self.action_save_update_url
        )
        self.btn_upd_save.pack(side="left")

        btn_row = ctk.CTkFrame(upd, fg_color="transparent")
        btn_row.pack(fill="x", padx=20, pady=(8, 4))
        self.btn_upd_check = ctk.CTkButton(
            btn_row, height=36, fg_color=C.PRIMARY, hover_color=C.PRIMARY_H,
            command=lambda: self.action_check_updates(manual=True),
        )
        self.btn_upd_check.pack(side="left", padx=(0, 10))
        self.btn_upd_install = ctk.CTkButton(
            btn_row, height=36, fg_color=C.GOOD, hover_color=C.GOOD_H, state="disabled",
            command=self.install_staged_update,
        )
        self.btn_upd_install.pack(side="left")

        self.upd_progress = ctk.CTkProgressBar(upd, height=8)
        self.upd_progress.set(0)
        self.upd_progress.pack(fill="x", padx=20, pady=(8, 4))
        self.lbl_upd_status = ctk.CTkLabel(upd, text="", wraplength=760, justify="left", anchor="w", text_color=C.MUTED)
        self.lbl_upd_status.pack(anchor="w", padx=20, pady=(2, 2))
        self.lbl_upd_notes = ctk.CTkLabel(upd, text="", wraplength=760, justify="left", anchor="w", text_color=C.TEXT2)
        self.lbl_upd_notes.pack(anchor="w", padx=20, pady=(0, 16))

        # ---- About & Diagnostics ----
        about = make_card("lbl_set_about")
        self.lbl_about_body = ctk.CTkLabel(
            about, text="", justify="left", anchor="w", wraplength=760, text_color=C.TEXT2,
            font=ctk.CTkFont(family="Consolas", size=12),
        )
        self.lbl_about_body.pack(anchor="w", padx=20, pady=(0, 8))
        about_btns = ctk.CTkFrame(about, fg_color="transparent")
        about_btns.pack(fill="x", padx=20, pady=(0, 16))
        self.btn_open_logs = ctk.CTkButton(
            about_btns, height=34, fg_color=C.BTN2, hover_color=C.BTN2_H,
            command=lambda: self._open_path(LOG_FILE, select=True),
        )
        self.btn_open_logs.pack(side="left", padx=(0, 10))
        self.btn_open_config = ctk.CTkButton(
            about_btns, height=34, fg_color=C.BTN2, hover_color=C.BTN2_H,
            command=lambda: self._open_path(CONFIG_DIR),
        )
        self.btn_open_config.pack(side="left")

    def _apply_settings_language(self) -> None:
        self.lbl_set_general.configure(text=self.tr("set_general"))
        self.sw_autostart.configure(text=self.tr("switch_autostart"))
        self.sw_autoclean.configure(text=self.tr("switch_autoclean"))

        self.lbl_set_updates.configure(text=self.tr("set_updates"))
        self.lbl_upd_version.configure(
            text=self.txt(f"Installed version: v{APP_VERSION}", f"الإصدار المثبّت: v{APP_VERSION}")
        )
        self.sw_upd_auto.configure(text=self.tr("upd_auto"))
        self.sw_upd_auto_install.configure(text=self.tr("upd_auto_install"))
        self.lbl_upd_url.configure(text=self.tr("upd_url_label"))
        self.entry_upd_url.configure(placeholder_text=self.tr("upd_url_placeholder"))
        self.btn_upd_save.configure(text=self.tr("upd_btn_save"))
        self.btn_upd_check.configure(text=self.tr("upd_btn_check"))
        self.btn_upd_install.configure(text=self.tr("upd_btn_install"))
        if not self.lbl_upd_status.cget("text"):
            self.lbl_upd_status.configure(text=self.tr("upd_status_idle"))

        self.btn_banner_install.configure(text=self.tr("upd_btn_install"))
        self.btn_banner_later.configure(text=self.tr("upd_btn_later"))
        self._refresh_update_texts()

        self.lbl_set_about.configure(text=self.tr("set_about"))
        self.btn_open_logs.configure(text=self.tr("btn_open_logs"))
        self.btn_open_config.configure(text=self.tr("btn_open_config"))
        self.lbl_about_body.configure(
            text=(
                f"{APP_NAME}  v{APP_VERSION}\n"
                f"{self.txt('Config', 'الإعدادات')}: {CONFIG_DIR}\n"
                f"{self.txt('Log file', 'ملف السجل')}: {LOG_FILE}\n"
                f"{self.txt('Running from', 'مسار التشغيل')}: {get_install_target()}"
            )
        )

    def _open_path(self, path: str, select: bool = False) -> None:
        try:
            if select and os.path.exists(path):
                subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
            else:
                os.makedirs(path if not select else os.path.dirname(path), exist_ok=True)
                os.startfile(path if not select else os.path.dirname(path))
        except Exception as e:
            messagebox.showerror("Open Error", str(e))


    # --------------------------------------------------------------------------
    # Instant Bilingual Switch
    # --------------------------------------------------------------------------
    def apply_language(self) -> None:
        self.title(f"{self.tr('app_title')}  •  v{APP_VERSION}")
        self.lbl_header_title.configure(text=self.tr("header_title"))
        self.lbl_header_sub.configure(text=self.tr("header_sub"))
        self.lbl_admin_badge.configure(text=self.tr("badge_admin") if is_admin() else self.tr("badge_standard"))
        self.btn_lang.configure(text=self.tr("lang_btn"))
        self._update_gamemode_badge()
        for key, btn in self.nav_buttons.items():
            btn.configure(text=self.tr(key))
        self.lbl_page_title.configure(text=self.tr(self.current_page))
        self._apply_settings_language()

        # Performance Sidebar & Graph Labels
        nav_map = {"cpu": "nav_cpu", "ram": "nav_ram", "disk": "nav_disk", "net": "nav_net", "gpu": "nav_gpu"}
        for k, t_key in nav_map.items():
            self.perf_nav_buttons[k][1].configure(text=self.tr(t_key))

        self.lbl_graph_60s.configure(text=self.tr("graph_60s"))
        self.lbl_graph_0s.configure(text=self.tr("graph_0s"))
        self.lbl_ram_alert.configure(text=self.tr("ram_alert_high"))
        self.lbl_sys_info_title.configure(text=self.tr("sys_info"))
        self.btn_copy_specs.configure(text=self.tr("btn_copy_specs"))
        self.btn_export_specs.configure(text=self.tr("btn_export_specs"))

        self.lbl_quick_actions.configure(text=self.tr("quick_actions"))
        self.btn_quick_boost.configure(text=self.tr("btn_quick_boost"))
        self.btn_quick_clean.configure(text=self.tr("btn_quick_clean"))
        self.btn_power_high.configure(text=self.tr("btn_power_high"))
        self.btn_power_bal.configure(text=self.tr("btn_power_bal"))
        if not self.lbl_dash_status.cget("text"):
            self.lbl_dash_status.configure(text=self.tr("status_ready"))

        # Cleaner
        self.lbl_cleaner_title.configure(text=self.tr("cleaner_title"))
        self.chk_user_temp.configure(text=self.tr("chk_user_temp"))
        self.chk_win_temp.configure(text=self.tr("chk_win_temp"))
        self.chk_prefetch.configure(text=self.tr("chk_prefetch"))
        self.chk_recycle.configure(text=self.tr("chk_recycle"))
        self.chk_browsers.configure(text=self.tr("chk_browsers"))
        self.btn_scan_junk.configure(text=self.tr("btn_scan_junk"))
        self.btn_clean_junk.configure(text=self.tr("btn_clean_junk"))
        self.btn_flush_dns.configure(text=self.tr("btn_flush_dns"))
        if not self.lbl_cleaner_status.cget("text"):
            self.lbl_cleaner_status.configure(text=self.tr("cleaner_idle"))

        # RAM Booster Tab
        self.lbl_ram_tab_title.configure(text=self.tr("ram_tab_title"))
        self.btn_boost_ram.configure(text=self.tr("btn_boost_ram"))
        self.btn_refresh_procs.configure(text=self.tr("btn_refresh_procs"))
        if not self.lbl_ram_status.cget("text"):
            self.lbl_ram_status.configure(text=self.tr("ram_idle"))

        # Startup
        self.lbl_startup_title.configure(text=self.tr("startup_title"))
        self.btn_refresh_startup.configure(text=self.tr("btn_refresh_startup"))
        self.lbl_startup_hint.configure(text=self.tr("startup_hint"))

        # Game Mode
        self.lbl_gm_title.configure(text=self.tr("gm_title"))
        self.lbl_gm_desc.configure(text=self.tr("gm_desc"))
        self.sw_gamemode.configure(text=self.tr("gm_switch"))
        self.entry_gm_proc.configure(placeholder_text=self.tr("gm_add_placeholder"))
        self.btn_gm_add.configure(text=self.tr("gm_btn_add"))
        self._update_gamemode_status_label()
        self._render_game_process_list()

        # Large Files
        self.lbl_lf_title.configure(text=self.tr("lf_title"))
        self.lbl_lf_drive.configure(text=self.tr("lf_drive"))
        self.btn_lf_scan.configure(text=self.tr("lf_btn_scan"))
        if not self.is_scanning_large_files:
            self.lbl_lf_status.configure(text=self.tr("lf_idle"))
        self._render_large_files_list()

        # System Control & Repair
        self.lbl_sc_title.configure(text=self.tr("sc_title"))
        self.lbl_wu_title.configure(text=self.tr("wu_card_title"))
        self.lbl_wu_desc.configure(text=self.tr("wu_desc"))
        self.btn_wu_disable.configure(text=self.tr("wu_btn_disable"))
        self.btn_wu_enable.configure(text=self.tr("wu_btn_enable"))
        self.lbl_wd_title.configure(text=self.tr("wd_card_title"))
        self.lbl_wd_desc.configure(text=self.tr("wd_desc"))
        self.btn_wd_disable.configure(text=self.tr("wd_btn_disable"))
        self.btn_wd_enable.configure(text=self.tr("wd_btn_enable"))
        self.btn_wd_tamper.configure(text=self.tr("wd_btn_tamper"))

        self.lbl_repair_title.configure(text=self.tr("repair_card_title"))
        self.lbl_repair_desc.configure(text=self.tr("repair_desc"))
        self.btn_net_reset.configure(text=self.tr("btn_net_reset"))
        self.btn_sfc_scan.configure(text=self.tr("btn_sfc_scan"))
        self.btn_restart_exp.configure(text=self.tr("btn_restart_exp"))

        # Re-render dynamic lists cleanly
        self._refresh_top_processes()
        self._refresh_startup_list()
        self._refresh_system_control_status()

    # --------------------------------------------------------------------------
    # Hardware Specs Loader, Clipboard Copy & TXT Export
    # --------------------------------------------------------------------------
    def _load_hardware_specs_async(self) -> None:
        def worker():
            self.hw_specs = fetch_hardware_specs()

        threading.Thread(target=worker, daemon=True).start()

    def action_copy_specs_clipboard(self) -> None:
        if not self.latest_specs_report_text:
            return
        try:
            self.clipboard_clear()
            self.clipboard_append(self.latest_specs_report_text)
            self.update()
            self.lbl_dash_status.configure(text=self.tr("specs_copied_msg"))
        except Exception as e:
            messagebox.showerror("Clipboard Error", str(e))

    def action_export_specs_txt(self) -> None:
        if not self.latest_specs_report_text:
            return
        file_path = filedialog.asksaveasfilename(
            defaultextension=".txt",
            filetypes=[("Text Files", "*.txt")],
            initialfile="PC_Hardware_Specs_Report.txt",
        )
        if not file_path:
            return
        try:
            with open(file_path, "w", encoding="utf-8") as f:
                f.write(f"=== {APP_NAME} — Hardware & System Report ===\n\n")
                f.write(self.latest_specs_report_text + "\n")
            msg = self.txt(f"✅ Saved report to {os.path.basename(file_path)}", f"✅ تم حفظ التقرير في {os.path.basename(file_path)}")
            self.lbl_dash_status.configure(text=msg)
        except Exception as e:
            messagebox.showerror("Export Error", str(e))

    # --------------------------------------------------------------------------
    # Background Threads (Task-Manager Telemetry, Game Mode, Auto-Clean)
    # --------------------------------------------------------------------------
    def _start_background_threads(self) -> None:
        threading.Thread(target=self._telemetry_loop, daemon=True).start()
        threading.Thread(target=self._game_mode_monitor_loop, daemon=True).start()
        threading.Thread(target=self._auto_clean_loop, daemon=True).start()
        threading.Thread(target=self._update_loop, daemon=True).start()

    def _telemetry_loop(self) -> None:
        psutil.cpu_percent(interval=None)
        prev_net = psutil.net_io_counters()
        prev_disk_io = psutil.disk_io_counters()
        prev_time = time.time()
        tick = 0
        thread_count = 0
        gpu_supported = None  # None = unknown, True = nvidia-smi works, False = not available
        gpu_fail = 0
        gpu_last = 0.0
        gpu_val = None

        while not self.stop_event.is_set():
            try:
                cpu = psutil.cpu_percent(interval=1.0)
                now = time.time()
                dt = max(0.1, now - prev_time)

                # Network throughput
                net = psutil.net_io_counters()
                dl_speed = max(0.0, (net.bytes_recv - prev_net.bytes_recv) / dt)
                ul_speed = max(0.0, (net.bytes_sent - prev_net.bytes_sent) / dt)
                prev_net = net

                # Disk throughput activity % (scaled against 100 MB/s baseline for graph visualization)
                disk_io = psutil.disk_io_counters()
                if disk_io and prev_disk_io:
                    rw_bytes = (disk_io.read_bytes - prev_disk_io.read_bytes) + (
                        disk_io.write_bytes - prev_disk_io.write_bytes
                    )
                    disk_active_pct = min(100.0, (rw_bytes / dt) / (100 * 1024 * 1024) * 100.0)
                else:
                    disk_active_pct = 0.0
                prev_disk_io = disk_io
                prev_time = now

                # Network graph percentage (scaled against 10 MB/s baseline)
                net_pct = min(100.0, ((dl_speed + ul_speed) / (10 * 1024 * 1024)) * 100.0)

                ram = psutil.virtual_memory()
                freq = psutil.cpu_freq()
                cur_ghz = f"{freq.current / 1000.0:.2f} GHz" if freq and freq.current else "N/A"

                # Push to 60s history deques
                self.hist_cpu.append(cpu)
                self.hist_ram.append(ram.percent)
                self.hist_disk.append(disk_active_pct)
                self.hist_net.append(net_pct)
                # Real NVIDIA GPU load when nvidia-smi exists; otherwise a labelled estimate
                if gpu_supported is not False and (now - gpu_last) >= 2.0:
                    gpu_last = now
                    v = read_nvidia_gpu_usage()
                    if v is None:
                        gpu_fail += 1
                        if gpu_fail >= 2 and gpu_val is None:
                            gpu_supported = False
                    else:
                        gpu_supported = True
                        gpu_val = v
                gpu_real = gpu_val is not None
                self.hist_gpu.append(gpu_val if gpu_real else min(100.0, cpu * 0.25))

                # Process & Thread counts
                proc_count = len(psutil.pids())
                tick += 1
                if tick % 5 == 1:  # the thread total is expensive - refresh it every 5 seconds only
                    total_threads = 0
                    for p in psutil.process_iter(["num_threads"]):
                        try:
                            total_threads += p.info.get("num_threads") or 0
                        except Exception:
                            pass
                    thread_count = total_threads

                # Uptime formatted as HH:MM:SS
                uptime_sec = int(time.time() - psutil.boot_time())
                hrs, rem = divmod(uptime_sec, 3600)
                mins, secs = divmod(rem, 60)
                uptime_hms = f"{hrs:02d}:{mins:02d}:{secs:02d}"

                # Partitions summary
                part_summaries = []
                for part in psutil.disk_partitions(all=False):
                    try:
                        u = psutil.disk_usage(part.mountpoint)
                        part_summaries.append(f"{part.mountpoint.rstrip(chr(92))} {u.percent:.0f}% ({format_bytes(u.free)} free)")
                    except Exception:
                        pass
                partitions_line = "  |  ".join(part_summaries[:4]) or f"{SYSTEM_DRIVE} N/A"

                # SMART Disks summary
                smart_items = self.hw_specs.get("disks_smart") or []
                if smart_items:
                    smart_str = " | ".join(
                        f"{d.get('name', 'Disk')} [{d.get('media', '')}]: {d.get('health', 'OK')}"
                        for d in smart_items[:3]
                    )
                else:
                    smart_str = "Healthy (Standard)"

                win_ver = sys.getwindowsversion()
                win_label = "Windows 11" if win_ver.build >= 22000 else f"Windows {win_ver.major}"

                ram_count = self.hw_specs.get("ram_count", 0)
                ram_details = self.hw_specs.get("ram_details", "")
                ram_speed_tag = f" @ {self.hw_specs['ram_speed']}" if self.hw_specs.get("ram_speed") else ""

                if ram_count > 0 and ram_details:
                    ram_sticks_en = f" | {ram_count} Sticks ({ram_details})"
                    ram_sticks_ar = f" | عدد {ram_count} رامة ({ram_details})"
                else:
                    ram_sticks_en = ram_speed_tag
                    ram_sticks_ar = ram_speed_tag

                # Detailed Hardware Overview Text (Motherboard, BIOS, CPU, RAM, GPU, SMART)
                info_en = (
                    f"🪟 OS: {win_label} (Build {win_ver.build})   |   🛡️ Mode: {'Administrator' if is_admin() else 'Standard'}\n"
                    f"🔌 Motherboard: {self.hw_specs['board']}\n"
                    f"🧬 BIOS: {self.hw_specs['bios']}\n"
                    f"⚙️ CPU: {self.hw_specs['cpu_name']} ({psutil.cpu_count(logical=False)}C / {psutil.cpu_count(logical=True)}T)\n"
                    f"🧠 RAM: {format_bytes(ram.used)} / {format_bytes(ram.total)}{ram_sticks_en} (Free: {format_bytes(ram.available)})\n"
                    f"🎮 GPU: {self.hw_specs['gpu_name']}\n"
                    f"🩺 Disk Health (SMART): {smart_str}"
                )
                info_ar = (
                    f"🪟 النظام: {win_label} (بناء {win_ver.build})   |   🛡️ الصلاحية: {'مدير النظام' if is_admin() else 'قياسي'}\n"
                    f"🔌 اللوحة الأم (Motherboard): {self.hw_specs['board']}\n"
                    f"🧬 البيوس (BIOS): {self.hw_specs['bios']}\n"
                    f"⚙️ المعالج: {self.hw_specs['cpu_name']} ({psutil.cpu_count(logical=False)} أنوية / {psutil.cpu_count(logical=True)} خيوط)\n"
                    f"🧠 الرامات: {format_bytes(ram.used)} / {format_bytes(ram.total)}{ram_sticks_ar} (متاح: {format_bytes(ram.available)})\n"
                    f"🎮 كرت الشاشة: {self.hw_specs['gpu_name']}\n"
                    f"🩺 صحة الأقراص (SMART): {smart_str}"
                )
                self.latest_specs_report_text = info_ar if self.lang == "ar" else info_en

                # Build Active Graph Title, Model & Bottom Task-Manager Stats
                sel = self.selected_perf_metric
                if sel == "cpu":
                    g_title = self.txt("CPU", "المعالج (CPU)")
                    g_model = self.hw_specs["cpu_name"]
                    g_stats = (
                        f"Utilization: {cpu:.0f}%   |   Speed: {cur_ghz}   |   "
                        f"Processes: {proc_count}   |   Threads: {thread_count}   |   Up time: {uptime_hms}"
                    )
                elif sel == "ram":
                    g_title = self.txt("Memory (RAM)", "الذاكرة (RAM)")
                    g_model = f"{format_bytes(ram.total)}{ram_sticks_en}"
                    g_stats = (
                        f"In use: {format_bytes(ram.used)} ({ram.percent:.0f}%)   |   "
                        f"Available: {format_bytes(ram.available)}   |   Cached: {format_bytes(getattr(ram, 'cached', 0))}"
                    )
                elif sel == "disk":
                    g_title = self.txt("Disks & Storage", "الأقراص والتخزين")
                    g_model = smart_str
                    g_stats = f"Active: {disk_active_pct:.0f}%   |   Partitions: {partitions_line}"
                elif sel == "net":
                    g_title = self.txt("Ethernet / Network", "الشبكة والإنترنت")
                    g_model = "Active Network Interfaces"
                    g_stats = (
                        f"Receive (Download): {format_bytes(dl_speed)}/s   |   "
                        f"Send (Upload): {format_bytes(ul_speed)}/s"
                    )
                else:
                    g_title = self.txt("GPU 0", "كرت الشاشة (GPU)")
                    g_model = self.hw_specs["gpu_name"]
                    g_stats = (
                        f"3D / Compute Activity: {'' if gpu_real else '~'}{self.hist_gpu[-1]:.0f}%"
                        f"{'' if gpu_real else ' (estimated)'}   |   Driver: WDDM Active"
                    )

                ram_summary_en = f"🧠 Used: {format_bytes(ram.used)} / {format_bytes(ram.total)} ({ram.percent:.1f}%)"
                ram_summary_ar = f"🧠 المستخدم: {format_bytes(ram.used)} / {format_bytes(ram.total)} ({ram.percent:.1f}%)"

                high_ram = ram.percent > 85.0
                if high_ram and (now - self.last_ram_alert_ts) > 300:
                    self.last_ram_alert_ts = now
                    self._notify_tray(
                        "⚠️ High RAM Alert",
                        f"Memory usage is at {ram.percent:.1f}%. Consider boosting RAM.",
                    )

                def _ui_update():
                    # Update left sidebar live sublabels
                    self.perf_nav_sublabels["cpu"].configure(text=f"{cpu:.0f}%  {cur_ghz}")
                    self.perf_nav_sublabels["ram"].configure(
                        text=f"{ram.used / (1024**3):.1f}/{ram.total / (1024**3):.1f} GB ({ram.percent:.0f}%)"
                    )
                    self.perf_nav_sublabels["disk"].configure(text=f"{disk_active_pct:.0f}%  ({SYSTEM_DRIVE})")
                    self.perf_nav_sublabels["net"].configure(
                        text=f"↓{format_bytes(dl_speed)}/s  ↑{format_bytes(ul_speed)}/s"
                    )
                    self.perf_nav_sublabels["gpu"].configure(text=f"{self.hw_specs['gpu_name'][:20]}")

                    # Update right graph panel
                    self.lbl_graph_title.configure(text=g_title)
                    self.lbl_graph_hw_model.configure(text=g_model)
                    self.lbl_graph_stats.configure(text=g_stats)
                    self.lbl_statusbar_left.configure(text=f"CPU {cpu:.0f}%   •   RAM {ram.percent:.0f}%")
                    if self.current_page == "tab_dashboard":
                        self._draw_perf_graph()

                    if high_ram:
                        self.lbl_ram_alert.grid(row=1, column=0, padx=6, pady=(0, 4), sticky="ew")
                    else:
                        self.lbl_ram_alert.grid_forget()

                    self.lbl_sys_info_body.configure(text=info_ar if self.lang == "ar" else info_en)
                    self.lbl_ram_summary.configure(text=ram_summary_ar if self.lang == "ar" else ram_summary_en)

                self.ui(_ui_update)
            except Exception:
                log.exception("telemetry loop error")
                time.sleep(1.5)

    # --------------------------------------------------------------------------
    # Auto Game Mode Monitor (3-Second Interval)
    # --------------------------------------------------------------------------
    def _game_mode_monitor_loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                enabled = bool(self.config_data.get("auto_game_mode", False))
                targets = {p.strip().lower() for p in self.config_data.get("game_processes", []) if p.strip()}

                if enabled and targets:
                    found_now = {}
                    for proc in psutil.process_iter(["pid", "name"]):
                        try:
                            pname = (proc.info.get("name") or "").lower()
                            if pname in targets:
                                found_now[proc.info["pid"]] = proc
                        except Exception:
                            pass

                    if found_now:
                        newly_seen = set(found_now.keys()) - self.active_games_detected
                        if not self.game_mode_active_now:
                            self.game_mode_active_now = True
                            empty_all_working_sets()
                            self._enter_game_power()
                            names_str = ", ".join({p.info["name"] for p in found_now.values() if p.info.get("name")})
                            self._notify_tray(
                                "🔥 Auto Game Mode Activated",
                                f"Boosted: {names_str} (HIGH Priority + High Performance)",
                            )

                        for pid in newly_seen:
                            try:
                                found_now[pid].nice(psutil.HIGH_PRIORITY_CLASS)
                            except Exception:
                                pass

                        self.active_games_detected = set(found_now.keys())
                        self.ui(self._update_gamemode_badge)
                        self.ui(self._update_gamemode_status_label)
                    else:
                        if self.game_mode_active_now:
                            self.game_mode_active_now = False
                            self.active_games_detected.clear()
                            self._restore_power_plan()
                            self._notify_tray(
                                "🎮 Auto Game Mode Deactivated",
                                "Game closed. Restored Balanced Power Plan.",
                            )
                            self.ui(self._update_gamemode_badge)
                            self.ui(self._update_gamemode_status_label)
                else:
                    if self.game_mode_active_now:
                        self.game_mode_active_now = False
                        self.active_games_detected.clear()
                        self._restore_power_plan()
                        self.ui(self._update_gamemode_badge)
                        self.ui(self._update_gamemode_status_label)
            except Exception:
                pass
            self.stop_event.wait(3.0)

    def _enter_game_power(self) -> None:
        current = get_active_power_scheme()
        if current:
            self.prev_power_guid = current  # remember the user's plan so we can put it back
        activate_power_plan(POWER_HIGH_PERF)

    def _restore_power_plan(self) -> None:
        target = self.prev_power_guid or POWER_BALANCED
        ok, _ = activate_power_plan(target)
        if not ok and target != POWER_BALANCED:
            activate_power_plan(POWER_BALANCED)
        self.prev_power_guid = ""

    def _update_gamemode_badge(self) -> None:
        if self.game_mode_active_now:
            self.lbl_gamemode_badge.configure(
                text=self.tr("game_badge_on"), fg_color="#14532d", text_color=C.OK
            )
        else:
            self.lbl_gamemode_badge.configure(
                text=self.tr("game_badge_off"), fg_color=C.ROW, text_color=C.MUTED
            )

    def _update_gamemode_status_label(self) -> None:
        if not self.config_data.get("auto_game_mode", False):
            self.lbl_gm_status.configure(text=self.tr("gm_status_waiting"), text_color=C.MUTED)
        elif self.game_mode_active_now:
            msg = self.txt(
                f"🔥 ACTIVE: Boosting {len(self.active_games_detected)} game process(es)!",
                f"🔥 نشط: جاري تسريع {len(self.active_games_detected)} عملية ألعاب!",
            )
            self.lbl_gm_status.configure(text=msg, text_color=C.OK)
        else:
            self.lbl_gm_status.configure(text=self.tr("gm_status_watching"), text_color=C.ACCENT)

    def on_toggle_gamemode(self) -> None:
        self.config_data["auto_game_mode"] = bool(self.var_gamemode.get())
        self._save_config()
        self._update_gamemode_status_label()
        self._update_gamemode_badge()

    def action_add_game_proc(self) -> None:
        name = self.entry_gm_proc.get().strip()
        if not name:
            return
        if not name.lower().endswith(".exe"):
            name += ".exe"
        procs = self.config_data.get("game_processes", [])
        if name.lower() not in [p.lower() for p in procs]:
            procs.append(name)
            self.config_data["game_processes"] = procs
            self._save_config()
            self._render_game_process_list()
        self.entry_gm_proc.delete(0, "end")

    def _remove_game_proc(self, proc_name: str) -> None:
        self.config_data["game_processes"] = [
            p for p in self.config_data.get("game_processes", []) if p != proc_name
        ]
        self._save_config()
        self._render_game_process_list()

    def _render_game_process_list(self) -> None:
        for child in self.gm_scroll.winfo_children():
            child.destroy()
        for proc_name in self.config_data.get("game_processes", []):
            row = ctk.CTkFrame(self.gm_scroll, fg_color=C.ROW, corner_radius=8)
            row.pack(fill="x", padx=8, pady=4)
            ctk.CTkLabel(row, text=f"🎮 {proc_name}", font=ctk.CTkFont(size=13, weight="bold")).pack(
                side="left", padx=12, pady=8
            )
            ctk.CTkButton(
                row,
                text=self.tr("gm_btn_remove"),
                width=105,
                height=28,
                fg_color=C.DANGER,
                hover_color=C.DANGER_H,
                command=lambda n=proc_name: self._remove_game_proc(n),
            ).pack(side="right", padx=10, pady=6)

    # --------------------------------------------------------------------------
    # Auto-Start (--minimized) & Auto-Clean Background
    # --------------------------------------------------------------------------
    def _get_launch_parts(self) -> tuple[str, str]:
        """(executable, arguments) used for start-with-Windows."""
        if getattr(sys, "frozen", False):
            return sys.executable, "--minimized"
        exe = sys.executable
        pyw = os.path.join(os.path.dirname(exe), "pythonw.exe")
        if os.path.exists(pyw):
            exe = pyw
        return exe, f'"{get_install_target()}" --minimized'

    def _sync_autostart_switch(self) -> None:
        def worker():
            enabled = autostart_is_enabled()
            self.ui(self.var_autostart.set, enabled)

        threading.Thread(target=worker, daemon=True).start()

    def on_toggle_autostart(self) -> None:
        enable = bool(self.var_autostart.get())
        exe, args = self._get_launch_parts()

        def worker():
            ok, err = autostart_set(enable, exe, args)
            if not ok:
                self.ui(lambda: messagebox.showerror("Auto-Start Error", err))
            self.ui(self._sync_autostart_switch)

        threading.Thread(target=worker, daemon=True).start()

    def on_toggle_autoclean(self) -> None:
        self.config_data["auto_clean"] = bool(self.var_autoclean.get())
        self._save_config()

    def _auto_clean_loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                if self.config_data.get("auto_clean", False):
                    now = time.time()
                    ram_pct = psutil.virtual_memory().percent
                    elapsed = now - self.last_autoclean_ts
                    high_ram_trigger = ram_pct > 85.0 and (self.last_autoclean_ts == 0.0 or elapsed >= 1800)
                    daily_trigger = self.last_autoclean_ts > 0.0 and elapsed >= 86400

                    if high_ram_trigger or daily_trigger:
                        self.last_autoclean_ts = now
                        empty_all_working_sets()
                        temp_dir = os.environ.get("TEMP", "")
                        if temp_dir and os.path.isdir(temp_dir):
                            self._clean_folder_silent(temp_dir)
                        self._notify_tray(
                            "🤖 Auto-Clean Completed",
                            f"RAM ({ram_pct:.1f}%) & Temp files cleaned automatically.",
                        )
                    elif self.last_autoclean_ts == 0.0:
                        self.last_autoclean_ts = now
            except Exception:
                pass
            self.stop_event.wait(30.0)

    # --------------------------------------------------------------------------
    # Deep Cleaner & Flush DNS
    # --------------------------------------------------------------------------
    def _clean_folder_silent(self, folder_path: str) -> tuple[int, int]:
        freed_bytes = 0
        removed_files = 0
        if not folder_path or not os.path.exists(folder_path):
            return 0, 0
        for root, dirs, files in os.walk(folder_path, topdown=False):
            for name in files:
                fpath = os.path.join(root, name)
                try:
                    sz = os.path.getsize(fpath)
                    os.remove(fpath)
                    freed_bytes += sz
                    removed_files += 1
                except Exception:
                    pass
            for name in dirs:
                dpath = os.path.join(root, name)
                try:
                    os.rmdir(dpath)
                except Exception:
                    pass
        return freed_bytes, removed_files

    def _scan_folder_size(self, folder_path: str) -> tuple[int, int]:
        total_bytes = 0
        file_count = 0
        if not folder_path or not os.path.exists(folder_path):
            return 0, 0
        for root, _, files in os.walk(folder_path, topdown=False):
            for name in files:
                try:
                    total_bytes += os.path.getsize(os.path.join(root, name))
                    file_count += 1
                except Exception:
                    pass
        return total_bytes, file_count

    def _get_browser_cache_paths(self) -> list[tuple[str, str]]:
        paths = []
        local_app = os.environ.get("LOCALAPPDATA", "")
        if not local_app:
            return paths
        browsers = [
            ("Chrome", os.path.join(local_app, r"Google\Chrome\User Data")),
            ("Edge", os.path.join(local_app, r"Microsoft\Edge\User Data")),
        ]
        for b_name, user_data_dir in browsers:
            if not os.path.isdir(user_data_dir):
                continue
            profile_dirs = [os.path.join(user_data_dir, "Default")]
            profile_dirs.extend(glob.glob(os.path.join(user_data_dir, "Profile *")))
            for p_dir in profile_dirs:
                if not os.path.isdir(p_dir):
                    continue
                prof_label = os.path.basename(p_dir)
                for sub in ["Cache", "Code Cache"]:
                    target = os.path.join(p_dir, sub)
                    if os.path.isdir(target):
                        paths.append((f"🌐 {b_name} ({prof_label} - {sub})", target))
        return paths

    def _get_selected_clean_targets(self) -> list[tuple[str, str]]:
        targets = []
        if self.var_chk_user_temp.get():
            targets.append(("🗂️ User Temp", os.environ.get("TEMP", "")))
        if self.var_chk_win_temp.get():
            targets.append(("🪟 Windows Temp", os.path.join(SYSTEM_ROOT, "Temp")))
        if self.var_chk_prefetch.get():
            targets.append(("⚡ Prefetch", os.path.join(SYSTEM_ROOT, "Prefetch")))
        if self.var_chk_browsers.get():
            targets.extend(self._get_browser_cache_paths())
        return targets

    def action_scan_junk(self) -> None:
        self.lbl_cleaner_status.configure(text=self.txt("⏳ Scanning...", "⏳ جاري الفحص..."))
        self.txt_cleaner_log.delete("1.0", "end")

        def worker():
            total_b = 0
            total_f = 0
            lines = []
            for label, path in self._get_selected_clean_targets():
                b, f = self._scan_folder_size(path)
                total_b += b
                total_f += f
                lines.append(f"{label}: {f} files — {format_bytes(b)}")
            summary = self.txt(
                f"✅ Scan Complete: {total_f} files ({format_bytes(total_b)}) reclaimable.",
                f"✅ اكتمل الفحص: {total_f} ملف ({format_bytes(total_b)}) يمكن تنظيفها.",
            )
            self.ui(lambda: self._update_cleaner_ui(summary, "\n".join(lines)))

        threading.Thread(target=worker, daemon=True).start()

    def action_clean_junk(self) -> None:
        self.lbl_cleaner_status.configure(text=self.txt("⏳ Cleaning...", "⏳ جاري التنظيف..."))
        self.txt_cleaner_log.delete("1.0", "end")

        def worker():
            total_b = 0
            total_f = 0
            lines = []
            for label, path in self._get_selected_clean_targets():
                b, f = self._clean_folder_silent(path)
                total_b += b
                total_f += f
                lines.append(f"{label}: Cleaned {f} files — Freed {format_bytes(b)}")

            if self.var_chk_recycle.get():
                try:
                    shell32.SHEmptyRecycleBinW(None, None, 0x07)
                    lines.append("🗑️ [Recycle Bin] Emptied successfully.")
                except Exception as e:
                    lines.append(f"🗑️ [Recycle Bin] Error: {e}")

            summary = self.txt(
                f"✅ Cleanup Complete: Freed {format_bytes(total_b)} ({total_f} files).",
                f"✅ اكتمل التنظيف: تم تحرير {format_bytes(total_b)} ({total_f} ملف).",
            )
            self.ui(lambda: self._update_cleaner_ui(summary, "\n".join(lines)))

        threading.Thread(target=worker, daemon=True).start()

    def action_flush_dns(self) -> None:
        self.lbl_cleaner_status.configure(text=self.txt("⏳ Flushing DNS...", "⏳ جاري مسح كاش الـ DNS..."))

        def worker():
            rc, out, err = run_cmd(["ipconfig", "/flushdns"])
            status = (
                self.txt("✅ DNS Resolver Cache flushed successfully!", "✅ تم مسح كاش الـ DNS بنجاح!")
                if rc == 0
                else f"❌ Error: {err}"
            )
            self.ui(lambda: self._update_cleaner_ui(status, out or err))

        threading.Thread(target=worker, daemon=True).start()

    def action_quick_clean(self) -> None:
        def worker():
            b, f = self._clean_folder_silent(os.environ.get("TEMP", ""))
            msg = self.txt(
                f"✅ Quick Clean freed {format_bytes(b)} ({f} files).",
                f"✅ التنظيف السريع حرر {format_bytes(b)} ({f} ملف).",
            )
            self.ui(lambda: self.lbl_dash_status.configure(text=msg))
            self._notify_tray("🧹 Quick Clean", f"Freed {format_bytes(b)} from Temp.")

        threading.Thread(target=worker, daemon=True).start()

    def _update_cleaner_ui(self, status_text: str, log_text: str) -> None:
        self.lbl_cleaner_status.configure(text=status_text)
        self.txt_cleaner_log.delete("1.0", "end")
        self.txt_cleaner_log.insert("1.0", log_text)

    # --------------------------------------------------------------------------
    # RAM Booster & Top 20 Processes (with Protected Processes)
    # --------------------------------------------------------------------------
    def action_boost_ram(self) -> None:
        def worker():
            before = psutil.virtual_memory().used
            cleaned_count = empty_all_working_sets()
            time.sleep(0.3)
            after = psutil.virtual_memory().used
            freed = max(0, before - after)
            msg = self.txt(
                f"⚡ Boosted {cleaned_count} processes — Freed ~{format_bytes(freed)}!",
                f"⚡ تم ضغط {cleaned_count} عملية — تحرير ~{format_bytes(freed)}!",
            )
            self.ui(lambda: self.lbl_ram_status.configure(text=msg))
            self.ui(lambda: self.lbl_dash_status.configure(text=msg))
            self.ui(self._refresh_top_processes)

        threading.Thread(target=worker, daemon=True).start()

    def _refresh_top_processes(self) -> None:
        def worker():
            procs = []
            for p in psutil.process_iter(["pid", "name", "memory_info"]):
                try:
                    mem = p.info["memory_info"].rss if p.info.get("memory_info") else 0
                    procs.append((mem, p.info["pid"], p.info.get("name") or "Unknown"))
                except Exception:
                    pass
            procs.sort(reverse=True)
            top = procs[:20]
            self.ui(lambda: self._render_top_processes(top))

        threading.Thread(target=worker, daemon=True).start()

    def _render_top_processes(self, top_list) -> None:
        for child in self.proc_scroll.winfo_children():
            child.destroy()
        for mem, pid, name in top_list:
            row = ctk.CTkFrame(self.proc_scroll, fg_color=C.ROW, corner_radius=8)
            row.pack(fill="x", padx=6, pady=3)
            ctk.CTkLabel(row, text=f"🔹 {name} (PID: {pid})", font=ctk.CTkFont(size=13, weight="bold")).pack(
                side="left", padx=12, pady=7
            )

            is_protected = name.lower() in PROTECTED_PROCESSES or pid <= 4
            if is_protected:
                ctk.CTkButton(
                    row,
                    text=self.tr("btn_protected"),
                    width=105,
                    height=26,
                    state="disabled",
                    fg_color=C.BTN2,
                ).pack(side="right", padx=10, pady=5)
            else:
                ctk.CTkButton(
                    row,
                    text=self.tr("btn_end_task"),
                    width=105,
                    height=26,
                    fg_color=C.DANGER,
                    hover_color=C.DANGER_H,
                    command=lambda target_pid=pid: self._kill_process(target_pid),
                ).pack(side="right", padx=10, pady=5)

            ctk.CTkLabel(row, text=f"🧠 {format_bytes(mem)}", text_color=C.ACCENT).pack(side="right", padx=12)

    def _kill_process(self, pid: int) -> None:
        try:
            proc = psutil.Process(pid)
            name = proc.name()
            if not messagebox.askyesno(
                self.txt("Confirm", "تأكيد"),
                self.txt(f"End process '{name}' (PID {pid})?\nUnsaved data in it will be lost.",
                         f"إنهاء العملية '{name}' (PID {pid})؟\nأي بيانات غير محفوظة فيها ستضيع."),
            ):
                return
            proc.terminate()
            self.after(300, self._refresh_top_processes)
        except Exception as e:
            messagebox.showerror("Process Error", str(e))

    def _set_power_plan(self, guid: str) -> None:
        def worker():
            ok, err = activate_power_plan(guid)
            msg = self.txt("✅ Power plan updated!", "✅ تم تحديث خطة الطاقة!") if ok else f"❌ Error: {err}"
            self.ui(lambda: self.lbl_dash_status.configure(text=msg))

        threading.Thread(target=worker, daemon=True).start()


    # --------------------------------------------------------------------------
    # Startup Manager (Safe Enable/Disable Switch + Permanent Delete)
    # --------------------------------------------------------------------------
    def _refresh_startup_list(self) -> None:
        def worker():
            items = []
            hives = [
                ("HKCU", winreg.HKEY_CURRENT_USER),
                ("HKLM", winreg.HKEY_LOCAL_MACHINE),
            ]
            for hive_name, hive in hives:
                try:
                    with winreg.OpenKey(hive, REG_RUN_PATH, 0, winreg.KEY_READ) as key:
                        idx = 0
                        while True:
                            try:
                                val_name, val_data, _ = winreg.EnumValue(key, idx)
                                items.append((hive_name, hive, val_name, str(val_data), True))
                                idx += 1
                            except OSError:
                                break
                except Exception:
                    pass

            for hive_name, hive in hives:
                backup_subkey = f"{REG_DISABLED_BASE}\\{hive_name}"
                try:
                    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, backup_subkey, 0, winreg.KEY_READ) as key:
                        idx = 0
                        while True:
                            try:
                                val_name, val_data, _ = winreg.EnumValue(key, idx)
                                items.append((hive_name, hive, val_name, str(val_data), False))
                                idx += 1
                            except OSError:
                                break
                except FileNotFoundError:
                    pass
                except Exception:
                    pass

            self.ui(lambda: self._render_startup_items(items))

        threading.Thread(target=worker, daemon=True).start()

    def _render_startup_items(self, items) -> None:
        for child in self.startup_scroll.winfo_children():
            child.destroy()

        for hive_name, hive, name, cmd, is_enabled in items:
            row = ctk.CTkFrame(self.startup_scroll, fg_color=C.ROW, corner_radius=8)
            row.pack(fill="x", padx=6, pady=4)

            info_box = ctk.CTkFrame(row, fg_color="transparent")
            info_box.pack(side="left", fill="x", expand=True, padx=12, pady=6)

            ctk.CTkLabel(
                info_box, text=f"🚀 [{hive_name}] {name}", font=ctk.CTkFont(size=13, weight="bold"), anchor="w"
            ).pack(fill="x")
            ctk.CTkLabel(
                info_box, text=cmd[:95] + ("..." if len(cmd) > 95 else ""), text_color=C.MUTED, anchor="w"
            ).pack(fill="x")

            ctk.CTkButton(
                row,
                text=self.tr("btn_delete_startup"),
                width=110,
                height=30,
                fg_color=C.DANGER,
                hover_color=C.DANGER_H,
                command=lambda hn=hive_name, h=hive, n=name, en=is_enabled: self._delete_startup_entry(hn, h, n, en),
            ).pack(side="right", padx=(6, 10), pady=8)

            sw_var = ctk.BooleanVar(value=is_enabled)
            sw = ctk.CTkSwitch(
                row,
                text=self.tr("sw_enabled") if is_enabled else self.tr("sw_disabled"),
                variable=sw_var,
                width=120,
                command=lambda hn=hive_name, h=hive, n=name, c=cmd, v=sw_var: self._toggle_startup_entry(
                    hn, h, n, c, v.get()
                ),
            )
            sw.pack(side="right", padx=8, pady=8)

    def _toggle_startup_entry(self, hive_name: str, hive, val_name: str, cmd_val: str, target_enable: bool) -> None:
        backup_subkey = f"{REG_DISABLED_BASE}\\{hive_name}"
        try:
            if not target_enable:
                with winreg.OpenKey(hive, REG_RUN_PATH, 0, winreg.KEY_SET_VALUE) as run_key:
                    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, backup_subkey) as bak_key:
                        winreg.SetValueEx(bak_key, val_name, 0, winreg.REG_SZ, cmd_val)
                    winreg.DeleteValue(run_key, val_name)
            else:
                with winreg.CreateKey(hive, REG_RUN_PATH) as run_key:
                    winreg.SetValueEx(run_key, val_name, 0, winreg.REG_SZ, cmd_val)
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, backup_subkey, 0, winreg.KEY_SET_VALUE) as bak_key:
                    try:
                        winreg.DeleteValue(bak_key, val_name)
                    except FileNotFoundError:
                        pass
            self._refresh_startup_list()
        except PermissionError:
            messagebox.showwarning("Permission Denied", self.tr("admin_required_msg"))
            self._refresh_startup_list()
        except Exception as e:
            messagebox.showerror("Registry Error", str(e))
            self._refresh_startup_list()

    def _delete_startup_entry(self, hive_name: str, hive, val_name: str, is_enabled: bool) -> None:
        backup_subkey = f"{REG_DISABLED_BASE}\\{hive_name}"
        try:
            if is_enabled:
                with winreg.OpenKey(hive, REG_RUN_PATH, 0, winreg.KEY_SET_VALUE) as key:
                    winreg.DeleteValue(key, val_name)
            else:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, backup_subkey, 0, winreg.KEY_SET_VALUE) as key:
                    winreg.DeleteValue(key, val_name)
            self._refresh_startup_list()
        except PermissionError:
            messagebox.showwarning("Permission Denied", self.tr("admin_required_msg"))
        except Exception as e:
            messagebox.showerror("Registry Error", str(e))

    # --------------------------------------------------------------------------
    # Large File Finder
    # --------------------------------------------------------------------------
    def _get_available_drives(self) -> list[str]:
        drives = []
        try:
            for part in psutil.disk_partitions(all=False):
                if part.mountpoint and os.path.exists(part.mountpoint):
                    drives.append(part.mountpoint)
        except Exception:
            pass
        return drives or [SYSTEM_DRIVE]

    def action_scan_large_files(self) -> None:
        if self.is_scanning_large_files:
            return
        drive = self.opt_lf_drive.get()
        if not drive:
            return
        self.is_scanning_large_files = True
        self.btn_lf_scan.configure(state="disabled")
        self.lbl_lf_status.configure(text=self.tr("lf_scanning"))

        skip_dirs = {"windows", "program files", "program files (x86)", "$recycle.bin", "system volume information"}

        def worker():
            top_files = []
            try:
                for root, dirs, files in os.walk(drive, topdown=True):
                    dirs[:] = [d for d in dirs if d.lower() not in skip_dirs]
                    for fname in files:
                        fpath = os.path.join(root, fname)
                        try:
                            sz = os.path.getsize(fpath)
                            if len(top_files) < 20:
                                top_files.append((sz, fpath))
                                top_files.sort(key=lambda x: x[0])
                            elif sz > top_files[0][0]:
                                top_files[0] = (sz, fpath)
                                top_files.sort(key=lambda x: x[0])
                        except (OSError, PermissionError):
                            pass
            except Exception:
                pass
            top_files.sort(key=lambda x: x[0], reverse=True)

            def done():
                self.is_scanning_large_files = False
                self.btn_lf_scan.configure(state="normal")
                self.large_files_results = top_files
                msg = self.txt(
                    f"✅ Found top {len(top_files)} largest files on {drive}.",
                    f"✅ تم العثور على أكبر {len(top_files)} ملفاً في {drive}.",
                )
                self.lbl_lf_status.configure(text=msg)
                self._render_large_files_list()

            self.ui(done)

        threading.Thread(target=worker, daemon=True).start()

    def _render_large_files_list(self) -> None:
        for child in self.lf_scroll.winfo_children():
            child.destroy()

        for sz, fpath in self.large_files_results:
            row = ctk.CTkFrame(self.lf_scroll, fg_color=C.ROW, corner_radius=8)
            row.pack(fill="x", padx=6, pady=4)

            info = ctk.CTkFrame(row, fg_color="transparent")
            info.pack(side="left", fill="x", expand=True, padx=12, pady=6)

            fname = os.path.basename(fpath)
            ctk.CTkLabel(
                info, text=f"📄 {fname}  —  💾 {format_bytes(sz)}", font=ctk.CTkFont(size=13, weight="bold"), anchor="w"
            ).pack(fill="x")
            ctk.CTkLabel(info, text=fpath, text_color=C.MUTED, font=ctk.CTkFont(size=11), anchor="w").pack(fill="x")

            ctk.CTkButton(
                row,
                text=self.tr("lf_btn_delete"),
                width=100,
                height=30,
                fg_color=C.DANGER,
                hover_color=C.DANGER_H,
                command=lambda p=fpath: self._delete_large_file(p),
            ).pack(side="right", padx=(6, 10), pady=8)

            ctk.CTkButton(
                row,
                text=self.tr("lf_btn_open"),
                width=115,
                height=30,
                fg_color=C.BTN2,
                hover_color=C.BTN2_H,
                command=lambda p=fpath: self._open_in_explorer(p),
            ).pack(side="right", padx=4, pady=8)

    def _open_in_explorer(self, path: str) -> None:
        try:
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
        except Exception as e:
            messagebox.showerror("Explorer Error", str(e))

    def _delete_large_file(self, path: str) -> None:
        if messagebox.askyesno("Confirm Delete", f"{self.tr('lf_confirm_del')}\n{path}"):
            try:
                os.remove(path)
                self.large_files_results = [(s, p) for s, p in self.large_files_results if p != path]
                self._render_large_files_list()
            except Exception as e:
                messagebox.showerror("Delete Error", str(e))

    # --------------------------------------------------------------------------
    # System Control (Windows Update, Windows Defender & Quick Repair)
    # --------------------------------------------------------------------------
    def _refresh_system_control_status(self) -> None:
        def worker():
            wu_active = True
            _, out, _ = run_cmd(["sc", "qc", "wuauserv"])
            if "DISABLED" in out.upper():
                wu_active = False
            try:
                with winreg.OpenKey(
                    winreg.HKEY_LOCAL_MACHINE,
                    r"SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU",
                    0,
                    winreg.KEY_READ,
                ) as k:
                    val, _ = winreg.QueryValueEx(k, "NoAutoUpdate")
                    if int(val) == 1:
                        wu_active = False
            except Exception:
                pass

            wd_active = True
            rc, out, _ = run_cmd(
                ["powershell", "-NoProfile", "-Command", "(Get-MpPreference).DisableRealtimeMonitoring"]
            )
            if rc == 0 and out.strip().lower() == "true":
                wd_active = False
            try:
                with winreg.OpenKey(
                    winreg.HKEY_LOCAL_MACHINE,
                    r"SOFTWARE\Policies\Microsoft\Windows Defender",
                    0,
                    winreg.KEY_READ,
                ) as k:
                    val, _ = winreg.QueryValueEx(k, "DisableAntiSpyware")
                    if int(val) == 1:
                        wd_active = False
            except Exception:
                pass

            def update_ui():
                self.lbl_wu_status_badge.configure(
                    text=self.tr("status_active") if wu_active else self.tr("status_disabled"),
                    fg_color="#14532d" if wu_active else "#7f1d1d",
                    text_color=C.OK if wu_active else C.ERR,
                )
                self.lbl_wd_status_badge.configure(
                    text=self.tr("status_active") if wd_active else self.tr("status_disabled"),
                    fg_color="#14532d" if wd_active else "#7f1d1d",
                    text_color=C.OK if wd_active else C.ERR,
                )

            self.ui(update_ui)

        threading.Thread(target=worker, daemon=True).start()

    def action_windows_update(self, enable: bool) -> None:
        if not is_admin():
            self.lbl_wu_msg.configure(text=self.tr("admin_required_msg"), text_color=C.WARN)
            return

        self.lbl_wu_msg.configure(text=self.txt("⏳ Applying changes...", "⏳ جاري تطبيق التغييرات..."), text_color=C.ACCENT)

        def worker():
            services = ["wuauserv", "bits", "dosvc"]
            au_key = r"SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU"
            errors = []

            if not enable:
                for svc in services:
                    run_cmd(["sc", "stop", svc])
                    rc, _, err = run_cmd(["sc", "config", svc, "start=", "disabled"])
                    if rc != 0 and err:
                        errors.append(f"{svc}: {err}")
                try:
                    with winreg.CreateKey(winreg.HKEY_LOCAL_MACHINE, au_key) as key:
                        winreg.SetValueEx(key, "NoAutoUpdate", 0, winreg.REG_DWORD, 1)
                except Exception as e:
                    errors.append(str(e))
                msg = (
                    self.txt("🛑 Windows Updates Disabled.", "🛑 تم إيقاف تحديثات الويندوز.")
                    if not errors
                    else "\n".join(errors)
                )
            else:
                run_cmd(["sc", "config", "wuauserv", "start=", "demand"])
                run_cmd(["sc", "config", "bits", "start=", "delayed-auto"])
                run_cmd(["sc", "config", "dosvc", "start=", "delayed-auto"])
                for svc in services:
                    run_cmd(["sc", "start", svc])
                try:
                    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, au_key, 0, winreg.KEY_SET_VALUE) as key:
                        try:
                            winreg.DeleteValue(key, "NoAutoUpdate")
                        except FileNotFoundError:
                            pass
                except FileNotFoundError:
                    pass
                except Exception as e:
                    errors.append(str(e))
                msg = (
                    self.txt("✅ Windows Updates Enabled.", "✅ تم تشغيل تحديثات الويندوز.")
                    if not errors
                    else "\n".join(errors)
                )

            self.ui(lambda: self.lbl_wu_msg.configure(text=msg, text_color=C.OK if not errors else C.ERR))
            self.ui_later(0.2, self._refresh_system_control_status)

        threading.Thread(target=worker, daemon=True).start()

    def action_windows_defender(self, enable: bool) -> None:
        if not is_admin():
            self.lbl_wd_msg.configure(text=self.tr("admin_required_msg"), text_color=C.WARN)
            return
        if not enable and not messagebox.askyesno(
            self.txt("Confirm", "تأكيد"),
            self.txt(
                "Disable Windows Defender real-time protection?\nYour PC will be less protected.",
                "إيقاف الحماية الفورية لـ Windows Defender؟\nسيصبح جهازك أقل حماية.",
            ),
        ):
            return

        self.lbl_wd_msg.configure(text=self.txt("⏳ Applying changes...", "⏳ جاري تطبيق التغييرات..."), text_color=C.ACCENT)

        def worker():
            def_key = r"SOFTWARE\Policies\Microsoft\Windows Defender"
            ps_val = "$false" if enable else "$true"
            rc, _, err = run_cmd(
                ["powershell", "-NoProfile", "-Command", f"Set-MpPreference -DisableRealtimeMonitoring {ps_val}"]
            )

            tamper_blocked = False
            reg_error = ""
            try:
                if not enable:
                    with winreg.CreateKey(winreg.HKEY_LOCAL_MACHINE, def_key) as key:
                        winreg.SetValueEx(key, "DisableAntiSpyware", 0, winreg.REG_DWORD, 1)
                else:
                    try:
                        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, def_key, 0, winreg.KEY_SET_VALUE) as key:
                            try:
                                winreg.DeleteValue(key, "DisableAntiSpyware")
                            except FileNotFoundError:
                                pass
                    except FileNotFoundError:
                        pass
            except Exception as e:
                reg_error = str(e)

            if rc != 0 or reg_error:
                combined = f"{err} {reg_error}".lower()
                if "tamper" in combined or "access" in combined or "denied" in combined or rc != 0:
                    tamper_blocked = True

            if tamper_blocked and not enable:
                msg = self.txt(
                    "⚠️ Blocked by Tamper Protection! Click 'Open Threat Settings' below to disable Tamper Protection first.",
                    "⚠️ تم المنع بواسطة Tamper Protection! اضغط على 'فتح إعدادات الحماية' بالأسفل لتعطيلها يدوياً أولاً.",
                )
                color = C.WARN
            elif rc == 0 and not reg_error:
                msg = (
                    self.txt("✅ Windows Defender Enabled.", "✅ تم تفعيل حماية الويندوز.")
                    if enable
                    else self.txt("🛑 Windows Defender Disabled.", "🛑 تم إيقاف حماية الويندوز.")
                )
                color = C.OK
            else:
                msg = f"{err} {reg_error}".strip()
                color = C.ERR

            self.ui(lambda: self.lbl_wd_msg.configure(text=msg, text_color=color))
            self.ui_later(0.2, self._refresh_system_control_status)

        threading.Thread(target=worker, daemon=True).start()

    def action_open_defender_settings(self) -> None:
        try:
            subprocess.Popen("cmd /c start windowsdefender://threatsettings", shell=True)
        except Exception as e:
            messagebox.showerror("Windows Security", str(e))

    # --- Quick System & Network Repair Actions ---
    def action_network_reset(self) -> None:
        if not is_admin():
            self.lbl_repair_msg.configure(text=self.tr("admin_required_msg"), text_color=C.WARN)
            return
        if not messagebox.askyesno(
            self.txt("Confirm", "تأكيد"),
            self.txt(
                "Reset the network stack? You may lose connection for a few seconds.",
                "إعادة ضبط الشبكة؟ قد ينقطع الاتصال لثوانٍ.",
            ),
        ):
            return
        self.lbl_repair_msg.configure(text=self.txt("⏳ Resetting network stack...", "⏳ جاري إعادة ضبط الشبكة..."), text_color=C.ACCENT)

        def worker():
            run_cmd(["ipconfig", "/flushdns"])
            run_cmd(["ipconfig", "/release"])
            run_cmd(["ipconfig", "/renew"])
            run_cmd(["netsh", "winsock", "reset"])
            run_cmd(["netsh", "int", "ip", "reset"])
            msg = self.txt(
                "✅ Network stack & DNS reset complete! Restart PC if needed.",
                "✅ تم إعادة ضبط الشبكة ومسح كاش الـ DNS بنجاح!",
            )
            self.ui(lambda: self.lbl_repair_msg.configure(text=msg, text_color=C.OK))

        threading.Thread(target=worker, daemon=True).start()

    def action_sfc_scan(self) -> None:
        if not is_admin():
            self.lbl_repair_msg.configure(text=self.tr("admin_required_msg"), text_color=C.WARN)
            return
        self.lbl_repair_msg.configure(
            text=self.txt("⏳ Running SFC /scannow in background (may take 2-5 mins)...", "⏳ جاري فحص وإصلاح ملفات النظام (قد يستغرق دقائق)..."),
            text_color=C.ACCENT,
        )

        def worker():
            rc, out, err = run_cmd(["sfc", "/scannow"], timeout=600)
            if rc == 0:
                msg = self.txt("✅ SFC System File Check completed!", "✅ اكتمل فحص وإصلاح ملفات النظام بنجاح!")
                col = C.OK
            else:
                msg = f"⚠️ SFC finished: {out or err}"
                col = C.WARN
            self.ui(lambda: self.lbl_repair_msg.configure(text=msg, text_color=col))

        threading.Thread(target=worker, daemon=True).start()

    def action_restart_explorer(self) -> None:
        self.lbl_repair_msg.configure(text=self.txt("⏳ Restarting Windows Explorer...", "⏳ جاري إعادة تشغيل مستكشف الويندوز..."), text_color=C.ACCENT)

        def worker():
            run_cmd(["taskkill", "/f", "/im", "explorer.exe"])
            time.sleep(0.5)
            subprocess.Popen("explorer.exe")
            msg = self.txt("✅ Windows Explorer restarted!", "✅ تم إعادة تشغيل Explorer بنجاح!")
            self.ui(lambda: self.lbl_repair_msg.configure(text=msg, text_color=C.OK))

        threading.Thread(target=worker, daemon=True).start()

    # --------------------------------------------------------------------------
    # Auto-Update (check -> download -> verify -> stage -> install & restart)
    # --------------------------------------------------------------------------
    def _update_source(self) -> str:
        return (self.config_data.get("update_url") or DEFAULT_UPDATE_MANIFEST_URL or "").strip()

    def _set_update_status(self, text: str, color: str = None, short: str = "") -> None:
        self.lbl_upd_status.configure(text=text, text_color=color or C.MUTED)
        self.lbl_statusbar_update.configure(text=f"v{APP_VERSION}" + (f"  •  {short}" if short else ""))

    def on_toggle_upd_auto(self) -> None:
        self.config_data["auto_update"] = bool(self.var_upd_auto.get())
        self._save_config()

    def on_toggle_upd_auto_install(self) -> None:
        self.config_data["auto_install_hidden"] = bool(self.var_upd_auto_install.get())
        self._save_config()

    def action_save_update_url(self) -> None:
        url = self.entry_upd_url.get().strip().strip('"')
        if url.lower().startswith("http://"):
            self._set_update_status(
                self.txt("⚠️ Only HTTPS links are allowed for updates.", "⚠️ مسموح فقط بروابط HTTPS للتحديثات."), C.WARN
            )
            return
        self.config_data["update_url"] = url
        self._save_config()
        if url:
            self.action_check_updates(manual=True)
        else:
            self._set_update_status(self.tr("upd_no_url"), C.WARN)

    def action_check_updates(self, manual: bool = True) -> None:
        threading.Thread(target=self._update_worker, args=(manual,), daemon=True).start()

    def _update_loop(self) -> None:
        """Background scheduler: checks shortly after start, then every few hours."""
        self.stop_event.wait(10.0)
        next_check = 0.0
        while not self.stop_event.is_set():
            try:
                if time.time() >= next_check and self.config_data.get("auto_update", True) and self._update_source():
                    interval = max(1, int(self.config_data.get("update_interval_hours", UPDATE_CHECK_INTERVAL_HOURS)))
                    next_check = time.time() + interval * 3600
                    self._update_worker(manual=False)
            except Exception:
                log.exception("update loop failed")
            self.stop_event.wait(120.0)

    def _update_worker(self, manual: bool) -> None:
        if not self._update_lock.acquire(blocking=False):
            return  # a check/download is already running
        try:
            src = self._update_source()
            if not src:
                if manual:
                    self.ui(self._set_update_status, self.tr("upd_no_url"), C.WARN)
                return

            self.ui(lambda: self.btn_upd_check.configure(state="disabled"))
            self.ui(self._set_update_status, self.txt("⏳ Checking for updates...", "⏳ جاري البحث عن تحديثات..."), C.ACCENT, self.txt("checking", "فحص"))
            manifest = fetch_manifest(src)
            remote = str(manifest["version"]).strip()

            if not is_newer(remote):
                self.ui(
                    self._set_update_status,
                    self.txt(f"✅ You're up to date (v{APP_VERSION}).", f"✅ أنت على أحدث إصدار (v{APP_VERSION})."),
                    C.OK, self.txt("up to date", "محدّث"),
                )
                return

            staged = self.staged_update
            if staged and staged["version"] == remote and os.path.exists(staged["path"]):
                self.ui(self._on_update_ready)
                return

            if not os.access(os.path.dirname(get_install_target()), os.W_OK):
                raise UpdateError(
                    self.txt(
                        "The app folder is not writable. Run as Administrator or move the app out of Program Files.",
                        "مجلد البرنامج غير قابل للكتابة. شغّل البرنامج كمدير أو انقله خارج Program Files.",
                    )
                )

            asset, sha = resolve_asset(manifest, src)
            ext = ".exe" if getattr(sys, "frozen", False) else ".py"
            dest = os.path.join(UPDATES_DIR, f"staged_{remote}{ext}")
            self.ui(
                self._set_update_status,
                self.txt(f"⬇️ Downloading v{remote}...", f"⬇️ جاري تنزيل v{remote}..."), C.ACCENT, self.txt("downloading", "تنزيل"),
            )
            last_pct = [0.0]

            def _progress(frac: float) -> None:
                if frac - last_pct[0] >= 0.01 or frac >= 1.0:
                    last_pct[0] = frac
                    self.ui(self.upd_progress.set, frac)

            download_update(asset, dest, sha, expected_version=remote, progress=_progress, cancel=self.stop_event)
            self.staged_update = {
                "version": remote,
                "path": dest,
                "notes": str(manifest.get("notes", "") or ""),
                "notes_ar": str(manifest.get("notes_ar", "") or ""),
            }
            log.info("Update v%s downloaded and verified", remote)
            self.ui(self._on_update_ready)
        except UpdateError as e:
            log.warning("Update: %s", e)
            if manual or self.staged_update is None:
                self.ui(self._set_update_status, f"❌ {e}", C.ERR, self.txt("update error", "خطأ تحديث"))
        except Exception as e:
            log.exception("Update check failed")
            self.ui(self._set_update_status, f"❌ {e}", C.ERR, self.txt("update error", "خطأ تحديث"))
        finally:
            self.ui(lambda: self.btn_upd_check.configure(state="normal"))
            self._update_lock.release()

    def _refresh_update_texts(self) -> None:
        st = self.staged_update
        if not st:
            return
        v = st["version"]
        notes = st.get("notes_ar") if self.lang == "ar" and st.get("notes_ar") else st.get("notes", "")
        self.lbl_banner.configure(
            text=self.txt(f"⬆️ Update v{v} is ready to install.", f"⬆️ التحديث v{v} جاهز للتثبيت.")
        )
        self.lbl_upd_notes.configure(
            text=(self.txt("What's new:\n", "الجديد في هذا الإصدار:\n") + notes) if notes else ""
        )

    def _on_update_ready(self) -> None:
        st = self.staged_update
        if not st:
            return
        v = st["version"]
        self.upd_progress.set(1.0)
        self._set_update_status(
            self.txt(f"✅ Update v{v} downloaded and verified. Ready to install.", f"✅ تم تنزيل التحديث v{v} والتحقق منه. جاهز للتثبيت."),
            C.OK, self.txt(f"v{v} ready", f"v{v} جاهز"),
        )
        self.btn_upd_install.configure(state="normal")
        self._refresh_update_texts()
        self.update_banner.grid(row=1, column=0, padx=18, pady=(0, 6), sticky="ew")
        self._notify_tray(
            self.txt("⬆️ Update ready", "⬆️ تحديث جاهز"),
            self.txt(f"Version {v} is ready to install.", f"الإصدار {v} جاهز للتثبيت."),
        )
        # Nobody is looking at the window -> safe to install silently (never during a game)
        if self.config_data.get("auto_install_hidden", True) and self.state() == "withdrawn":
            self.after(5000, self._auto_install_if_idle)

    def _auto_install_if_idle(self) -> None:
        if self.staged_update and self.state() == "withdrawn" and not self.game_mode_active_now:
            self.install_staged_update(minimized=True)

    def _hide_update_banner(self) -> None:
        self.update_banner.grid_remove()

    def install_staged_update(self, minimized: bool = False) -> None:
        st = self.staged_update
        if not st or not os.path.exists(st["path"]):
            self._set_update_status(self.txt("❌ Staged update file is missing. Check again.", "❌ ملف التحديث غير موجود. افحص مرة أخرى."), C.ERR)
            self.staged_update = None
            self.btn_upd_install.configure(state="disabled")
            return
        try:
            extra = ["--post-update"] + (["--minimized"] if minimized else [])
            launch_apply_script(st["path"], relaunch=True, extra_args=extra)
            log.info("Applying update to v%s (restart)", st["version"])
        except Exception as e:
            log.exception("Failed to launch update helper")
            messagebox.showerror("Update Error", str(e))
            return
        self.quit_app(apply_staged=False)


    # --------------------------------------------------------------------------
    # System Tray Integration
    # --------------------------------------------------------------------------
    def _create_tray_image(self) -> Image.Image:
        img = Image.new("RGBA", (64, 64), (15, 23, 42, 255))
        draw = ImageDraw.Draw(img)
        draw.rounded_rectangle([4, 4, 60, 60], radius=14, fill=(2, 132, 199, 255))
        draw.polygon([(36, 10), (18, 36), (32, 36), (26, 54), (46, 28), (32, 28)], fill=(255, 255, 255, 255))
        return img

    def _build_tray_menu(self) -> pystray.Menu:
        t = TRANSLATIONS[self.lang]
        return pystray.Menu(
            pystray.MenuItem(t["tray_show"], lambda icon, item: self.ui(self.show_from_tray), default=True),
            pystray.MenuItem(t["tray_boost"], lambda icon, item: self.ui(self.action_boost_ram)),
            pystray.MenuItem(t["tray_clean"], lambda icon, item: self.ui(self.action_quick_clean)),
            pystray.MenuItem(t["tray_update"], lambda icon, item: self.ui(self.action_check_updates, True)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(t["tray_exit"], lambda icon, item: self.ui(self.quit_app)),
        )

    def _init_tray(self) -> None:
        try:
            self.tray_icon = pystray.Icon(
                "Win10ProOptimizer",
                self._create_tray_image(),
                APP_NAME,
                menu=self._build_tray_menu(),
            )
            threading.Thread(target=self.tray_icon.run, daemon=True).start()
        except Exception:
            self.tray_icon = None

    def _update_tray_menu(self) -> None:
        if self.tray_icon:
            try:
                self.tray_icon.menu = self._build_tray_menu()
                self.tray_icon.update_menu()
            except Exception:
                pass

    def _notify_tray(self, title: str, message: str) -> None:
        if self.tray_icon:
            try:
                self.tray_icon.notify(message, title)
            except Exception:
                pass

    def hide_to_tray(self) -> None:
        self.withdraw()

    def show_from_tray(self) -> None:
        self._user_opened = True
        self.deiconify()
        self.lift()
        self.focus_force()

    def quit_app(self, apply_staged: bool = True) -> None:
        self.stop_event.set()
        # A downloaded-but-not-installed update is applied silently when the user exits.
        st = self.staged_update
        if apply_staged and st and os.path.exists(st["path"]):
            try:
                launch_apply_script(st["path"], relaunch=False)
                log.info("Applying staged update v%s on exit", st["version"])
            except Exception:
                log.exception("Could not apply staged update on exit")
        if self.game_mode_active_now:
            self._restore_power_plan()
        if self.tray_icon:
            try:
                self.tray_icon.stop()
            except Exception:
                pass
        self.destroy()
        sys.exit(0)


# ==============================================================================
# Application Entry Point
# ==============================================================================
if __name__ == "__main__":
    setup_logging()
    run_as_admin()
    if not acquire_single_instance():
        message_box(
            APP_NAME,
            "The optimizer is already running - look for its icon in the system tray.\n"
            "البرنامج يعمل بالفعل - ابحث عن أيقونته بجوار الساعة.",
        )
        sys.exit(0)
    log.info("Starting %s v%s (admin=%s)", APP_NAME, APP_VERSION, is_admin())
    minimized_arg = "--minimized" in sys.argv
    app = Win10OptimizerApp(start_minimized=minimized_arg)
    app.mainloop()