from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time

from . import __version__
from .discover import discover_android, discover_local
from .engine import Runner, gate_versions, load_json, location_releases, plan, prune_backups, save_json
from .locations import adb_exe, from_config


def home_dir(args) -> str:
    return os.path.abspath(os.path.expanduser(
        args.home or os.environ.get("TERRASYNC_HOME") or "~/.terrasync"))


def fmt_time(t: int) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(t))


def cmd_detect(args) -> int:
    home = home_dir(args)
    cfg_path = os.path.join(home, "config.json")
    cfg = load_json(cfg_path, {"locations": []})
    known = {(c["kind"], c["path"].lower()) for c in cfg["locations"]}
    names = {c["name"] for c in cfg["locations"]}

    found = discover_local()
    android, problems = ([], []) if args.no_android else discover_android()
    found += android

    added = 0
    for f in found:
        if (f["kind"], f["path"].lower()) in known:
            continue
        base, n = f["name"], 2
        while f["name"] in names:
            f["name"] = f"{base}-{n}"
            n += 1
        names.add(f["name"])
        cfg["locations"].append(f)
        added += 1
    save_json(cfg_path, cfg)

    print(f"Config: {cfg_path}\n")
    print_locations(cfg)
    for p in problems:
        print(f"  note: {p}")
    print(f"\n{added} new location(s) added. Edit the config to rename or disable any, then run "
          f"'terrasync status'.")
    return 0


def print_locations(cfg) -> None:
    for c in cfg["locations"]:
        flag = "on " if c.get("enabled", True) else "off"
        where = c["path"] if c["kind"] == "local" else f"{c.get('serial') or 'adb'}:{c['path']}"
        print(f"  [{flag}] {c['name']:<12} {c['kind']:<5} {where}")
        if c.get("note"):
            print(f"        {'':<12} {c['note']}")


def load_locations(args):
    home = home_dir(args)
    cfg = load_json(os.path.join(home, "config.json"), None)
    if not cfg or not cfg.get("locations"):
        sys.exit("No locations configured. Run 'terrasync detect' first.")
    only = set(args.only.split(",")) if args.only else None
    locs = {}
    for c in cfg["locations"]:
        if only is not None:
            if c["name"] in only:
                locs[c["name"]] = from_config(c)
        elif c.get("enabled", True):
            locs[c["name"]] = from_config(c)
    if only and only - set(locs):
        sys.exit(f"Unknown location(s): {', '.join(sorted(only - set(locs)))}")
    return home, cfg, locs


def scan_all(locs, force: bool):
    scans, skipped = {}, []
    for name, loc in locs.items():
        ok, why = loc.available()
        if not ok:
            skipped.append(f"{name}: {why}")
            continue
        if not force and loc.game_running():
            sys.exit(f"Terraria is running on '{name}'. Close it first (saves are written on exit), "
                     f"or pass --force.")
        print(f"  scanning {name} ({loc.describe()}) ...", flush=True)
        scans[name] = loc.scan()
        print(f"    {len(scans[name])} save file(s)")
    return scans, skipped


def show_plan(actions, in_sync, skipped, releases=None) -> None:
    for s in skipped:
        print(f"  skipped  {s}")
    if releases:
        print("  game release: " + ", ".join(f"{loc} {r}" for loc, r in releases.items()))
    if not actions:
        print(f"\nEverything in sync ({len(in_sync)} file(s)).")
        return
    print()
    for a in actions:
        if a.kind in ("copy", "restore"):
            note = f"  ({a.note})" if a.note else ""
            print(f"  {a.kind:<8} {a.key}  {a.source} -> {', '.join(a.targets)}{note}")
            if a.blocked:
                print(f"           not to {', '.join(a.blocked)}: {a.blocked_note}")
            if a.warning:
                print(f"           ! {a.warning}")
        elif a.kind == "blocked":
            print(f"  blocked  {a.key}  {a.source} -/-> {', '.join(a.blocked)}  ({a.blocked_note})")
        elif a.kind == "delete":
            print(f"  delete   {a.key}  from {', '.join(a.targets)}  ({a.note})")
        else:
            print(f"  CONFLICT {a.key}  ({a.note})")
            for loc, i in a.versions.items():
                print(f"             {loc:<12} " + (f"modified {fmt_time(i.mtime)}  {i.size:,} bytes"
                                                    if i else "(missing)"))
    n_conf = sum(a.kind == "conflict" for a in actions)
    n_block = sum(bool(a.blocked) for a in actions)
    n_do = sum(a.kind not in ("conflict", "blocked") for a in actions)
    print(f"\n{n_do} change(s), {n_conf} conflict(s), {len(in_sync)} file(s) already in sync.")
    if n_block:
        print(f"{n_block} file(s) were held back (--strict-versions) from a device whose saves come "
              f"from an older game release. Drop the flag to copy them anyway (backed up first).")
    if n_conf:
        print("Conflicts are left alone. Re-run with --prefer <location> to keep that location's copy, "
              "or --newest to keep the most recently modified copy.")


