# Void V — Heroic → Steam Sync

**Void V** bridges the gap between the Heroic Games Launcher and Steam vaults on Linux. It provides a lightweight Python/Tkinter desktop GUI to sync games from **Heroic** to **Steam**, featuring automatic `shortcuts.vdf` backups, customizable filters (`JUNK_PATTERNS`), optional **SteamGridDB** artwork downloads, and a unified **All Games** tab (including uninstalled Steam account titles via manual Steam Web API lookup and local caching).

## Key Features

- **Safe Steam synchronization:** automatically creates a `.bak` backup of `shortcuts.vdf` before writing changes and lets you restore your library if needed.
- **Pending games review workflow:** use **Ver jogos pendentes (`--dry-run`)** to preview what will be added, inspect unwanted entries, and turn them into `JUNK_PATTERNS` filter rules.
- **Filters & customization:** toggle default filter patterns, add custom rules, filter by store, and save/reset local preferences.
- **SteamGridDB (optional):** automatically download artwork (cover, banner, hero, and logo) while syncing when an API key is configured.
- **All Games tab & Steam Web API:** cross-references locally installed titles with your Steam account via a manual trigger, caches results locally in `cache/steam_owned_cache.json`, and avoids duplicating already installed games (`appmanifest_*.acf`).

## Security & Privacy

- **No password or login session collection:** the app never asks for your Steam credentials or cookies.
- **Local API key storage:** when set via the modal, your Steam Web API key is stored outside the repository at `~/.config/heroic-to-steam/api_config.json` with restricted file permissions (`0600`).
- **Sanitized logs:** error messages and runtime logs are sanitized to prevent exposing sensitive data.

## Requirements & Running on Linux

- **Python 3** with `tkinter` support (uses standard library modules such as `urllib`, `stat`, `json`, `datetime`, and `pathlib`).

To check syntax and launch the application from the project directory:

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
