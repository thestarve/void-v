# Usage Guide — Void V (`Heroic → Steam Sync`)

This guide covers how to install the Linux `.desktop` launcher, configure optional API keys, use the graphical interface, and run **Void V** from the terminal.

---

## 1. System Dependencies (`tkinter`)

**Void V** uses Python's built-in `tkinter` module for its graphical interface. Some Linux distributions do not include Tk bindings in their default Python installation, so you may need to install them before running `void-v.py`.

### Install `tkinter` by Linux distribution

* **Fedora / Nobara:**
  ```bash
  sudo dnf install python3-tkinter
  ```
* **Ubuntu / Debian / Linux Mint:**
  ```bash
  sudo apt update && sudo apt install python3-tk
  ```
* **Arch Linux / EndeavourOS / Manjaro:**
  ```bash
  sudo pacman -S tk
  ```
* **openSUSE (Tumbleweed / Leap):**
  ```bash
  sudo zypper install python3-tk
  ```

### Verify that `tkinter` is available

Run the following command in your terminal:

```bash
python3 -c "import tkinter; print('tkinter OK')"
```

*Verification:* The command prints `tkinter OK` and exits without `ModuleNotFoundError: No module named 'tkinter'`.

---

## 2. Installing the Linux `.desktop` Launcher

The `void-v.desktop` file in the repository root is a template using placeholder paths so it works on any machine. Follow the steps below to register **Void V** in your application menu.

### Option A — Automatic setup (recommended)

Run these commands from inside the repository root (the folder containing `void-v.py`):

```bash
PROJECT_DIR="$(pwd)"
mkdir -p ~/.local/share/applications

cat <<EOF> ~/.local/share/applications/void-v.desktop
[Desktop Entry]
Type=Application
Name=Void V
GenericName=Heroic → Steam Sync
Comment=Sync Heroic Games Launcher titles with Steam on Linux
Exec=/usr/bin/env python3 "$PROJECT_DIR/void-v.py"
Path=$PROJECT_DIR
Icon=$PROJECT_DIR/assets/icon.png
Terminal=false
Categories=Utility;Game;
StartupNotify=true
EOF

chmod +x ~/.local/share/applications/void-v.desktop
update-desktop-database ~/.local/share/applications 2>/dev/null || true
```

> **Why `cat <<EOF` instead of `sed`?** It writes the exact absolute path of your current folder directly, avoiding broken placeholders or missing slashes. Including `Path=` also ensures relative files like `cache/` and `JUNK_PATTERNS.json` are resolved inside the project directory.

### Option B — Manual setup

1. Copy `void-v.desktop` to `~/.local/share/applications/void-v.desktop`.
2. Open the copied file in a text editor and replace the placeholder paths with your actual full path (no `~` or relative paths):
   * `Exec=/usr/bin/env python3 "/full/path/to/heroic_to_steam_app/void-v.py"`
   * `Path=/full/path/to/heroic_to_steam_app`
   * `Icon=/full/path/to/heroic_to_steam_app/assets/icon.png`
3. Make it executable and refresh the desktop database:
   ```bash
   chmod +x ~/.local/share/applications/void-v.desktop
   update-desktop-database ~/.local/share/applications 2>/dev/null || true
   ```

### Verify and troubleshoot

If **Void V** does not appear in your menu or fails to open when clicked:

1. **Validate the `.desktop` syntax:**
   ```bash
   desktop-file-validate ~/.local/share/applications/void-v.desktop
   ```
2. **Test the exact `Exec=` line in your terminal** to see any error output:
   ```bash
   /usr/bin/env python3 "$(pwd)/void-v.py"
   ```
3. **Log out and back in** (or wait a few seconds) if your desktop environment caches application menu entries.
4. **If you move the repository folder later**, rerun Option A from the new folder.

---

## 3. Optional API Keys Setup

**Void V** works without any external API keys for basic Heroic-to-Steam syncing. Two optional integrations expand its features:

### SteamGridDB API Key (artwork: cover, banner, hero, logo, icon)
1. Log in to **SteamGridDB** and go to your profile settings (`Preferences` → `API`) `https://www.steamgriddb.com/profile/preferences/api`.
2. Generate or copy your **API Key**.
3. Open the **SteamGridDB** tab in **Void V**, paste your key, and test the connection.
4. Choose which artwork types to download in the **SteamGridDB** tab. The key is used for both automatic downloads during sync and manual artwork downloads.

### Steam Web API Key (account library lookup in the All Games tab)
1. Log in to the official Steam developer portal at `https://steamcommunity.com/dev/apikey`.
2. Register a domain name (for example, `localhost` or `void-v`) and generate your **Steam Web API Key**.
3. When you trigger the Steam account lookup in the **All Games** tab, **Void V** prompts for the key if it is not yet configured.
4. The key is stored locally outside the repository at `~/.config/void_v/steam_web_api_config.json` with restricted permissions (`0600`).
> **Note on game count differences:** The Steam Web API (`GetOwnedGames`) may return fewer titles than the Steam client. Free-to-Play games without recorded playtime, games marked as Private, Family Sharing titles, and certain demos/tools are omitted by the API by design.

---

## 4. Using the Graphical Interface (GUI)

