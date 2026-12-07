# terraria-save-sync

**Play the same Terraria character and world on your phone and your PC.**

`terrasync` copies your players and worlds between Terraria on Android and Terraria on
Windows, macOS or Linux, over a USB cable or Wi-Fi. It notices when the same save was played on
both devices instead of silently overwriting one, it won't hand a save to a game version too
old to open it, and it backs up every file before touching it.

```
$ terrasync sync
Scanning:
  scanning documents (C:\Users\you\Documents\My Games\Terraria) ...
    6 save file(s)
  scanning android (R5XXXXXXXXX:/sdcard/Android/data/com.and.games505.TerrariaPaid) ...
    7 save file(s)
  game release: documents 319, android 319

  copy     players/Hero.plr  android -> documents
  copy     worlds/Skyland.wld  android -> documents  (new)
  CONFLICT worlds/Base.wld  (changed in more than one place since the last sync)
             documents    modified 2026-12-08 21:10  11,963,995 bytes
             android      modified 2026-12-08 19:45  11,963,955 bytes

2 change(s), 1 conflict(s), 4 file(s) already in sync.
Apply these changes? Existing files are backed up first. [y/N]
```

## Features

- **Any number of devices.** PC, Android phones and tablets over adb, a second PC folder. Each
  sync covers all of them.
- **Real conflict detection.** It remembers what every device had after the last sync. A save
  changed on one device is copied everywhere; a save changed on two devices is a conflict
  and is left alone until you choose. It compares file contents, not clocks, so a phone with
  the wrong time can't win by accident.
- **Version checks.** terrasync reads the game release stored inside each player and world file
  (decrypting the player header), shows what each device runs, and warns when a save goes to
  a device whose own saves come from an older release. Add `--strict-versions` to hold such saves
  back instead.
- **Backups.** Every file it overwrites or deletes is copied to `~/.terrasync/backups/` first
  (the last 20 syncs are kept). Every copy is checksum-verified and written under a temporary
  name before replacing the original.
- **Won't sync mid-game.** It refuses to run while Terraria is open on the PC or the phone.
- **Syncs the right files.** Players (`.plr`), player map files (`.map`) and worlds (`.wld`);
  not the game's own `.bak` files, settings or resource packs.
- **No dependencies.** Plain Python 3.9+ standard library plus `adb`. No root needed on the phone.

## Install

You need **Python 3.9+** and **adb** (Android
[platform-tools](https://developer.android.com/tools/releases/platform-tools); on macOS
`brew install android-platform-tools`, on Debian/Ubuntu `sudo apt install adb`).

```
pipx install git+https://github.com/AbhijatSaxena/terraria-save-sync
```

or without pipx:

```
git clone https://github.com/AbhijatSaxena/terraria-save-sync
cd terraria-save-sync
python -m terrasync --help
```

## Connect your phone

1. **Developer options**: Settings → About phone → tap *Build number* 7 times.
2. **USB**: turn on *USB debugging*, plug in, accept the prompt on the phone.
3. **Wi-Fi** (Android 11+): turn on *Wireless debugging*. First time only: tap *Pair device with
   pairing code* and run `adb pair IP:PORT` with the address and code it shows. After that,
   terrasync finds the phone on your Wi-Fi by itself, even though its port changes every time it
   sleeps. If your network blocks that discovery, use `terrasync connect IP:PORT` with the
   address on the main Wireless debugging screen (not the pairing one).
4. Open Terraria on the phone once so its save folder exists, then close it.

## Use

```
terrasync detect            # find save folders on this PC and on the phone
terrasync status            # dry run: what would change, any conflicts
terrasync sync              # do it (asks first; -y to skip)
```

Close Terraria on both devices before syncing. Other options:

| Command | What it does |
|---|---|
| `terrasync sync --prefer android` | Resolve conflicts by keeping the phone's copy (use any location name) |
| `terrasync sync --newest` | Resolve conflicts by keeping the most recently modified copy |
| `terrasync sync --only documents,android` | Sync only these locations |
| `terrasync sync --propagate-deletes` | A save deleted on one device is deleted everywhere (backed up first) |
| `terrasync sync --strict-versions` | Don't send saves to a device whose own saves come from an older game release |
| `terrasync list` | Show configured locations |
| `terrasync connect IP:PORT` | Connect to a phone over wireless debugging |

Locations live in `~/.terrasync/config.json`. Rename them, switch one off with
`"enabled": false`, or add your own (`"kind": "local"` with a `path`, or `"kind": "adb"` with a
device `path`).

## How conflicts work

| Since the last sync... | terrasync |
|---|---|
| The save was played on one device | Copies it to the others |
| The save is new on one device | Copies it to the others |
| A device was offline and missed a sync | Brings it up to date (doesn't mistake its old copy for new progress) |
| The save was played on **two** devices | **Conflict**: nothing is overwritten. Pick a side with `--prefer` or `--newest`; the other copy goes to the backups |
| A device played a copy that was already out of date | Conflict, for the same reason |
| Never synced before, and the copies differ | Conflict |

A Terraria save is a snapshot of the whole character or world, so two branches can't be merged:
one copy wins, and the other is kept in the backups. Syncing before and after each play
session avoids conflicts entirely.

## Steam Cloud

Steam Cloud saves are tracked by Steam in its own index, and files changed behind Steam's back
may not show up in the game or may trigger Steam's conflict dialog. So terrasync syncs the PC's
**local** saves folder (`Documents/My Games/Terraria`), and `detect` adds the Steam Cloud folder
switched off. To bring a cloud character into the sync, click the cloud icon next to it in
Terraria's character or world list to make it a local save.

## Where saves live

| Platform | Folder |
|---|---|
| Windows | `Documents\My Games\Terraria` (follows OneDrive folder redirection) |
| macOS | `~/Library/Application Support/Terraria` |
| Linux | `~/.local/share/Terraria` (Flatpak Steam: `~/.var/app/com.valvesoftware.Steam/.local/share/Terraria`) |
| Android | `/sdcard/Android/data/com.and.games505.TerrariaPaid` |
| Steam Cloud | `Steam/userdata/<id>/105600/remote` |

## FAQ

**Can I take my PC character to my phone?** Usually yes. Mobile Terraria writes an older release
number than PC Terraria (mobile 1.4.6.2.1 saves as release 319, PC as 329), but it still
loaded the PC's 329 players and worlds in testing. terrasync shows a warning for these copies;
open the save on the phone once to check, and if it doesn't load, the phone's previous copy is
in `~/.terrasync/backups/`. Phone → PC always works.

**Does it need root?** No. adb can read the game's folder in `Android/data` (tested on Android
17, Samsung Galaxy S25 Ultra).

**iOS / consoles?** Not supported. They don't expose save files.

**tModLoader?** Not yet (`.tplr`/`.twld` are ignored).

## Development

```
python -m unittest discover -s tests
```

Inspired by [terrADBsync](https://github.com/Zyd8/terrADBsync) by Zyd8; this is an independent
rewrite.

Not affiliated with or endorsed by Re-Logic or 505 Games. Terraria is a trademark of Re-Logic.
Back up your saves; use at your own risk.

## License

[MIT](LICENSE)
