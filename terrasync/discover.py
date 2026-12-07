"""Find Terraria save folders on this computer and on connected Android devices."""
from __future__ import annotations

import glob
import os
import platform

from .locations import (ANDROID_PACKAGES, AdbLocation, adb_devices, key_for, mdns_reconnect,
                        ready_devices, sh_quote)

STEAM_APP_ID = "105600"


def _has_saves(root: str) -> bool:
    for dirpath, _dirs, files in os.walk(root):
        for f in files:
            if key_for(os.path.relpath(os.path.join(dirpath, f), root)):
                return True
    return False


def documents_dir() -> str:
    """The real Documents folder (follows OneDrive / folder redirection on Windows)."""
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            import uuid

            class GUID(ctypes.Structure):
                _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                            ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

            u = uuid.UUID("{FDD39AD0-238F-46AF-ADB4-6C85480369C7}")  # FOLDERID_Documents
            g = GUID(u.fields[0], u.fields[1], u.fields[2], (ctypes.c_ubyte * 8)(*u.bytes[8:]))
            p = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(p)) == 0:
                path = p.value
                ctypes.windll.ole32.CoTaskMemFree(p)
                return path
        except Exception:  # noqa: BLE001
            pass
    return os.path.expanduser("~/Documents")


def local_game_dirs() -> list[str]:
    system = platform.system()
    if system == "Windows":
        return [os.path.join(documents_dir(), "My Games", "Terraria")]
    if system == "Darwin":
        return [os.path.expanduser("~/Library/Application Support/Terraria")]
    return [os.path.expanduser("~/.local/share/Terraria"),
            os.path.expanduser("~/.var/app/com.valvesoftware.Steam/.local/share/Terraria")]


def steam_roots() -> list[str]:
    roots = []
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
                roots.append(os.path.normpath(winreg.QueryValueEx(k, "SteamPath")[0]))
        except OSError:
            pass
        roots.append(r"C:\Program Files (x86)\Steam")
    elif platform.system() == "Darwin":
        roots.append(os.path.expanduser("~/Library/Application Support/Steam"))
    else:
        roots += [os.path.expanduser(p) for p in
                  ("~/.steam/steam", "~/.local/share/Steam", "~/.var/app/com.valvesoftware.Steam/.local/share/Steam")]
    seen, out = set(), []
    for r in roots:
        real = os.path.realpath(r)
        if os.path.isdir(real) and real.lower() not in seen:
            seen.add(real.lower())
            out.append(real)
    return out


def discover_local() -> list[dict]:
    found = []
    for root in steam_roots():
        for remote in sorted(glob.glob(os.path.join(root, "userdata", "*", STEAM_APP_ID, "remote"))):
            steam_id = remote.split(os.sep)[-3]
            found.append({"name": "steam" if not any(f["name"] == "steam" for f in found) else f"steam-{steam_id}",
                          "kind": "local", "path": remote, "lowercase": True,
                          "enabled": False, "note": f"Steam Cloud saves (account {steam_id}); off: Steam tracks these itself, see README"})
    for d in local_game_dirs():
        if os.path.isdir(d):
            has = _has_saves(d)
            found.append({"name": "documents", "kind": "local", "path": d, "lowercase": False,
                          "enabled": True,
                          "note": "local (non-cloud) saves" + ("" if has else ", currently empty")})
    return found


def discover_android() -> tuple[list[dict], list[str]]:
    """Returns (locations, problems)."""
    found, problems = [], []
    try:
        if not ready_devices():
            mdns_reconnect()
        devs = adb_devices()
    except Exception as e:  # noqa: BLE001
        return [], [str(e)]
    if not devs:
        problems.append("no Android device connected over adb")
    for transport, state in devs:
        if state != "device":
            problems.append(f"{transport} is '{state}' (accept the debugging prompt on the phone)")
    for serial, transport in ready_devices().items():
        probe = AdbLocation("probe", "/", transport)
        model = probe.shell("getprop ro.product.model", check=False).strip() or serial
        for pkg in ANDROID_PACKAGES:
            base = f"/sdcard/Android/data/{pkg}"
            for root in (base, base + "/files"):
                out = probe.shell(f"ls -1 {sh_quote(root)} 2>/dev/null", check=False)
                names = {e.strip().lower() for e in out.splitlines()}
                if names & {"players", "worlds"}:
                    found.append({"name": "android" if not found else f"android-{len(found) + 1}",
                                  "kind": "adb", "path": root, "serial": serial, "package": pkg,
                                  "enabled": True, "note": f"{model}, {pkg}"})
                    break
            else:
                continue
            break
        else:
            problems.append(f"{model}: Terraria save folder not found under /sdcard/Android/data "
                            f"(open the game once, or check that adb can read Android/data)")
    return found, problems