1. **Select a Steam account:** choose your *Steam User ID* in the top bar.
2. **Preview pending games (`--dry-run`):** inspect which Heroic titles would be added without modifying `shortcuts.vdf`.
3. **Configure filters (`JUNK_PATTERNS`):**
   * Toggle default filter rules to skip unwanted entries (demos, tools, redistributables, etc.) and save your local preferences.
   * Promote pending unwanted titles directly into custom `JUNK_PATTERNS` rules.
   * Filter by Heroic store (*Epic*, *GOG*, *Amazon*, *Heroic-Sideload*) or choose *Steam shortcut* for non-Heroic shortcuts. Hide `[FILTERED]` log lines or uncheck **Only show games not already in Steam** to include existing shortcuts.
4. **Save or sync changes:** select pending titles and click **Save / Sync**. Selections and pending changes are stored locally until this action. Close Steam first (unless you explicitly allow it to be running). Void V creates a `.bak` backup of `shortcuts.vdf` before writing changes. To download artwork for newly added games during this step, enable **Download SteamGridDB artwork when syncing**.
5. **Download artwork for selected games already in Steam:**
   * In the **Sync** tab, uncheck **Only show games not already in Steam** to show existing Heroic titles and other shortcuts in the selected account's `shortcuts.vdf`. Existing rows are unchecked by default.
   * Select the existing games you want and click **Download selected artwork**. This downloads artwork only for selected shortcuts already in Steam; it does not add them again. Selected pending Heroic games are ignored by this action.
   * Close Steam first; downloaded icon paths are queued locally and are written to `shortcuts.vdf` on **Save / Sync**. If Steam is open and running is not allowed, artwork files may download but the shortcut changes stay queued.
6. **Download artwork for all existing games:** the **SteamGridDB** tab also has **Download artwork for all games already in Steam**, which runs the batch download for shortcuts with a title and AppID in the selected account's `shortcuts.vdf`. Use the Sync-tab action above when you only want a few.
7. **Restore if needed:** use the **Restore** action to revert `shortcuts.vdf` from its `.bak` backup.
8. **Browse all games:** open the **All Games** tab to cross-reference locally installed titles with cached Steam account data (`cache/steam_owned_cache.json`).
9. **Find free-to-keep offers:** open **Free to Keep** to fetch active GamerPower game offers for Epic, GOG, Amazon/Luna, and Steam in the background; **Refresh offers** fetches them again. Use **Open** to visit an offer's claim link, then mark it **[Claimed]** or **[Skip]**. Skipped offers return after seven days; the status filters can show or hide Pending, Claimed, and Skip entries.

---

## 5. Terminal Usage & CLI Flags

You can validate the script, display help, or pass startup flags directly from the terminal.

### View all available commands

```bash
python3 void-v.py --help
```

### CLI reference

| Command / Flag | Description |
| :--- | :--- |
| `python3 void-v.py` | Launch the graphical interface normally. |
| `--help` / `-h` | Show all supported flags, descriptions, and examples in the terminal. |
| `--dry-run` | Preview pending games on startup without modifying `shortcuts.vdf`. |
| `--quiet-filter` | Hide `[FILTRADO]` lines in the log during scanning or dry-run. |
| `--allow-steam-running` | Allow execution even while Steam processes are running (use with caution). |
| `--restore` | Trigger restoring `shortcuts.vdf` from the `.bak` backup on startup. |
| `--user-id <ID>` | Preselect a specific Steam User ID on startup. |

### Examples

```bash
# Check Python syntax before running or committing
python3 -m py_compile void-v.py && echo "OK"

# Launch in dry-run mode while hiding filtered log entries
python3 void-v.py --dry-run --quiet-filter

# Preselect a specific Steam User ID
python3 void-v.py --user-id 123456789

# Allow running while Steam is open
python3 void-v.py --allow-steam-running

# Trigger library restore from backup on startup
python3 void-v.py --restore
```

---

## 6. Local Files & Paths

* **Steam Web API key:** `~/.config/void_v/steam_web_api_config.json` (`0600`)
* **SQLite state and shortcut mirror:** `cache/void_v.db` (WAL mode)
* **Owned games cache:** `cache/steam_owned_cache.json`
* **Free-to-keep feed cache:** `cache/f2k_feed_cache.json`
* **Free-to-keep status:** `f2k_state` table in `cache/void_v.db` (legacy status JSON files are migrated)
* **Backup files:** `*.bak` alongside `shortcuts.vdf` (ignored by Git)
* **Local filter preferences:** `JUNK_PATTERNS.json` (ignored by Git)

### Native vs. Flatpak Client Paths

**Void V** checks both native and Flatpak locations automatically:

- **Heroic Games Launcher:** `~/.config/heroic` (native) and `~/.var/app/com.heroicgameslauncher.hgl/config/heroic` (Flatpak)
- **Steam:** `~/.local/share/Steam` / `~/.steam/steam` (native) and `~/.var/app/com.valvesoftware.Steam/.local/share/Steam` / `~/.var/app/com.valvesoftware.Steam/.steam/steam` (Flatpak)

If only one client is present or initialized on the machine, the interface remains usable without crashing and disables only actions that require the missing component.