def cmd_status(args, apply=False) -> int:
    home, cfg, locs = load_locations(args)
    if args.prefer and args.prefer not in locs:
        sys.exit(f"--prefer: no enabled location named '{args.prefer}'")
    state_path = os.path.join(home, "state.json")
    saved = load_json(state_path, {})
    state, latest = saved.get("locations", {}), saved.get("latest", {})
    print("Scanning:")
    scans, skipped = scan_all(locs, args.force)
    if len(scans) < 2:
        show_plan([], {}, skipped)
        print("Need at least two reachable locations to sync.")
        return 1
    actions, in_sync = plan(scans, state, latest, args.prefer, args.newest, args.propagate_deletes)
    overrides = {c["name"]: c["release"] for c in cfg["locations"] if c.get("release")}
    releases = location_releases(scans, overrides)
    gate_versions(actions, releases, args.strict_versions)
    show_plan(actions, in_sync, skipped, releases)

    todo = [a for a in actions if a.kind not in ("conflict", "blocked")]
    for key, md5 in in_sync.items():
        for loc in scans:
            state.setdefault(loc, {})[key] = md5
        latest[key] = md5
    if apply and todo:
        if not args.yes:
            ans = input("\nApply these changes? Existing files are backed up first. [y/N] ")
            if ans.strip().lower() not in ("y", "yes"):
                print("Nothing changed.")
                return 0
        print()
        runner = Runner(home, {n: locs[n] for n in scans})
        errors = runner.apply(todo, state, latest)
        save_json(state_path, {"version": 1, "locations": state, "latest": latest})
        prune_backups(home, args.keep_backups)
        if os.path.isdir(runner.backup_root):
            print(f"\nBackups of overwritten files: {runner.backup_root}")
        print("Done." if not errors else f"Done with {errors} error(s).")
        return 1 if errors else 0
    if apply:
        save_json(state_path, {"version": 1, "locations": state, "latest": latest})
    elif todo:
        print("\nThis was a dry run. Run 'terrasync sync' to apply.")
    return 0


def cmd_list(args) -> int:
    home = home_dir(args)
    cfg = load_json(os.path.join(home, "config.json"), {"locations": []})
    print(f"Config: {os.path.join(home, 'config.json')}")
    print_locations(cfg)
    return 0


def cmd_connect(args) -> int:
    p = subprocess.run([adb_exe(), "connect", args.address], capture_output=True, text=True)
    print((p.stdout + p.stderr).strip())
    return 0 if "connected" in p.stdout and "cannot" not in p.stdout else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="terrasync",
                                 description="Sync Terraria players and worlds between PC, Steam Cloud and Android.")
    ap.add_argument("--version", action="version", version=f"terrasync {__version__}")
    ap.add_argument("--home", help="settings/state/backups folder (default ~/.terrasync)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("detect", help="find save folders on this PC and connected Android devices")
    d.add_argument("--no-android", action="store_true")
    sub.add_parser("list", help="show configured locations")
    c = sub.add_parser("connect", help="adb connect to a phone over wireless debugging (IP:PORT)")
    c.add_argument("address")

    for name, hlp in (("status", "show what a sync would do (changes nothing)"),
                      ("sync", "sync all enabled locations")):
        p = sub.add_parser(name, help=hlp)
        p.add_argument("--only", help="comma-separated location names to include")
        p.add_argument("--prefer", help="resolve conflicts with this location's copy")
        p.add_argument("--newest", action="store_true", help="resolve conflicts with the newest copy")
        p.add_argument("--propagate-deletes", action="store_true",
                       help="a save deleted on one location is deleted everywhere (backed up first)")
        p.add_argument("--force", action="store_true", help="sync even if Terraria is running")
        p.add_argument("--strict-versions", action="store_true",
                       help="don't send a save to a device whose own saves come from an older game release")
        if name == "sync":
            p.add_argument("-y", "--yes", action="store_true", help="don't ask for confirmation")
            p.add_argument("--keep-backups", type=int, default=20, help="backup runs to keep (default 20)")

    args = ap.parse_args(argv)
    try:
        if args.cmd == "detect":
            return cmd_detect(args)
        if args.cmd == "list":
            return cmd_list(args)
        if args.cmd == "connect":
            return cmd_connect(args)
        return cmd_status(args, apply=args.cmd == "sync")
    except KeyboardInterrupt:
        print("\nInterrupted.")
        return 130
    except Exception as e:  # noqa: BLE001
        print(f"error: {e}", file=sys.stderr)
        return 1
