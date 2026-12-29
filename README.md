# Void V — Heroic → Steam Sync

**Void V** is a lightweight, non-destructive Linux desktop utility (Python/Tkinter) that syncs **Heroic Games Launcher** titles into Steam (`shortcuts.vdf`) and manages **SteamGridDB** artwork for both Heroic and other **non-Steam / sideloaded** shortcuts (such as Lutris, Hydra, or RetroArch).

It also includes automatic `shortcuts.vdf` backups, customizable `JUNK_PATTERNS` filters, and a unified **All Games** tab (including uninstalled Steam account titles via manual Steam Web API lookup with local caching).

The **Free to Keep** tab manually loads active free game offers from GamerPower, filtered to Epic, GOG, Amazon/Luna, and Steam. Claimed offers and seven-day skips are stored locally.

For detailed usage instructions and CLI/GUI workflows, see [`USAGE.md`](USAGE.md).

## Key Features

* **Safe Steam synchronization:** automatically creates a `.bak` backup of `shortcuts.vdf` before writing changes and lets you restore your Steam library at any time.
* **Non-Steam & sideloaded discovery:** uncheck *"Only show games not already in Steam"* to inspect `shortcuts.vdf` and manage artwork for existing Heroic titles as well as other non-Steam shortcuts (Lutris, Hydra, RetroArch, etc.).
* **Pending games review workflow:** use **Preview pending games (`--dry-run`)** to see what would be added, inspect unwanted entries, and turn them into custom `JUNK_PATTERNS` filter rules.
* **Filters & customization:** toggle built-in filter patterns, add custom rules, filter by store (`Epic`, `GOG`, `Amazon`, `Heroic-Sideload`, `Steam shortcut`), and save/reset local preferences.
* **SteamGridDB (optional & safe):** download artwork (cover, banner, hero, and logo) when syncing or explicitly for selected existing shortcuts—designed to protect existing manual artwork from being overwritten.
* **All Games tab & Steam Web API:** cross-references locally installed titles with your Steam account via a manual trigger, keeps the protected JSON cache in `cache/steam_owned_cache.json`, and indexes its results in `cache/void_v.db`.
* **Free to Keep:** browse supported GamerPower offers, open the claim link, and track claimed or skipped games in the local SQLite database.

## Security & Privacy

* **No password or login session collection:** the app never asks for your Steam credentials or cookies.
* **Local API key storage:** when configured via the app, your API key is stored outside the repository at `~/.config/void_v/steam_web_api_config.json` with restricted file permissions (`0600`).
* **Local state:** shortcut mirrors, Steam-owned game indexes, and Free to Keep status are stored in SQLite at `cache/void_v.db`; feed responses retain the JSON fallback at `cache/f2k_feed_cache.json`.
* **Sanitized logs:** error messages and runtime logs are sanitized to prevent exposing sensitive data.

## Requirements & Running on Linux

* **Python 3** with **Tkinter** support (uses standard library modules such as `urllib`, `stat`, `json`, `datetime`, and `pathlib`).

To verify syntax and launch the application from the project directory:

```bash
python3 -m py_compile void-v.py
python3 void-v.py
```

## Contributing & Security

This project is open source so the community can test it across different setups, report issues, and help improve it—especially around **security**, **error handling**, **file parsing (`shortcuts.vdf` / `appmanifest_*.acf`)**, and **UI layout across different resolutions and scaling settings**.

1. Fork the repository and create a branch for your changes.
2. Make sure `python3 -m py_compile void-v.py` passes with no errors and that no secrets, API keys, `steamid64`, backups, or local caches are committed.
3. Open a Pull Request clearly describing what changed and how you tested it.

## License

This project is licensed under the [MIT License](LICENSE).
