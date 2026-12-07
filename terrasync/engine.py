"""Three-way, N-location sync.

``state.json`` remembers, per location, the hash of every save file it held after the last
successful sync (the *base*). On the next run a location whose hash differs from its base has
changed there. If exactly one new version exists it is copied everywhere; if two locations
changed the same file differently it is a conflict and nothing is overwritten unless the user
picks a winner (--prefer NAME or --newest).
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
from dataclasses import dataclass, field

from .locations import FileInfo, Location, md5_file


@dataclass
class Action:
    key: str
    kind: str  # copy | conflict | delete | restore
    source: str | None = None
    md5: str | None = None
    targets: list[str] = field(default_factory=list)
    note: str = ""
    versions: dict[str, FileInfo] = field(default_factory=dict)
    blocked: list[str] = field(default_factory=list)  # targets whose game is too old for this file
    blocked_note: str = ""
    warning: str = ""  # copied anyway, but the target's game may be older than the file


def plan(scans: dict[str, dict[str, FileInfo]], base: dict[str, dict[str, str]], latest: dict[str, str],
         prefer: str | None, newest: bool, propagate_deletes: bool) -> tuple[list[Action], dict[str, str]]:
    """scans: location -> key -> info, for the locations reachable now.
    base: location -> key -> md5 last synced there (kept per location, so a location that was
    offline during a sync is still recognised as merely out of date when it comes back).
    latest: key -> md5 of the newest synced version, used to bring such stale locations up to date.
    Returns (actions, keys already identical everywhere -> md5)."""
    actions, in_sync = [], {}
    keys = sorted({k for loc in scans for k in base.get(loc, {})} | {k for s in scans.values() for k in s})
    for key in keys:
        infos = {loc: s.get(key) for loc, s in scans.items()}
        present = {loc: i for loc, i in infos.items() if i}
        missing = [loc for loc, i in infos.items() if not i]
        if not present:
            continue  # gone everywhere
        hashes = {i.md5 for i in present.values()}
        if len(hashes) == 1 and not missing:
            in_sync[key] = next(iter(hashes))
            continue

        last = {loc: base.get(loc, {}).get(key) for loc in scans}
        changed = {loc: i for loc, i in present.items() if i.md5 != last[loc]}
        deleted_at = [loc for loc in missing if last[loc]]
        distinct = {i.md5 for i in changed.values()}

        if not distinct:
            # nothing new anywhere: some locations are out of date (missed a sync) or lack the file
            if deleted_at and propagate_deletes:
                actions.append(Action(key, "delete", targets=list(present), versions=infos,
                                      note=f"deleted on {', '.join(deleted_at)}"))
                continue
            winner = latest.get(key) if latest.get(key) in hashes else None
            if winner is None:
                src = max(present, key=lambda loc: present[loc].mtime)
                winner = present[src].md5
            else:
                src = next(loc for loc, i in present.items() if i.md5 == winner)
            targets = [loc for loc, i in infos.items() if not i or i.md5 != winner]
            note = (f"was deleted on {', '.join(deleted_at)}; copied back (use --propagate-deletes)"
                    if deleted_at else "out of date")
            actions.append(Action(key, "restore" if deleted_at else "copy", src, winner,
                                  targets, note, infos))
            continue

        # A location that changed a file while its copy was behind the latest synced version
        # (it was offline, or blocked as too old) must not silently overwrite that newer version.
        lt = latest.get(key)
        stale = [loc for loc in changed if lt and lt in hashes and last[loc] != lt]
        contenders = dict(changed)
        if stale:
            contenders.update({loc: i for loc, i in present.items() if i.md5 == lt})

        if len({i.md5 for i in contenders.values()}) == 1:
            winner = distinct.pop()
            src = next(loc for loc, i in changed.items() if i.md5 == winner)
            note = "new" if all(v is None for v in last.values()) and len(present) == 1 else ""
        else:
            pick = None
            if prefer and prefer in contenders:
                pick = prefer
            elif newest:
                pick = max(contenders, key=lambda loc: contenders[loc].mtime)
            if not pick:
                if stale:
                    why = f"changed on {', '.join(stale)} while it had an older copy"
                elif all(v is None for v in last.values()):
                    why = "never synced before and the copies differ"
                else:
                    why = "changed in more than one place since the last sync"
                actions.append(Action(key, "conflict", versions=infos, note=why))
                continue
            src, winner = pick, contenders[pick].md5
            note = f"conflict: kept {pick}'s copy"
        targets = [loc for loc, i in infos.items() if not i or i.md5 != winner]
        actions.append(Action(key, "copy", src, winner, targets, note, infos))
    return actions, in_sync


def location_releases(scans: dict[str, dict[str, FileInfo]], overrides: dict[str, int]) -> dict[str, int]:
    """The newest game release seen in each location's files (or the configured "release")."""
    out = {}
    for loc, files in scans.items():
        rels = [i.release for i in files.values() if i.release]
        if overrides.get(loc):
            out[loc] = overrides[loc]
        elif rels:
            out[loc] = max(rels)
    return out


