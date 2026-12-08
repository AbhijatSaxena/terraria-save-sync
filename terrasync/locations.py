"""Places where Terraria saves live: a local folder, or a folder on an Android device over adb.

Every save file is addressed by a *key*: its path relative to the Terraria root with the top
folder lower-cased, e.g. ``players/Hero.plr``, ``players/Hero/<world-id>.map``,
``worlds/My_World.wld``. Steam Cloud uses lower-case folder names, the Documents folder and
Android use ``Players``/``Worlds``; each location maps keys to its own spelling.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import time
from dataclasses import dataclass

from .versions import HEADER_BYTES, release_from_header

TOP_DIRS = ("players", "worlds")
TMP_SUFFIX = ".terrasync-tmp"


def retry_locked(fn, attempts: int = 8, delay: float = 0.5):
    """Run fn, retrying while Windows reports the file as in use (OneDrive, antivirus and
    Explorer previews hold save files open for a moment)."""
    for i in range(attempts):
        try:
            return fn()
        except PermissionError:
            if i == attempts - 1:
                raise
            time.sleep(delay)


@dataclass
class FileInfo:
    md5: str
    mtime: int  # seconds since epoch
    size: int
    release: int | None = None  # game release that wrote it (.plr / .wld only)


def key_for(rel: str) -> str | None:
    """Canonical key for a path relative to the Terraria root, or None if it is not a save file."""
    parts = rel.replace("\\", "/").strip("/").split("/")
    if not parts or parts[0].lower() not in TOP_DIRS:
        return None
    top = parts[0].lower()
    name = parts[-1].lower()
    if top == "worlds" and len(parts) == 2 and name.endswith(".wld"):
        return "/".join([top] + parts[1:])
    if top == "players" and len(parts) == 2 and name.endswith(".plr"):
        return "/".join([top] + parts[1:])
    if top == "players" and len(parts) == 3 and name.endswith(".map"):
        return "/".join([top] + parts[1:])
    return None


def md5_file(path: str) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class Location:
    name: str
    kind: str

    def describe(self) -> str: ...
    def available(self) -> tuple[bool, str]: ...
    def scan(self) -> dict[str, FileInfo]: ...
    def fetch(self, key: str, dest: str) -> None: ...
    def store(self, key: str, src: str, md5: str) -> None: ...
    def delete(self, key: str) -> None: ...
    def game_running(self) -> bool: ...


# --------------------------------------------------------------------------- local folder

class LocalLocation(Location):
    kind = "local"

    def __init__(self, name: str, path: str, lowercase: bool = False):
        self.name = name
        self.root = os.path.expanduser(path)
        self.lowercase = lowercase

    def describe(self) -> str:
        return self.root

    def available(self):
        if not os.path.isdir(self.root):
            return False, f"folder not found: {self.root}"
        return True, ""

    def _top(self, top: str) -> str:
        for entry in os.listdir(self.root):
            if entry.lower() == top and os.path.isdir(os.path.join(self.root, entry)):
                return entry
        return top if self.lowercase else top.capitalize()

    def path_for(self, key: str) -> str:
        top, rest = key.split("/", 1)
        return os.path.join(self.root, self._top(top), *rest.split("/"))

    def scan(self):
        out: dict[str, FileInfo] = {}
        for key, p in self._walk(clean=True):
            st = os.stat(p)
            with open(p, "rb") as f:
                rel = release_from_header(key, f.read(HEADER_BYTES))
            out[key] = FileInfo(md5_file(p), int(st.st_mtime), st.st_size, rel)
        return out

    def list_keys(self) -> list[str]:
        """Save files present, without hashing them (cheap)."""
        return [key for key, _ in self._walk(clean=False)]

    def _walk(self, clean: bool):
        for dirpath, dirnames, filenames in os.walk(self.root):
            rel_dir = os.path.relpath(dirpath, self.root)
            depth = 0 if rel_dir == "." else rel_dir.count(os.sep) + 1
            if depth >= 2:
                dirnames[:] = []
            for fn in filenames:
                p = os.path.join(dirpath, fn)
                if fn.endswith(TMP_SUFFIX):
                    if clean:  # left over from an interrupted sync
                        try:
                            os.remove(p)
                        except OSError:
                            pass
                    continue
                key = key_for(fn if rel_dir == "." else os.path.join(rel_dir, fn))
                if key:
                    yield key, p

    def fetch(self, key, dest):
        shutil.copy2(self.path_for(key), dest)

    def store(self, key, src, md5):
        target = self.path_for(key)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        tmp = target + TMP_SUFFIX
        shutil.copy2(src, tmp)
        if md5_file(tmp) != md5:
            os.remove(tmp)
            raise IOError(f"{self.name}: copy of {key} is corrupt")
        retry_locked(lambda: os.replace(tmp, target))

    def delete(self, key):
        p = self.path_for(key)
        if os.path.exists(p):
            retry_locked(lambda: os.remove(p))

    def game_running(self):
        return local_game_running()


def local_game_running() -> bool:
    try:
        if os.name == "nt":
            out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq Terraria.exe", "/NH"],
                                 capture_output=True, text=True).stdout
            return "terraria.exe" in out.lower()
        return subprocess.run(["pgrep", "-x", "Terraria"], capture_output=True).returncode == 0
    except OSError:
        return False


# --------------------------------------------------------------------------- android over adb

ANDROID_PACKAGES = ("com.and.games505.TerrariaPaid", "com.and.games505.Terraria")


def sh_quote(s: str) -> str:
    return "'" + s.replace("'", "'\\''") + "'"


def adb_exe() -> str:
    env = os.environ.get("TERRASYNC_ADB")
    if env:
        return env
    found = shutil.which("adb")
    if found:
        return found
    for cand in (r"C:\platform-tools\adb.exe", r"C:\platform-tools\platform-tools\adb.exe",
                 os.path.expandvars(r"%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe"),
                 "/opt/homebrew/bin/adb", os.path.expanduser("~/Android/Sdk/platform-tools/adb")):
        if os.path.isfile(cand):
            return cand
    raise FileNotFoundError("adb not found. Install Android platform-tools and put adb on PATH, "
                            "or set TERRASYNC_ADB to its full path.")


def adb_devices() -> list[tuple[str, str]]:
    """[(serial, state)] where state is device / unauthorized / offline / ..."""
    out = subprocess.run([adb_exe(), "devices"], capture_output=True, text=True, timeout=30).stdout
    devs = []
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2:
            devs.append((parts[0], parts[1]))
    return devs


def ready_devices() -> dict[str, str]:
    """{hardware serial: adb transport id} for devices ready to use. Wireless debugging can list
    one phone twice (ip:port and its mDNS name), and its port changes every session, so devices
    are identified by ro.serialno; an ip:port transport is preferred."""
    out: dict[str, str] = {}
    for transport, state in adb_devices():
        if state != "device":
            continue
        p = subprocess.run([adb_exe(), "-s", transport, "shell", "getprop ro.serialno"],
                           capture_output=True, text=True, timeout=30)
        hw = p.stdout.strip() or transport
        if hw not in out or "._tcp" in out[hw]:
            out[hw] = transport
    return out


def mdns_reconnect(serial: str = "") -> list[str]:
    """Connect to phones advertising wireless debugging on the local network (they must have been
    paired once with `adb pair`). The service name is adb-<serial>-<suffix>, so a known phone
    is matched by serial. Returns the addresses connected to."""
    try:
        out = subprocess.run([adb_exe(), "mdns", "services"], capture_output=True, text=True,
                             timeout=15).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    connected = []
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 3 or not parts[1].startswith("_adb-tls-connect"):
            continue
        name, addr = parts[0], parts[-1]
        if serial and f"-{serial}-" not in f"{name}-":
            continue
        r = subprocess.run([adb_exe(), "connect", addr], capture_output=True, text=True, timeout=15)
        if r.stdout.startswith(("connected", "already connected")):
            connected.append(addr)
    return connected


class AdbLocation(Location):
    kind = "adb"

    def __init__(self, name: str, path: str, serial: str = "", package: str = ""):
        self.name = name
        self.root = path.rstrip("/")
        self.serial = serial
        self.package = package
        self._resolved = None

    def describe(self):
        return f"{self.serial or 'any device'}:{self.root}"

    def _serial(self) -> str:
        if self._resolved:
            return self._resolved
        def match(ready):
            if self.serial in ready:
                return ready[self.serial]
            if self.serial and self.serial in ready.values():
                return self.serial
            if not self.serial and len(ready) == 1:
                return next(iter(ready.values()))
            return None

        ready = ready_devices()
        self._resolved = match(ready)
        if not self._resolved and mdns_reconnect(self.serial):
            # wireless debugging changes port whenever the phone sleeps; find it again via mDNS
            ready = ready_devices()
            self._resolved = match(ready)
        if self._resolved:
            return self._resolved
        if not ready:
            bad = ", ".join(f"{s} ({st})" for s, st in adb_devices())
            raise RuntimeError("no Android device ready over adb" + (f": {bad}" if bad else "") +
                               ". Check USB/wireless debugging is on (and the phone is awake on the "
                               "same Wi-Fi) and accept any prompt on the phone.")
        if self.serial:
            raise RuntimeError(f"phone {self.serial} is not connected (connected: {', '.join(ready)}). "
                               f"Connect it, or clear the serial for '{self.name}' in the config.")
        raise RuntimeError(f"several devices connected ({', '.join(ready)}); "
                           f"set the serial for '{self.name}' in the config")

    def _adb(self, *args, check=True, timeout=300) -> subprocess.CompletedProcess:
        cmd = [adb_exe(), "-s", self._serial(), *args]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace")
        if check and p.returncode != 0:
            raise RuntimeError(f"adb {' '.join(args[:2])} failed: {(p.stderr or p.stdout).strip()}")
        return p

    def shell(self, script: str, check=True) -> str:
        return self._adb("shell", script, check=check).stdout

    def available(self):
        try:
            self._serial()
        except Exception as e:  # noqa: BLE001
            return False, str(e)
        out = self.shell(f"[ -d {sh_quote(self.root)} ] && echo yes", check=False)
        if "yes" not in out:
            return False, f"folder not found on device: {self.root}"
        return True, ""

    def _tops(self) -> dict[str, str]:
        out = self.shell(f"ls -1 {sh_quote(self.root)}", check=False)
        tops = {}
        for e in out.splitlines():
            e = e.strip()
            if e.lower() in TOP_DIRS:
                tops[e.lower()] = e
        return tops

    def path_for(self, key: str, tops=None) -> str:
        top, rest = key.split("/", 1)
        tops = tops if tops is not None else self._tops()
        return f"{self.root}/{tops.get(top, top.capitalize())}/{rest}"

    def scan(self):
        r = sh_quote(self.root)
        # remove copies left half-pushed by an interrupted sync
        self.shell(f"find {r} -maxdepth 3 -type f -name '*{TMP_SUFFIX}' -delete", check=False)
        find = (f"find {r} -maxdepth 3 -type f \\( -iname '*.plr' -o -iname '*.wld' -o -iname '*.map' \\)")
        sums =self.shell(f"{find} -exec md5sum {{}} +", check=False)
        # first bytes of each .plr/.wld (for the game release): a "=<path>" line, then od hex lines
        heads = self.shell(f"{find} ! -iname '*.map' -exec sh -c "
                           f"'for f; do echo \"=$f\"; head -c {HEADER_BYTES} \"$f\" | od -An -tx1; done' sh {{}} +",
                           check=False)
        header, current = {}, None
        for line in heads.splitlines():
            if line.startswith("="):
                current = line[1:]
                header[current] = b""
            elif current is not None:
                try:
                    header[current] += bytes.fromhex(line.strip())
                except ValueError:
                    pass
        stats = self.shell(f"{find} -exec stat -c '%Y %s %n' {{}} +", check=False)
        meta = {}
        for line in stats.splitlines():
            parts = line.split(" ", 2)
            if len(parts) == 3:
                meta[parts[2]] = (int(parts[0]), int(parts[1]))
        out = {}
        prefix = self.root + "/"
        for line in sums.splitlines():
            if "  " not in line:
                continue
            md5, path = line.split("  ", 1)
            if not path.startswith(prefix):
                continue
            key = key_for(path[len(prefix):])
            if key and path in meta:
                mtime, size = meta[path]
                rel = release_from_header(key, header.get(path, b""))
                out[key] = FileInfo(md5.strip(), mtime, size, rel)
        return out

    def fetch(self, key, dest):
        self._adb("pull", "-a", self.path_for(key), dest)

    def store(self, key, src, md5):
        target = self.path_for(key)
        tmp = target + TMP_SUFFIX
        self.shell(f"mkdir -p {sh_quote(target.rsplit('/', 1)[0])}")
        self._adb("push", src, tmp)
        got = self.shell(f"md5sum {sh_quote(tmp)}").split()[0:1]
        if got != [md5]:
            self.shell(f"rm -f {sh_quote(tmp)}", check=False)
            raise IOError(f"{self.name}: pushed copy of {key} is corrupt")
        self.shell(f"mv -f {sh_quote(tmp)} {sh_quote(target)}")

    def delete(self, key):
        self.shell(f"rm -f {sh_quote(self.path_for(key))}")

    def game_running(self):
        pkgs = [self.package] if self.package else list(ANDROID_PACKAGES)
        for pkg in pkgs:
            if self.shell(f"pidof {pkg}", check=False).strip():
                return True
        return False


def from_config(c: dict) -> Location:
    if c["kind"] == "local":
        return LocalLocation(c["name"], c["path"], c.get("lowercase", False))
    if c["kind"] == "adb":
        return AdbLocation(c["name"], c["path"], c.get("serial", ""), c.get("package", ""))
    raise ValueError(f"unknown location kind: {c['kind']}")
