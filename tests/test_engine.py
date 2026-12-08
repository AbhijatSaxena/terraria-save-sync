"""End-to-end tests with three local folders standing in for Steam, Documents and a phone.
Run: python -m unittest discover -s tests"""
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from terrasync.cli import main  # noqa: E402


def write(root, rel, data, mtime=None):
    p = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(data)
    if mtime:
        os.utime(p, (mtime, mtime))


def read(root, rel):
    p = os.path.join(root, *rel.split("/"))
    if not os.path.exists(p):
        return None
    with open(p, "rb") as f:
        return f.read()


class SyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.home = os.path.join(self.tmp, "home")
        self.a = os.path.join(self.tmp, "steam")   # lowercase folders, like Steam Cloud
        self.b = os.path.join(self.tmp, "docs")    # Players/Worlds
        self.c = os.path.join(self.tmp, "phone")
        for d in (self.a, self.b, self.c):
            os.makedirs(d)
        os.makedirs(self.home)
        cfg = {"locations": [
            {"name": "steam", "kind": "local", "path": self.a, "lowercase": True},
            {"name": "docs", "kind": "local", "path": self.b},
            {"name": "phone", "kind": "local", "path": self.c},
        ]}
        with open(os.path.join(self.home, "config.json"), "w") as f:
            json.dump(cfg, f)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def sync(self, *extra):
        return main(["--home", self.home, "sync", "--yes", "--force", *extra])

    def test_new_files_spread_with_each_locations_folder_case(self):
        write(self.a, "players/Hero.plr", b"p1")
        write(self.a, "players/Hero/abc.map", b"m1")
        write(self.c, "Worlds/My World's.wld", b"w1")
        write(self.a, "players/Hero.plr.bak", b"ignored")
        self.assertEqual(self.sync(), 0)
        self.assertEqual(read(self.b, "Players/Hero.plr"), b"p1")
        self.assertEqual(read(self.b, "Players/Hero/abc.map"), b"m1")
        self.assertEqual(read(self.a, "worlds/My World's.wld"), b"w1")
        self.assertEqual(read(self.c, "Players/Hero.plr"), b"p1")
        self.assertIsNone(read(self.b, "Players/Hero.plr.bak"))

    def test_one_sided_change_wins_even_if_older_timestamp(self):
        for r in (self.a, self.b, self.c):
            write(r, "players/X.plr", b"v1", mtime=2_000_000_000)
        self.sync()
        write(self.c, "players/X.plr", b"v2", mtime=1_000_000_000)  # phone clock behind
        self.sync()
        self.assertEqual(read(self.a, "players/X.plr"), b"v2")
        self.assertEqual(read(self.b, "players/X.plr"), b"v2")

    def test_conflict_is_left_alone_then_resolved(self):
        for r in (self.a, self.b, self.c):
            write(r, "worlds/W.wld", b"base")
        self.sync()
        write(self.a, "worlds/W.wld", b"pc", mtime=1_700_000_100)
        write(self.c, "worlds/W.wld", b"phone", mtime=1_700_000_200)
        self.sync()
        self.assertEqual(read(self.a, "worlds/W.wld"), b"pc")
        self.assertEqual(read(self.c, "worlds/W.wld"), b"phone")
        self.assertEqual(read(self.b, "worlds/W.wld"), b"base")
        self.sync("--prefer", "steam")
        for r in (self.a, self.b, self.c):
            self.assertEqual(read(r, "worlds/W.wld"), b"pc")
        backups = os.path.join(self.home, "backups")
        found = [os.path.join(d, f) for d, _, fs in os.walk(backups) for f in fs]
        self.assertTrue(any(read(os.path.dirname(p), os.path.basename(p)) == b"phone" for p in found))

    def test_newest_resolves_conflict(self):
        for r in (self.a, self.c):
            write(r, "worlds/W.wld", b"x")
        self.sync("--only", "steam,phone", "--strict-versions")
        write(self.a, "worlds/W.wld", b"pc", mtime=1_700_000_100)
        write(self.c, "worlds/W.wld", b"phone", mtime=1_700_000_200)
        self.sync("--only", "steam,phone", "--newest")
        self.assertEqual(read(self.a, "worlds/W.wld"), b"phone")

    def test_location_offline_during_sync_is_not_mistaken_for_a_change(self):
        for r in (self.a, self.b, self.c):
            write(r, "players/X.plr", b"v1")
        self.sync()
        write(self.a, "players/X.plr", b"v2")
        self.sync("--only", "steam,docs")       # phone "offline"
        self.sync()                             # phone back with its old v1
        self.assertEqual(read(self.c, "players/X.plr"), b"v2")
        self.assertEqual(read(self.a, "players/X.plr"), b"v2")

    def test_delete_restored_by_default_propagated_on_request(self):
        for r in (self.a, self.b, self.c):
            write(r, "players/X.plr", b"v1")
        self.sync()
        os.remove(os.path.join(self.c, "players", "X.plr"))
        self.sync()
        self.assertEqual(read(self.c, "players/X.plr"), b"v1")
        os.remove(os.path.join(self.c, "players", "X.plr"))
        self.sync("--propagate-deletes")
        self.assertIsNone(read(self.a, "players/X.plr"))
        self.assertIsNone(read(self.b, "players/X.plr"))

    def test_change_made_on_an_out_of_date_copy_is_a_conflict(self):
        for r in (self.a, self.b, self.c):
            write(r, "players/X.plr", b"v1")
        self.sync()
        write(self.a, "players/X.plr", b"pc-progress")
        self.sync("--only", "steam,docs")       # phone offline, misses it
        write(self.c, "players/X.plr", b"phone-progress-on-old-copy")
        self.sync()
        self.assertEqual(read(self.a, "players/X.plr"), b"pc-progress")
        self.assertEqual(read(self.c, "players/X.plr"), b"phone-progress-on-old-copy")
        self.sync("--prefer", "phone")
        self.assertEqual(read(self.a, "players/X.plr"), b"phone-progress-on-old-copy")

    def test_newer_game_release_is_copied_with_a_warning_by_default(self):
        import struct
        wld = lambda rel, body: struct.pack("<i", rel) + b"\0" * 12 + body  # noqa: E731
        write(self.a, "worlds/PC.wld", wld(329, b"pc"))
        write(self.c, "Worlds/Phone.wld", wld(319, b"phone"))
        self.sync("--only", "steam,phone")
        self.assertEqual(read(self.c, "Worlds/PC.wld"), wld(329, b"pc"))

    def test_strict_versions_holds_newer_saves_back(self):
        import struct
        wld = lambda rel, body: struct.pack("<i", rel) + b"\0" * 12 + body  # noqa: E731
        write(self.a, "worlds/PC.wld", wld(329, b"pc"))
        write(self.c, "Worlds/Phone.wld", wld(319, b"phone"))
        self.sync("--only", "steam,phone", "--strict-versions")
        self.assertIsNotNone(read(self.a, "worlds/Phone.wld"))   # older -> newer game: fine
        self.assertIsNone(read(self.c, "Worlds/PC.wld"))          # newer -> older game: held back
        # the PC re-saves the phone's world with its newer release: the phone keeps its copy
        write(self.a, "worlds/Phone.wld", wld(329, b"phone+pc"))
        self.sync("--only", "steam,phone", "--strict-versions")
        self.assertEqual(read(self.c, "Worlds/Phone.wld"), wld(319, b"phone"))
        # and if the phone then plays its old copy, that's a conflict, not a silent overwrite
        write(self.c, "Worlds/Phone.wld", wld(319, b"phone2"))
        self.sync("--only", "steam,phone", "--strict-versions")
        self.assertEqual(read(self.a, "worlds/Phone.wld"), wld(329, b"phone+pc"))

    def test_release_headers(self):
        import struct
        from terrasync.versions import aes128_decrypt_block, release_from_header
        # FIPS-197 appendix C.1 test vector for the AES used to read .plr headers
        self.assertEqual(aes128_decrypt_block(bytes(range(16)),
                                              bytes.fromhex("69c4e0d86a7b0430d8cdb78070b4c55a")).hex(),
                         "00112233445566778899aabbccddeeff")
        self.assertIsNone(release_from_header("players/x.plr", b"short"))
        self.assertEqual(release_from_header("worlds/x.wld", struct.pack("<i", 279) + b"\0" * 12), 279)

    def test_restore_puts_a_backup_back_and_the_next_sync_spreads_it(self):
        for r in (self.a, self.b, self.c):
            write(r, "players/X.plr", b"v1")
        self.sync()
        write(self.c, "players/X.plr", b"v2-oops")
        self.sync()                               # v1 on steam and docs goes to the backups
        self.assertEqual(read(self.b, "players/X.plr"), b"v2-oops")
        rc = main(["--home", self.home, "restore", "latest", "--file", "X", "--from", "docs",
                   "--to", "phone", "--yes", "--force"])
        self.assertEqual(rc, 0)
        self.assertEqual(read(self.c, "players/X.plr"), b"v1")
        self.sync()
        for r in (self.a, self.b):
            self.assertEqual(read(r, "players/X.plr"), b"v1")

    def test_leftover_temp_files_are_removed(self):
        write(self.b, "players/X.plr", b"v1")
        write(self.b, "players/X.plr.terrasync-tmp", b"half")
        self.sync()
        self.assertIsNone(read(self.b, "players/X.plr.terrasync-tmp"))
        self.assertEqual(read(self.c, "players/X.plr"), b"v1")

    def test_unicode_names_with_redirected_output(self):
        import subprocess
        write(self.a, "worlds/Café ☃.wld", b"w")
        env = dict(os.environ, PYTHONIOENCODING="cp1252")   # what a redirected Windows console uses
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        p = subprocess.run([sys.executable, "-m", "terrasync", "--home", self.home, "sync", "-y", "--force"],
                           cwd=root, env=env, capture_output=True)
        self.assertEqual(p.returncode, 0, p.stderr.decode("utf-8", "replace"))
        self.assertIn("Café ☃.wld", p.stdout.decode("utf-8"))
        self.assertEqual(read(self.c, "Worlds/Café ☃.wld"), b"w")

    def test_saves_only_in_a_switched_off_location_are_pointed_out(self):
        import contextlib
        import io
        cfg_path = os.path.join(self.home, "config.json")
        with open(cfg_path) as f:
            cfg = json.load(f)
        cfg["locations"][0]["enabled"] = False
        with open(cfg_path, "w") as f:
            json.dump(cfg, f)
        write(self.a, "players/CloudOnly.plr", b"c")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            main(["--home", self.home, "status", "--force"])
        self.assertIn("only in 'steam'", out.getvalue())
        self.assertIn("CloudOnly", out.getvalue())

    def test_no_arguments_shows_help(self):
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(main([]), 0)
        self.assertIn("restore", out.getvalue())

    def test_status_changes_nothing(self):
        write(self.a, "players/X.plr", b"v1")
        main(["--home", self.home, "status", "--force"])
        self.assertIsNone(read(self.b, "players/X.plr"))


if __name__ == "__main__":
    unittest.main()