def gate_versions(actions: list[Action], releases: dict[str, int], strict: bool = False) -> None:
    """Saves going to a location whose own files come from an older game release.

    The release a game *writes* is not always the newest it can *read*: mobile Terraria
    1.4.6.2.1 writes release 319 yet loads PC saves of release 329. So by default such copies
    go ahead with a warning (the target's old copy is in the backup); with strict=True they are
    held back instead."""
    for a in actions:
        if a.kind not in ("copy", "restore"):
            continue
        rel = a.versions[a.source].release if a.versions.get(a.source) else None
        if not rel:
            continue
        older = [t for t in a.targets if releases.get(t) and rel > releases[t]]
        if older and not strict:
            a.warning = (f"saved by game release {rel}; {', '.join(older)} saves as "
                         f"{', '.join(str(releases[t]) for t in older)}. Check it loads there; "
                         f"the old copy is in the backup")
            continue
        a.blocked = older
        if a.blocked:
            a.targets = [t for t in a.targets if t not in a.blocked]
            a.blocked_note = (f"{a.source}'s copy is game release {rel}; "
                              + ", ".join(f"{t} runs {releases[t]}" for t in a.blocked))
            if not a.targets:
                a.kind = "blocked"
    # a player's map files go wherever the player goes
    held = {(a.key[:-4].lower(), t) for a in actions if a.key.lower().endswith(".plr") for t in a.blocked}
    for a in actions:
        if a.kind in ("copy", "restore") and a.key.lower().endswith(".map"):
            player = a.key.rsplit("/", 1)[0].lower()
            a.blocked = [t for t in a.targets if (player, t) in held]
            if a.blocked:
                a.targets = [t for t in a.targets if t not in a.blocked]
                a.blocked_note = "its player is held back"
                if not a.targets:
                    a.kind = "blocked"


class Runner:
    def __init__(self, home: str, locations: dict[str, Location], log=print):
        self.home = home
        self.locs = locations
        self.log = log
        self.stamp = time.strftime("%Y-%m-%d_%H-%M-%S")
        self.backup_root = os.path.join(home, "backups", self.stamp)

    def backup(self, loc: Location, key: str) -> str:
        dest = os.path.join(self.backup_root, loc.name, *key.split("/"))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        loc.fetch(key, dest)
        return dest

    def apply(self, actions: list[Action], state: dict[str, dict[str, str]], latest: dict[str, str]) -> int:
        """Runs the actions; records in state (location -> key -> md5) what each location now holds."""
        errors = 0
        with tempfile.TemporaryDirectory(prefix="terrasync-") as tmp:
            for a in actions:
                if a.kind in ("conflict", "blocked"):
                    continue
                try:
                    if a.kind == "delete":
                        for t in a.targets:
                            self.backup(self.locs[t], a.key)
                            self.locs[t].delete(a.key)
                        for loc in self.locs:
                            state.setdefault(loc, {}).pop(a.key, None)
                        latest.pop(a.key, None)
                        self.log(f"  deleted   {a.key}  from {', '.join(a.targets)}")
                        continue
                    src_file = os.path.join(tmp, a.md5)
                    if not os.path.exists(src_file):
                        self.locs[a.source].fetch(a.key, src_file)
                    if md5_file(src_file) != a.md5:
                        raise IOError(f"{a.key} changed on {a.source} while syncing; run again")
                    for t in a.targets:
                        if a.versions.get(t):
                            self.backup(self.locs[t], a.key)
                        self.locs[t].store(a.key, src_file, a.md5)
                    # record what each location now holds; blocked locations keep their old base,
                    # so a later change there is seen as made on an older copy
                    for loc in self.locs:
                        held = a.versions.get(loc)
                        if loc in a.targets or (held and held.md5 == a.md5):
                            state.setdefault(loc, {})[a.key] = a.md5
                    latest[a.key] = a.md5
                    self.log(f"  copied    {a.key}  {a.source} -> {', '.join(a.targets)}")
                except Exception as e:  # noqa: BLE001
                    errors += 1
                    self.log(f"  FAILED    {a.key}: {e}")
        return errors


def prune_backups(home: str, keep: int) -> None:
    root = os.path.join(home, "backups")
    if not os.path.isdir(root):
        return
    runs = sorted(d for d in os.listdir(root) if os.path.isdir(os.path.join(root, d)))
    for d in runs[:-keep] if keep > 0 else []:
        shutil.rmtree(os.path.join(root, d), ignore_errors=True)


def load_json(path: str, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def save_json(path: str, data) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)
