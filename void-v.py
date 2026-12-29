#!/usr/bin/env python3
"""GUI and CLI for syncing Heroic Launcher libraries with Steam."""

import argparse
import http.client
import io
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import tkinter as tk
import unicodedata
import zlib
import webbrowser
import stat
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from datetime import datetime, timezone
from bisect import bisect_right
import threading
from concurrent.futures import ThreadPoolExecutor
from tkinter import messagebox, ttk
from typing import Callable, Dict, List, Optional, Tuple

try:
    import vdf
except ImportError:
    root = tk.Tk()
    root.withdraw()
    messagebox.showerror(
        "Missing dependency",
        "The 'vdf' library was not found.\nInstall it from a terminal with:\npip install --user vdf",
    )
    sys.exit(1)

try:
    import requests
except ImportError:
    requests = None


# ==================== DEFAULT COLOR PALETTE ====================

PALETTE = {
    "bg_main": "#18181B",           # Main background
    "bg_secondary": "#242428",      # Secondary background
    "bg_card": "#303036",           # Cards and panels
    "purple": "#9500FF",            # Primary purple
    "purple_hover": "#AD33FF",      # Purple hover state
    "green": "#00D68F",             # Primary green
    "green_hover": "#22F17C",       # Green hover state
    "border": "#3F3F46",            # Borders
    "danger": "#E41212",            # Danger / Warning
    "attention": "#FA5615",         # Attention / Warning
    "attention_hover": "#FA8715",   # Attention hover state
    "fg_main": "#F4F4F5",           # Primary text
    "fg_muted": "#A1A1AA",          # Secondary text
    "fg_warning": "#FA5615",        # Warning text
    "on_warning": "#FFFFFF",        # Text on warning colors
    "on_accent": "#FFFFFF",         # Text on accent color
    "on_green": "#09090B",          # Text on green color
    "scrollbar_arrow": "#09090B",   # Scrollbar arrow color
}


# ==================== DEFAULT SETTINGS & TOOLTIPS ====================

# (label, regex, default_enabled, tooltip)
DEFAULT_JUNK_ITEMS: List[Tuple[str, str, bool, str]] = [
    ("Redistributables", r"\bredistributable(s)?\b", True, "Filters dependency packages such as VC++ Redistributables and runtimes."),
    ("Redist", r"\bredist\b", True, "Filters entries marked 'redist' that are not playable games."),
    ("Dedicated Server", r"\bdedicated\s*server\b", True, "Filters dedicated server entries (for example, Dedicated Server)."),
    ("Server Tools", r"\bserver\s*tool(s)?\b", True, "Filters auxiliary server tools."),
    ("Soundtrack", r"\bsoundtrack\b", True, "Filters standalone soundtracks."),
    ("OST", r"\bost\b", True, "Filters entries containing the abbreviation Original Soundtrack (OST)."),
    ("Artbook", r"\bartbook\b", True, "Filters digital artbooks."),
    ("Wallpapers", r"\bwallpapers?\b", True, "Filters wallpaper packs."),
    ("Public Testing", r"\bpublic\s*testing\b", True, "Filters public testing branches (for example, Public Testing)."),
    ("Playtest", r"\bplaytest\b", True, "Filters temporary playtest builds."),
    ("Closed Beta", r"\bclosed\s*beta\b", True, "Filters closed beta builds."),
    ("Open Beta", r"\bopen\s*beta\b", True, "Filters open beta builds."),
    ("Beta Testing", r"\bbeta\s*test(ing)?\b", True, "Filters beta testing entries."),
    ("PTS", r"\bpts\b", True, "Filters Public Test Servers or realms (PTS)."),
    ("SDK", r"\bsdk\b", True, "Filters software development kits (SDKs)."),
    ("Level Editor", r"\blevel\s*editor\b", True, "Filters level and map editors."),
    ("Mod Kit", r"\bmod\s*kit\b", True, "Filters mod creation tools."),
    ("Benchmark Tool", r"\bbenchmark\s*tool\b", True, "Filters standalone benchmarking tools."),
    ("Demo", r"\bdemo\b", False, "Filters titles containing 'Demo'. Disabled by default so demos remain visible."),
]
JUNK_PATTERNS = DEFAULT_JUNK_ITEMS

BLOCKED_APP_NAMES = {
    "gog-redist",
}

APP_DIR = Path(__file__).resolve().parent
FILTER_CONFIG_PATH = APP_DIR / "JUNK_PATTERNS.json"
LEGACY_FILTER_CONFIG_PATH = APP_DIR / "heroic_to_steam_filters.json"
CACHE_DIR = APP_DIR / "cache"
DATABASE_PATH = CACHE_DIR / "void_v.db"
SGDB_BASE_URL = "https://www.steamgriddb.com/api/v2"
SGDB_API_KEY_URL = "https://www.steamgriddb.com/profile/preferences/api"
F2K_API_URL = "https://www.gamerpower.com/api/giveaways?type=game"
F2K_SKIP_COOLDOWN_SECONDS = 7 * 86400


def normalize_f2k_store(platforms: str) -> str:
    """Map GamerPower platform labels to the supported storefront names."""
    value = str(platforms or "").casefold()
    if any(token in value for token in ("amazon", "prime gaming", "primegaming", "luna")):
        return "Luna"
    if "epic" in value:
        return "Epic"
    if "gog" in value:
        return "GOG"
    if "steam" in value:
        return "Steam"
    return ""


def normalize_f2k_offer(raw: dict) -> Optional[Dict[str, str]]:
    """Normalize a GamerPower offer, dropping unsupported or incomplete entries."""
    if not isinstance(raw, dict):
        return None
    offer_type = str(raw.get("type", "")).strip()
    if offer_type and offer_type.casefold() != "game":
        return None
    status = str(raw.get("status", "")).strip()
    if status and status.casefold() != "active":
        return None

    title = str(raw.get("title", "")).strip()
    raw_store = str(raw.get("platforms") or raw.get("raw_store") or raw.get("store") or "")
    store = normalize_f2k_store(raw_store)
    if not title or not store:
        return None

    url = ""
    for candidate in (
        raw.get("url"),
        raw.get("open_giveaway_url"),
        raw.get("open_giveaway"),
        raw.get("gamerpower_url"),
    ):
        parsed = urllib.parse.urlparse(str(candidate or "").strip())
        if parsed.scheme in ("http", "https") and parsed.netloc:
            url = parsed.geturl()
            break
    if not url:
        return None

    raw_id = raw.get("id")
    item_id = str(raw_id).strip() if raw_id is not None else ""
    if not item_id:
        item_id = re.sub(r"\s+", " ", title.casefold()).strip()
    key = f"{store.casefold()}:{item_id}"
    return {
        "id": item_id,
        "key": key,
        "title": title,
        "store": store,
        "url": url,
        "raw_store": raw_store,
        "type": offer_type or "game",
        "worth": str(raw.get("worth", "") or ""),
        "end_date": str(raw.get("end_date", "") or ""),
    }


def sort_f2k_offers(offers: List[Dict[str, str]]) -> List[Dict[str, str]]:
    """Return offers sorted alphabetically by store and then title."""
    return sorted(
        offers,
        key=lambda offer: (
            offer["store"].casefold(),
            normalize_title(offer["title"]),
        ),
    )


def normalize_title(title: object) -> str:
    """Create a case- and accent-insensitive title key for local lookups."""
    value = unicodedata.normalize("NFKD", str(title or ""))
    return "".join(char for char in value if not unicodedata.combining(char)).casefold().strip()


def init_db(
    db_path: Optional[Path] = None,
    cache_dir: Optional[Path] = None,
) -> sqlite3.Connection:
    """Create the local SQLite schema and migrate legacy Free to Keep status files."""
    target = db_path or DATABASE_PATH
    source_cache = cache_dir or CACHE_DIR
    target.parent.mkdir(parents=True, exist_ok=True)
    db_fd = os.open(target, os.O_CREAT | os.O_RDWR, stat.S_IRUSR | stat.S_IWUSR)
    try:
        os.fchmod(db_fd, stat.S_IRUSR | stat.S_IWUSR)
    finally:
        os.close(db_fd)
    connection = sqlite3.connect(str(target))
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA journal_mode = WAL")
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS app_meta (
            key TEXT PRIMARY KEY,
            value TEXT,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS steam_shortcuts (
            steam_account_id TEXT NOT NULL,
            app_id INTEGER,
            app_name TEXT NOT NULL,
            source_store TEXT NOT NULL DEFAULT '',
            source_key TEXT NOT NULL,
            exe_path TEXT NOT NULL DEFAULT '',
            start_dir TEXT NOT NULL DEFAULT '',
            launch_options TEXT NOT NULL DEFAULT '',
            icon_path TEXT NOT NULL DEFAULT '',
            shortcut_path TEXT NOT NULL DEFAULT '',
            tags_json TEXT NOT NULL DEFAULT '[]',
            is_selected INTEGER NOT NULL DEFAULT 0,
            is_junk_filtered INTEGER NOT NULL DEFAULT 0,
            dirty_status TEXT NOT NULL DEFAULT 'clean'
                CHECK (dirty_status IN ('clean', 'insert', 'update', 'delete')),
            vdf_mtime_seen REAL,
            updated_at TEXT NOT NULL,
            vdf_key TEXT NOT NULL DEFAULT '',
            vdf_entry_json TEXT NOT NULL DEFAULT '{}',
            UNIQUE (steam_account_id, source_key)
        );
        CREATE INDEX IF NOT EXISTS idx_steam_shortcuts_dirty
            ON steam_shortcuts (dirty_status);
        CREATE TABLE IF NOT EXISTS steam_owned_games (
            steam_account_id TEXT NOT NULL,
            app_id TEXT NOT NULL,
            title TEXT NOT NULL,
            normalized_title TEXT NOT NULL,
            source_cache TEXT NOT NULL,
            synced_at TEXT NOT NULL,
            PRIMARY KEY (steam_account_id, app_id)
        );
        CREATE INDEX IF NOT EXISTS idx_steam_owned_normalized
            ON steam_owned_games (steam_account_id, normalized_title);
        CREATE TABLE IF NOT EXISTS discovered_games (
            game_uid TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            normalized_title TEXT NOT NULL,
            store TEXT NOT NULL,
            app_id TEXT NOT NULL DEFAULT '',
            install_path TEXT NOT NULL DEFAULT '',
            launch_uri TEXT NOT NULL DEFAULT '',
            is_installed INTEGER NOT NULL DEFAULT 0,
            is_junk INTEGER NOT NULL DEFAULT 0,
            junk_reason TEXT NOT NULL DEFAULT '',
            is_selected INTEGER NOT NULL DEFAULT 0,
            last_seen_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_discovered_store_title
            ON discovered_games (store, normalized_title);
        CREATE TABLE IF NOT EXISTS f2k_offers (
            item_key TEXT PRIMARY KEY,
            external_id TEXT NOT NULL DEFAULT '',
            title TEXT NOT NULL,
            normalized_title TEXT NOT NULL,
            store TEXT NOT NULL CHECK (store IN ('Epic', 'GOG', 'Luna', 'Steam')),
            raw_store TEXT NOT NULL DEFAULT '',
            offer_type TEXT NOT NULL DEFAULT '',
            store_url TEXT NOT NULL,
            worth TEXT NOT NULL DEFAULT '',
            end_date TEXT NOT NULL DEFAULT '',
            fetched_at TEXT NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1
        );
        CREATE INDEX IF NOT EXISTS idx_f2k_store_title
            ON f2k_offers (store, normalized_title);
        CREATE TABLE IF NOT EXISTS f2k_state (
            item_key TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            store TEXT NOT NULL CHECK (store IN ('Epic', 'GOG', 'Luna', 'Steam')),
            status TEXT NOT NULL CHECK (status IN ('claimed', 'skipped')),
            stamped_at REAL NOT NULL,
            expires_at REAL
        );
        CREATE INDEX IF NOT EXISTS idx_f2k_state_expires
            ON f2k_state (expires_at);
        CREATE TABLE IF NOT EXISTS sgdb_cache (
            cache_key TEXT PRIMARY KEY,
            game_title TEXT NOT NULL,
            sgdb_game_id TEXT NOT NULL DEFAULT '',
            asset_type TEXT NOT NULL DEFAULT '',
            local_path TEXT NOT NULL DEFAULT '',
            remote_url TEXT NOT NULL DEFAULT '',
            fetched_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS action_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            level TEXT NOT NULL,
            domain TEXT NOT NULL,
            message TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """
    )
    _migrate_legacy_f2k_state(connection, source_cache)
    return connection


def _migrate_legacy_f2k_state(connection: sqlite3.Connection, cache_dir: Path) -> None:
    """Import old status JSON files once and remove them only after a valid import."""
    marker = connection.execute(
        "SELECT value FROM app_meta WHERE key = 'legacy_f2k_state_migrated'"
    ).fetchone()
    if marker:
        return

    migration_complete = True
    for filename, status in (
        ("claimed_list.json", "claimed"),
        ("skipped_cooldown.json", "skipped"),
    ):
        path = cache_dir / filename
        if not path.is_file():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("expected a JSON object")
            with connection:
                for item_key, item in payload.items():
                    if not isinstance(item_key, str) or not isinstance(item, dict):
                        continue
                    title = str(item.get("title", "")).strip()
                    store = normalize_f2k_store(item.get("store", ""))
                    stamped = item.get("stamped_at")
                    if (
                        not title
                        or store not in {"Epic", "GOG", "Luna", "Steam"}
                        or isinstance(stamped, bool)
                        or not isinstance(stamped, (int, float))
                    ):
                        continue
                    expires = stamped + F2K_SKIP_COOLDOWN_SECONDS if status == "skipped" else None
                    connection.execute(
                        """
                        INSERT OR IGNORE INTO f2k_state
                            (item_key, title, store, status, stamped_at, expires_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (item_key, title, store, status, float(stamped), expires),
                    )
            path.unlink()
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            migration_complete = False
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            with connection:
                connection.execute(
                    "INSERT INTO action_log (level, domain, message, created_at) VALUES (?, ?, ?, ?)",
                    ("warning", "migration", f"Could not migrate {filename}: {exc}", now),
                )

    if migration_complete:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with connection:
            connection.execute(
                """
                INSERT OR REPLACE INTO app_meta (key, value, updated_at)
                VALUES ('legacy_f2k_state_migrated', '1', ?)
                """,
                (now,),
            )


def write_json_atomically(path: Path, payload: dict) -> None:
    """Persist a JSON object by replacing its destination atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_name, path)
    except (OSError, TypeError, ValueError):
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise
    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass


# ==================== TOOLTIPS & VISUAL COMPONENTS ====================

class ToolTip:
    """Show a lightweight hint when the pointer hovers over a widget."""

    def __init__(self, widget: tk.Widget, text: str):
        """Bind enter, leave, and click events to the tooltip."""
        self.widget = widget
        self.text = text
        self.tip_window: Optional[tk.Toplevel] = None
        widget.bind("<Enter>", self._show, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _show(self, _event=None):
        """Create and position the tooltip window when the pointer enters the widget."""
        if self.tip_window or not self.text:
            return
        x = self.widget.winfo_rootx() + 10
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        tw = tk.Toplevel(self.widget)
        tw.wm_overrideredirect(True)
        tw.wm_geometry(f"+{x}+{y}")
        tw.configure(bg=PALETTE["border"])

        inner = tk.Frame(tw, bg=PALETTE["bg_secondary"], padx=8, pady=5)
        inner.pack(padx=1, pady=1)

        lbl = tk.Label(
            inner,
            text=self.text,
            bg=PALETTE["bg_secondary"],
            fg=PALETTE["fg_main"],
            font=("Sans", 9),
            justify="left",
            wraplength=360,
        )
        lbl.pack()
        self.tip_window = tw

    def _hide(self, _event=None):
        """Close the tooltip window when it is no longer needed."""
        if self.tip_window:
            self.tip_window.destroy()
            self.tip_window = None


def make_button(
    parent: tk.Widget,
    text: str,
    command: Callable,
    variant: str = "card",
    tooltip: str = "",
) -> tk.Label:
    """Create a consistently styled button with hover and disabled states."""
    if variant == "purple":
        bg = PALETTE["purple"]
        hover = PALETTE["purple_hover"]
        fg = PALETTE["on_accent"]
    elif variant == "green":
        bg = PALETTE["green"]
        hover = PALETTE["green_hover"]
        fg = PALETTE["on_green"]
    elif variant == "attention":
        bg = PALETTE["attention"]
        hover = PALETTE["attention_hover"]
        fg = PALETTE["on_warning"]
    elif variant == "danger":
        bg = PALETTE["danger"]
        hover = PALETTE["danger"]
        fg = PALETTE["on_warning"]
    else:
        bg = PALETTE["bg_card"]
        hover = PALETTE["border"]
        fg = PALETTE["fg_main"]

    btn = tk.Label(
        parent,
        text=text,
        bg=bg,
        fg=fg,
        font=("Sans", 9, "bold"),
        padx=11,
        pady=5,
        cursor="hand2",
        highlightbackground=PALETTE["border"],
        highlightthickness=1,
    )
    btn._enabled = True  # type: ignore[attr-defined]
    btn._bg_normal = bg  # type: ignore[attr-defined]
    btn._bg_hover = hover  # type: ignore[attr-defined]
    btn._fg_normal = fg  # type: ignore[attr-defined]

    def on_enter(_e):
        """Apply the hover color while the button is enabled."""
        if btn._enabled:  # type: ignore[attr-defined]
            btn.configure(bg=btn._bg_hover)  # type: ignore[attr-defined]

    def on_leave(_e):
        """Restore the normal color when the pointer leaves the button."""
        if btn._enabled:  # type: ignore[attr-defined]
            btn.configure(bg=btn._bg_normal)  # type: ignore[attr-defined]

    def on_click(_e):
        """Run the associated command only while the button is enabled."""
        if btn._enabled:  # type: ignore[attr-defined]
            command()

    btn.bind("<Enter>", on_enter)
    btn.bind("<Leave>", on_leave)
    btn.bind("<Button-1>", on_click)

    if tooltip:
        ToolTip(btn, tooltip)

    return btn


def set_button_enabled(btn: tk.Label, enabled: bool):
    """Enable or disable a button created by make_button."""
    btn._enabled = enabled  # type: ignore[attr-defined]
    if enabled:
        btn.configure(
            bg=btn._bg_normal,  # type: ignore[attr-defined]
            fg=btn._fg_normal,  # type: ignore[attr-defined]
            cursor="hand2",
        )
    else:
        btn.configure(
            bg=PALETTE["bg_secondary"],
            fg=PALETTE["fg_muted"],
            cursor="arrow",
        )


def make_checkbox(
    parent: tk.Widget,
    text: str,
    variable: tk.BooleanVar,
    command: Optional[Callable] = None,
    bg: str = PALETTE["bg_card"],
    fg: str = PALETTE["fg_main"],
    font_size: int = 9,
    tooltip: str = "",
) -> tk.Checkbutton:
    """Create a dark-themed checkbox with an optional command and tooltip."""
    cb = tk.Checkbutton(
        parent,
        text=text,
        variable=variable,
        command=command,
        bg=bg,
        fg=fg,
        selectcolor=PALETTE["bg_main"],
        activebackground=bg,
        activeforeground=PALETTE["fg_main"],
        highlightthickness=0,
        bd=0,
        font=("Sans", font_size),
        anchor="w",
        cursor="hand2",
    )
    if tooltip:
        ToolTip(cb, tooltip)
    return cb


# ==================== PERSISTENCE ====================

def load_config() -> Dict:
    """Load local filters and preferences, using safe defaults when none are available."""
    enabled_map = {label: default_en for label, _pat, default_en, _tip in DEFAULT_JUNK_ITEMS}
    custom_patterns: List[Dict[str, object]] = []
    sgdb_cfg = {
        "api_key": "",
        "auto_download": True,
        "grid_portrait": True,
        "grid_wide": True,
        "hero": True,
        "logo": True,
        "icon": True,
    }

    config_path = FILTER_CONFIG_PATH
    if not config_path.exists() and LEGACY_FILTER_CONFIG_PATH.exists():
        config_path = LEGACY_FILTER_CONFIG_PATH
    if config_path.exists():
        try:
            data = json.loads(config_path.read_text(encoding="utf-8"))
            saved_enabled = data.get("enabled_patterns", {})
            if isinstance(saved_enabled, dict):
                for k, v in saved_enabled.items():
                    if k in enabled_map:
                        enabled_map[k] = bool(v)
            saved_custom = data.get("custom_patterns", [])
            if isinstance(saved_custom, list):
                for item in saved_custom:
                    if isinstance(item, dict) and item.get("pattern"):
                        custom_patterns.append({
                            "label": str(item.get("label", item["pattern"])),
                            "pattern": str(item["pattern"]),
                            "enabled": bool(item.get("enabled", True)),
                        })
            saved_sgdb = data.get("steamgriddb", {})
            if isinstance(saved_sgdb, dict):
                for key in sgdb_cfg:
                    if key in saved_sgdb:
                        sgdb_cfg[key] = saved_sgdb[key]
        except Exception:
            pass

    return {
        "enabled_patterns": enabled_map,
        "custom_patterns": custom_patterns,
        "steamgriddb": sgdb_cfg,
    }


def save_config(
    enabled_map: Dict[str, bool],
    custom_patterns: List[Dict[str, object]],
    sgdb_cfg: Dict[str, object],
):
    """Save filters and preferences to the JSON file beside the application."""
    payload = {
        "enabled_patterns": enabled_map,
        "custom_patterns": custom_patterns,
        "steamgriddb": sgdb_cfg,
    }
    FILTER_CONFIG_PATH.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


# ==================== STEAMGRIDDB CLIENT ====================

_tls = threading.local()

def _http():
    session = getattr(_tls, "session", None)
    if session is None:
        session = _tls.session = requests.Session()
    return session

def _http():
    session = getattr(_tls, "session", None)
    if session is None:
        session = _tls.session = requests.Session()
    return session

def _sgdb_headers(api_key: str) -> Dict[str, str]:
    """Build the authentication headers used by the SteamGridDB API."""
    return {
        "Authorization": f"Bearer {api_key.strip()}",
        "Accept": "application/json",
    }


def test_sgdb_api_key(api_key: str) -> Tuple[bool, str]:
    """Validate an API key by querying the public autocomplete endpoint."""
    if not api_key or not api_key.strip():
        return False, "Enter a SteamGridDB API key."
    if requests is None:
        return False, "The 'requests' library is not installed (pip install --user requests)."
    try:
        resp = requests.get(
            f"{SGDB_BASE_URL}/search/autocomplete/Portal",
            headers=_sgdb_headers(api_key),
            timeout=10,
        )
        if resp.status_code == 200:
            return True, "API key is valid and connected to SteamGridDB."
        if resp.status_code in (401, 403):
            return False, "API key is invalid or unauthorized (HTTP 401/403)."
        return False, f"Unexpected SteamGridDB response (HTTP {resp.status_code})."
    except Exception as exc:
        return False, f"Could not connect to SteamGridDB: {exc}"


def _clean_search_title(title: str) -> str:
    """Remove bracketed metadata and normalize whitespace to improve search results."""
    cleaned = re.sub(r"\s*[\(\[\{].*?[\)\]\}\s*", " ", title or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned or title.strip()


def _pick_image_url(endpoint_path: str, api_key: str, params: Optional[Dict[str, str]] = None) -> Optional[str]:
    """Query an artwork endpoint and return the first available image URL."""
    if requests is None:
        return None
    try:
        resp = _http().get(
            f"{SGDB_BASE_URL}{endpoint_path}",
            headers=_sgdb_headers(api_key),
            params=params or {},
            timeout=12,
        )
        if resp.status_code != 200:
            return None
        data = resp.json().get("data", [])
        if not isinstance(data, list) or not data:
            return None
        for item in data:
            url = item.get("url")
            if url:
                return str(url)
    except Exception:
        return None
    return None


def _save_image_from_url(url: str, target_base: Path) -> Optional[str]:
    """Download artwork, remove older versions, and preserve the appropriate file extension."""
    if requests is None:
        return None
    try:
        resp = _http().get(url, timeout=15)
        if resp.status_code != 200 or not resp.content:
            return None
        content_type = (resp.headers.get("Content-Type") or "").lower()
        if "png" in content_type or url.lower().endswith(".png"):
            ext = ".png"
        elif "webp" in content_type or url.lower().endswith(".webp"):
            ext = ".webp"
        else:
            ext = ".jpg"

        for old_ext in (".png", ".jpg", ".jpeg", ".webp"):
            old_file = Path(f"{target_base}{old_ext}")
            if old_file.exists():
                old_file.unlink()

        dest = Path(f"{target_base}{ext}")
        dest.write_bytes(resp.content)
        return dest.name
    except Exception:
        return None


def download_steamgriddb_art_for_game(
    title: str,
    signed_appid: int,
    grid_dir: Path,
    api_key: str,
    art_options: Dict[str, bool],
) -> Tuple[bool, List[str], str]:
    """Find a game on SteamGridDB and download enabled artwork types without overwriting existing files."""
    if not api_key or not api_key.strip():
        return False, [], "SteamGridDB API key is not configured."
    if requests is None:
        return False, [], "The 'requests' library is not installed."

    grid_dir.mkdir(parents=True, exist_ok=True)
    unsigned_id = signed_appid & 0xFFFFFFFF
    saved_files: List[str] = []
    skipped_existing: List[str] = []

    def _existing_art_file(folder: Path, stem: str) -> Optional[str]:
        for candidate in sorted(folder.glob(f"{stem}.*")):
            if candidate.is_file() and candidate.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".ico"}:
                return candidate.name
        return None

    candidates = [title.strip(), _clean_search_title(title)]
    game_id: Optional[int] = None
    matched_name: str = title

    problems = []
    for query in dict.fromkeys(q for q in candidates if q):
        try:
            resp = _http().get( 
                f"{SGDB_BASE_URL}/search/autocomplete/{requests.utils.quote(query)}",
                headers=_sgdb_headers(api_key),
                timeout=10,
            )
            if resp.status_code == 200:
                results = resp.json().get("data", [])
                if results:
                    game_id = results[0].get("id")
                    matched_name = results[0].get("name", query)
                    break
            else:
                problems.append(f"HTTP {resp.status_code}")
        except Exception as exc:
            problems.append(f"{type(exc).__name__}: {exc}")

    if game_id is None:
        if problems:
            return False, [], f"Search for '{title}' failed: {'; '.join(problems)}"
        return False, [], f"Game '{title}' was not found on SteamGridDB."

    if art_options.get("grid_portrait", True):
        existing = _existing_art_file(grid_dir, f"{unsigned_id}p")
        if existing:
            skipped_existing.append(existing)
        else:
            url = _pick_image_url(f"/grids/game/{game_id}", api_key, {"dimensions": "600x900"})
            if not url:
                url = _pick_image_url(f"/grids/game/{game_id}", api_key)
            if url:
                fname = _save_image_from_url(url, grid_dir / f"{unsigned_id}p")
                if fname:
                    saved_files.append(fname)

    if art_options.get("grid_wide", True):
        existing = _existing_art_file(grid_dir, f"{unsigned_id}")
        if existing:
            skipped_existing.append(existing)
        else:
            url = _pick_image_url(f"/grids/game/{game_id}", api_key, {"dimensions": "920x430,460x215"})
            if url:
                fname = _save_image_from_url(url, grid_dir / f"{unsigned_id}")
                if fname:
                    saved_files.append(fname)

    if art_options.get("hero", True):
        existing = _existing_art_file(grid_dir, f"{unsigned_id}_hero")
        if existing:
            skipped_existing.append(existing)
        else:
            url = _pick_image_url(f"/heroes/game/{game_id}", api_key)
            if url:
                fname = _save_image_from_url(url, grid_dir / f"{unsigned_id}_hero")
                if fname:
                    saved_files.append(fname)

    if art_options.get("logo", True):
        existing = _existing_art_file(grid_dir, f"{unsigned_id}_logo")
        if existing:
            skipped_existing.append(existing)
        else:
            url = _pick_image_url(f"/logos/game/{game_id}", api_key)
            if url:
                fname = _save_image_from_url(url, grid_dir / f"{unsigned_id}_logo")
                if fname:
                    saved_files.append(fname)

    if art_options.get("icon", True):
        existing = _existing_art_file(grid_dir, f"{unsigned_id}_icon")
        if existing:
            skipped_existing.append(existing)
        else:
            url = _pick_image_url(f"/icons/game/{game_id}", api_key)
            if url:
                fname = _save_image_from_url(url, grid_dir / f"{unsigned_id}_icon")
                if fname:
                    saved_files.append(fname)

    if not saved_files and skipped_existing:
        return True, skipped_existing, f"'{matched_name}' -> kept existing artwork ({', '.join(skipped_existing)})"

    if not saved_files:
        return False, [], f"Found '{matched_name}', but no artwork is available."

    msg = f"'{matched_name}' -> {', '.join(saved_files)}"
    if skipped_existing:
        msg += f" (kept existing: {', '.join(skipped_existing)})"
    return True, saved_files, msg


# ==================== BACKEND LOGIC ====================

class ShortcutIndex:
    def __init__(self, shortcuts: dict):
        self.keys, self.starts, self.by_name = [], [], {}
        parts, pos = [], 0
        for key, sc in shortcuts.items():
            if not isinstance(sc, dict):
                continue
            name = str(sc.get("AppName", sc.get("appname", ""))).strip().lower()
            opts = str(sc.get("LaunchOptions", "")).strip().lower()
            if name:
                self.by_name.setdefault(name, len(self.keys))
            self.keys.append(key)
            self.starts.append(pos)
            parts.append(opts)
            pos += len(opts) + 1
        self.blob = "\0".join(parts)

    def find(self, title: str, uri: str):
        """Key of the first shortcut matching the lowercase title or URI, or None."""
        found = self.by_name.get(title)
        at = self.blob.find(uri)
        if at >= 0:
            by_uri = bisect_right(self.starts, at) - 1
            found = by_uri if found is None else min(found, by_uri)
        return None if found is None else self.keys[found]

def discover_heroic_dirs() -> List[Path]:
    """Return existing Heroic directories (native and Flatpak) without duplicates."""
    home = Path.home()
    candidates = [
        home / ".config" / "heroic",
        home / ".var" / "app" / "com.heroicgameslauncher.hgl" / "config" / "heroic",
    ]
    found: List[Path] = []
    seen = set()
    for p in candidates:
        resolved = p.expanduser().resolve()
        if resolved not in seen and resolved.is_dir():
            seen.add(resolved)
            found.append(resolved)
    return found


def discover_steam_dirs() -> List[Path]:
    """Return existing Steam base directories (native and Flatpak) containing steamapps or config."""
    home = Path.home()
    candidates = [
        home / ".local" / "share" / "Steam",
        home / ".steam" / "steam",
        home / ".var" / "app" / "com.valvesoftware.Steam" / ".local" / "share" / "Steam",
        home / ".var" / "app" / "com.valvesoftware.Steam" / ".steam" / "steam",
    ]
    found: List[Path] = []
    seen = set()
    for p in candidates:
        resolved = p.expanduser().resolve()
        if resolved not in seen and resolved.is_dir():
            # Ignore unrelated empty directories.
            if (resolved / "steamapps").is_dir() or (resolved / "config").is_dir():
                seen.add(resolved)
                found.append(resolved)
    return found

def get_active_patterns(enabled_map: Dict[str, bool], custom_patterns: List[Dict[str, object]]) -> List[Tuple[str, str]]:
    """Combine enabled default filters with valid custom rules."""
    active: List[Tuple[str, str]] = []
    for label, pattern, _default, _tip in JUNK_PATTERNS:
        if enabled_map.get(label, False):
            active.append((label, pattern))
    for item in custom_patterns:
        if item.get("enabled", True) and item.get("pattern"):
            active.append((str(item.get("label", item["pattern"])), str(item["pattern"])))
    return active


def is_junk_item(
    title: str,
    app_name: str,
    active_patterns: List[Tuple[str, str]],
) -> Tuple[bool, str]:
    """Check whether a title should be hidden by a filter rule."""
    app_norm = (app_name or "").strip().lower()
    title_norm = (title or "").strip().lower()

    if app_norm in BLOCKED_APP_NAMES:
        return True, f"blocked app_name ({app_name})"

    for label, pattern in active_patterns:
        try:
            if re.search(pattern, title_norm, flags=re.IGNORECASE):
                return True, f"{label} ({pattern})"
        except re.error:
            continue

    return False, ""


def get_running_steam_processes() -> List[str]:
    """Detect active Steam processes, excluding this application."""
    found: List[str] = []
    current_pid = os.getpid()
    parent_pid = os.getppid()

    pid_files = [
        Path.home() / ".steam" / "steam.pid",
        Path.home() / ".local" / "share" / "Steam" / "steam.pid",
        Path.home() / ".var" / "app" / "com.valvesoftware.Steam" / ".steam" / "steam.pid",
    ]
    for pid_file in pid_files:
        if pid_file.exists():
            try:
                raw_pid = pid_file.read_text(encoding="utf-8").strip()
                if raw_pid.isdigit() and Path(f"/proc/{raw_pid}").exists():
                    found.append(f"PID {raw_pid} (via {pid_file.name})")
            except OSError:
                pass

    steam_tokens = (
        "/steam",
        "steam.sh",
        "steamwebhelper",
        "steam-runtime",
        "ubuntu12_32/steam",
        "ubuntu12_64/steam",
    )

    for proc_entry in Path("/proc").iterdir():
        if not proc_entry.name.isdigit():
            continue
        pid = int(proc_entry.name)
        if pid in (current_pid, parent_pid):
            continue
        try:
            cmdline_bytes = (proc_entry / "cmdline").read_bytes()
            if not cmdline_bytes:
                continue
            cmdline = cmdline_bytes.replace(b"\x00", b" ").decode("utf-8", errors="ignore").strip()
            comm = (proc_entry / "comm").read_text(encoding="utf-8", errors="ignore").strip()
        except OSError:
            continue

        cmd_lower = cmdline.lower()
        comm_lower = comm.lower()
        first_arg = cmdline.split()[0].lower() if cmdline.split() else ""

        is_steam = (
            comm_lower in {"steam", "steam.sh", "steamwebhelper"}
            or first_arg.endswith("/steam")
            or first_arg == "steam"
            or any(token in cmd_lower for token in steam_tokens)
        )

        if is_steam and "heroic_to_steam" not in cmd_lower:
            found.append(f"PID {pid} ({comm})")

    return list(dict.fromkeys(found))


def get_heroic_config_dir() -> Optional[Path]:
    """Return the configured Heroic directory, if available."""
    candidates = [
        Path.home() / ".config" / "heroic",
        Path.home() / ".var" / "app" / "com.heroicgameslauncher.hgl" / "config" / "heroic",
    ]
    for path in candidates:
        if path.exists():
            return path
    return None


def get_steam_userdata_dirs() -> List[Path]:
    """List valid Steam accounts found in native or Flatpak installations."""
    candidates = [
    Path.home() / ".local" / "share" / "Steam" / "userdata",
    Path.home() / ".steam" / "steam" / "userdata",
    Path.home() / ".var" / "app" / "com.valvesoftware.Steam" / ".local" / "share" / "Steam" / "userdata",
    Path.home() / ".var" / "app" / "com.valvesoftware.Steam" / ".steam" / "steam" / "userdata",
    ]
    dirs = []
    seen = set()
    for base in candidates:
        if not base.exists():
            continue
        for user_dir in base.iterdir():
            if user_dir.is_dir() and user_dir.name.isdigit() and user_dir.name != "0":
                resolved = user_dir.resolve()
                if resolved not in seen:
                    seen.add(resolved)
                    dirs.append(user_dir)
    return dirs


def load_json(path: Path):
    """Read a local JSON file, returning None if it is missing or invalid."""
    if not path.exists():
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def collect_heroic_games(
    heroic_dir: Path,
    active_patterns: List[Tuple[str, str]],
) -> Tuple[List[Dict], List[Dict]]:
    """Collect games from supported stores and separate titles rejected by filters."""
    games: List[Dict] = []
    filtered: List[Dict] = []
    seen_keys = set()

    def add_game(app_name: str, title: str, runner: str, store_label: str):
        """Normalize a title and add it to the games or filtered list."""
        if not app_name or not title:
            return
        clean_title = str(title).strip()
        clean_app = str(app_name).strip()
        key = f"{runner}:{clean_app}"
        if key in seen_keys:
            return
        seen_keys.add(key)

        junk, reason = is_junk_item(clean_title, clean_app, active_patterns)
        entry = {
            "app_name": clean_app,
            "title": clean_title,
            "runner": runner,
            "store": store_label,
            "launch_uri": f"heroic://launch/{runner}/{clean_app}",
        }
        if junk:
            entry["reason"] = reason
            filtered.append(entry)
        else:
            games.append(entry)

    leg_cache = load_json(heroic_dir / "store_cache" / "legendary_library.json")
    # Prefer the full cache; use individual metadata files as an offline fallback.
    if leg_cache and isinstance(leg_cache, dict):
        items = leg_cache.get("library", [])
        if isinstance(items, list):
            for item in items:
                if item.get("is_dlc"):
                    continue
                add_game(item.get("app_name"), item.get("title"), "legendary", "Epic")
    else:
        meta_dir = heroic_dir / "legendaryConfig" / "legendary" / "metadata"
        if meta_dir.exists():
            for meta_file in meta_dir.glob("*.json"):
                data = load_json(meta_file)
                if data:
                    add_game(data.get("app_name"), data.get("app_title"), "legendary", "Epic")

    gog_cache = load_json(heroic_dir / "store_cache" / "gog_library.json")
    # The GOG format varies between Heroic versions, so accept both games and library.
    if gog_cache and isinstance(gog_cache, dict):
        items = gog_cache.get("games", []) or gog_cache.get("library", [])
        if isinstance(items, list):
            for item in items:
                add_game(item.get("app_name"), item.get("title"), "gog", "GOG")

    nile_cache = load_json(heroic_dir / "store_cache" / "nile_library.json")
    # The Nile integration provides titles from the Amazon store.
    if nile_cache and isinstance(nile_cache, dict):
        items = nile_cache.get("library", [])
        if isinstance(items, list):
            for item in items:
                add_game(item.get("app_name"), item.get("title"), "nile", "Amazon")

    sideload_data = load_json(heroic_dir / "sideload_apps" / "library.json")
    # Games added manually through Heroic are treated as a separate store.
    if sideload_data and isinstance(sideload_data, dict):
        items = sideload_data.get("games", [])
        if isinstance(items, list):
            for item in items:
                add_game(item.get("app_name"), item.get("title"), "sideload", "Heroic-Sideload")

    games.sort(key=lambda g: g["title"].lower())
    return games, filtered


def generate_steam_appid(exe: str, app_name: str) -> int:
    """Generate the stable non-Steam AppID used by the Steam shortcuts format."""
    raw = (exe + app_name).encode("utf-8")
    crc = zlib.crc32(raw) & 0xFFFFFFFF
    unsigned_id = (crc | 0x80000000) & 0xFFFFFFFF
    if unsigned_id >= 0x80000000:
        return unsigned_id - 0x100000000
    return unsigned_id


def load_steam_shortcuts(user_dir: Path) -> Tuple[dict, set, set, int, Dict[str, int]]:
    """Read shortcuts.vdf and return its data and indexes used for duplicate detection."""
    shortcuts_path = user_dir / "config" / "shortcuts.vdf"
    if shortcuts_path.exists():
        with open(shortcuts_path, "rb") as f:
            data = vdf.binary_load(f)
    else:
        data = {"shortcuts": {}}

    shortcuts = data.setdefault("shortcuts", {})
    if not isinstance(shortcuts, dict):
        raise ValueError("Invalid shortcuts.vdf: 'shortcuts' must be a dictionary.")

    existing_titles = set()
    existing_launch_opts = set()
    title_to_appid: Dict[str, int] = {}
    max_index = -1

    for idx_str, entry in shortcuts.items():
        if not isinstance(entry, dict):
            continue
        index_text = str(idx_str)
        if index_text.isdigit():
            max_index = max(max_index, int(index_text))
        name = str(entry.get("AppName", entry.get("appname", ""))).strip()
        opts = str(entry.get("LaunchOptions", "")).strip().lower()
        raw_id = entry.get("appid")
        if name:
            existing_titles.add(name.lower())
            if isinstance(raw_id, int):
                title_to_appid[name.lower()] = raw_id
        if opts:
            existing_launch_opts.add(opts)

    return data, existing_titles, existing_launch_opts, max_index, title_to_appid


# ==================== USER INTERFACE ====================

class heroicToSteamApp:
    """Tkinter application coordinating the interface, filters, and sync operations."""

    def __init__(self, root: tk.Tk, user_id: Optional[str] = None):
        """Initialize application state, theme, interface, and initial data."""
        self.root = root
        self.root.title("Void V — Heroic → Steam Sync")
        self.root.configure(bg=PALETTE["bg_main"])
        self._configure_initial_window_size()
        self.db_conn = init_db()
        self._loaded_shortcuts_accounts = set()
        self.preselected_user_id = user_id

        logo_png = Path(__file__).resolve().parent / "assets" / "icon.png"
        if logo_png.exists():
            try:
                self._window_icon = tk.PhotoImage(file=str(logo_png))
                self.root.iconphoto(True, self._window_icon)
            except Exception:
                pass

        cfg = load_config()
        self.pattern_vars: Dict[str, tk.BooleanVar] = {}
        for label, _pat, default_en, _tip in DEFAULT_JUNK_ITEMS:
            self.pattern_vars[label] = tk.BooleanVar(value=cfg["enabled_patterns"].get(label, default_en))

        self.custom_patterns: List[Dict[str, object]] = cfg["custom_patterns"]
        self.custom_pattern_vars: List[tk.BooleanVar] = []

        sgdb_cfg = cfg["steamgriddb"]
        self.sgdb_api_key_var = tk.StringVar(value=str(sgdb_cfg.get("api_key", "")))
        self.sgdb_auto_download_var = tk.BooleanVar(value=bool(sgdb_cfg.get("auto_download", True)))
        self.sgdb_portrait_var = tk.BooleanVar(value=bool(sgdb_cfg.get("grid_portrait", True)))
        self.sgdb_wide_var = tk.BooleanVar(value=bool(sgdb_cfg.get("grid_wide", True)))
        self.sgdb_hero_var = tk.BooleanVar(value=bool(sgdb_cfg.get("hero", True)))
        self.sgdb_logo_var = tk.BooleanVar(value=bool(sgdb_cfg.get("logo", True)))
        self.sgdb_icon_var = tk.BooleanVar(value=bool(sgdb_cfg.get("icon", True)))

        self.allow_steam_running_var = tk.BooleanVar(value=False)
        self.quiet_filter_var = tk.BooleanVar(value=False)
        self.only_not_in_steam_var = tk.BooleanVar(value=True)
        self.store_filter_var = tk.StringVar(value="All")

        self.heroic_dir: Optional[Path] = get_heroic_config_dir()
        self.user_dirs: List[Path] = get_steam_userdata_dirs()
        self.selected_user_var = tk.StringVar()

        self.displayed_games: List[Dict] = []
        self.game_vars: Dict[str, tk.BooleanVar] = {}
        self.pending_for_junk_vars: Dict[str, tk.BooleanVar] = {}
        self.last_pending_candidates: List[Dict] = []
        self.filtered_games: List[Dict] = []
        self.already_synced: List[Dict] = []

        self._setup_styles()
        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.refresh_steam_status()
        self.refresh_environment_paths()
        self.scan_libraries()

    def _setup_styles(self):
        """Configure the dark theme shared by ttk widgets."""
        style = ttk.Style()
        style.theme_use("clam")
        style.configure(
            "Dark.TCombobox",
            fieldbackground=PALETTE["bg_main"],
            background=PALETTE["bg_card"],
            foreground=PALETTE["fg_main"],
            selectbackground=PALETTE["purple"],
            selectforeground=PALETTE["on_accent"],
            bordercolor=PALETTE["border"],
            lightcolor=PALETTE["border"],
            darkcolor=PALETTE["border"],
            arrowcolor=PALETTE["scrollbar_arrow"],
            padding=4,
        )
        style.map(
            "Dark.TCombobox",
            fieldbackground=[("readonly", PALETTE["bg_main"])],
            foreground=[("readonly", PALETTE["fg_main"])],
            background=[("readonly", PALETTE["bg_card"])],
        )
        style.configure(
        "Dark.TNotebook",
        background=PALETTE["bg_main"],
        bordercolor=PALETTE["border"],
        lightcolor=PALETTE["border"],
        darkcolor=PALETTE["border"],
        borderwidth=1,
        tabmargins=[14, 4, 14, 0],
        )
        style.configure(
        "Dark.TNotebook.Tab",
        background=PALETTE["bg_secondary"],
        foreground=PALETTE["fg_muted"],
        bordercolor=PALETTE["border"],
        lightcolor=PALETTE["border"],
        darkcolor=PALETTE["border"],
        padding=[14, 7],
        font=("Sans", 9, "bold"),
        borderwidth=1,
        )
        style.map(
            "Dark.TNotebook.Tab",
            background=[("selected", PALETTE["purple"]), ("active", PALETTE["bg_card"])],
            foreground=[("selected", PALETTE["on_accent"]), ("active", PALETTE["fg_main"])],
        )

    def _get_sgdb_options(self) -> Dict[str, bool]:
        """Collect the SteamGridDB artwork options selected in the interface."""
        return {
            "grid_portrait": bool(self.sgdb_portrait_var.get()),
            "grid_wide": bool(self.sgdb_wide_var.get()),
            "hero": bool(self.sgdb_hero_var.get()),
            "logo": bool(self.sgdb_logo_var.get()),
            "icon": bool(self.sgdb_icon_var.get()),
        }

    def _persist_all(self):
        """Save filters and SteamGridDB preferences together."""
        enabled_map = {label: bool(var.get()) for label, var in self.pattern_vars.items()}
        for idx, var in enumerate(self.custom_pattern_vars):
            if idx < len(self.custom_patterns):
                self.custom_patterns[idx]["enabled"] = bool(var.get())
        sgdb_cfg = {
            "api_key": self.sgdb_api_key_var.get().strip(),
            "auto_download": bool(self.sgdb_auto_download_var.get()),
            **self._get_sgdb_options(),
        }
        save_config(enabled_map, self.custom_patterns, sgdb_cfg)

    @staticmethod
    def _utc_now() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

    def _database_log(self, level: str, domain: str, message: str) -> None:
        self.db_conn.execute(
            "INSERT INTO action_log (level, domain, message, created_at) VALUES (?, ?, ?, ?)",
            (level, domain, message, self._utc_now()),
        )

    def _ensure_shortcuts_loaded(
        self,
        user_dir: Path,
        active_patterns: List[Tuple[str, str]],
    ) -> None:
        """Read each account's shortcuts.vdf once and reconcile its clean database rows."""
        account_id = user_dir.name
        if account_id in self._loaded_shortcuts_accounts:
            return
        data, *_ = load_steam_shortcuts(user_dir)
        shortcuts = data["shortcuts"]
        path = user_dir / "config" / "shortcuts.vdf"
        vdf_mtime = path.stat().st_mtime if path.is_file() else None
        now = self._utc_now()
        source_keys = set()
        with self.db_conn:
            for vdf_key, entry in shortcuts.items():
                if not isinstance(entry, dict):
                    continue
                source_key = str(vdf_key)
                source_keys.add(source_key)
                title = str(entry.get("AppName", entry.get("appname", ""))).strip()
                app_id = entry.get("appid")
                try:
                    app_id = int(app_id) if app_id is not None else None
                except (TypeError, ValueError):
                    app_id = None
                tags = entry.get("tags", {})
                if isinstance(tags, dict):
                    tag_values = [str(value) for value in tags.values()]
                elif isinstance(tags, list):
                    tag_values = [str(value) for value in tags]
                else:
                    tag_values = []
                junk, _reason = is_junk_item(title, title, active_patterns)
                pending_insert = self.db_conn.execute(
                    """
                    SELECT source_key FROM steam_shortcuts
                    WHERE steam_account_id = ? AND dirty_status = 'insert'
                      AND app_name = ? AND app_id IS ? AND launch_options = ?
                    LIMIT 1
                    """,
                    (
                        account_id,
                        title,
                        app_id,
                        str(entry.get("LaunchOptions", "")),
                    ),
                ).fetchone()
                if pending_insert:
                    pending_key = pending_insert["source_key"]
                    self.db_conn.execute(
                        """
                        UPDATE steam_shortcuts SET
                            app_id = ?, app_name = ?, source_store = ?, exe_path = ?,
                            start_dir = ?, launch_options = ?, icon_path = ?,
                            shortcut_path = ?, tags_json = ?, is_selected = 0,
                            is_junk_filtered = ?, dirty_status = 'clean',
                            vdf_mtime_seen = ?, updated_at = ?, vdf_key = ?,
                            vdf_entry_json = ?
                        WHERE steam_account_id = ? AND source_key = ?
                        """,
                        (
                            app_id,
                            title,
                            self._detect_store_from_shortcut(entry),
                            str(entry.get("Exe", "")),
                            str(entry.get("StartDir", "")),
                            str(entry.get("LaunchOptions", "")),
                            str(entry.get("icon", "")),
                            str(entry.get("ShortcutPath", "")),
                            json.dumps(tag_values, ensure_ascii=False),
                            int(junk),
                            vdf_mtime,
                            now,
                            source_key,
                            json.dumps(entry, ensure_ascii=False),
                            account_id,
                            pending_key,
                        ),
                    )
                    source_keys.add(pending_key)
                    continue
                self.db_conn.execute(
                    """
                    INSERT INTO steam_shortcuts (
                        steam_account_id, app_id, app_name, source_store, source_key,
                        exe_path, start_dir, launch_options, icon_path, shortcut_path,
                        tags_json, is_selected, is_junk_filtered, dirty_status,
                        vdf_mtime_seen, updated_at, vdf_key, vdf_entry_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, 'clean', ?, ?, ?, ?)
                    ON CONFLICT (steam_account_id, source_key) DO UPDATE SET
                        app_id = excluded.app_id,
                        app_name = excluded.app_name,
                        source_store = excluded.source_store,
                        exe_path = excluded.exe_path,
                        start_dir = excluded.start_dir,
                        launch_options = excluded.launch_options,
                        icon_path = excluded.icon_path,
                        shortcut_path = excluded.shortcut_path,
                        tags_json = excluded.tags_json,
                        is_junk_filtered = excluded.is_junk_filtered,
                        vdf_mtime_seen = excluded.vdf_mtime_seen,
                        updated_at = excluded.updated_at,
                        vdf_key = excluded.vdf_key,
                        vdf_entry_json = excluded.vdf_entry_json
                    WHERE steam_shortcuts.dirty_status = 'clean'
                    """,
                    (
                        account_id,
                        app_id,
                        title,
                        self._detect_store_from_shortcut(entry),
                        source_key,
                        str(entry.get("Exe", "")),
                        str(entry.get("StartDir", "")),
                        str(entry.get("LaunchOptions", "")),
                        str(entry.get("icon", "")),
                        str(entry.get("ShortcutPath", "")),
                        json.dumps(tag_values, ensure_ascii=False),
                        int(junk),
                        vdf_mtime,
                        now,
                        source_key,
                        json.dumps(entry, ensure_ascii=False),
                    ),
                )

            rows = self.db_conn.execute(
                "SELECT source_key FROM steam_shortcuts WHERE steam_account_id = ? AND dirty_status = 'clean'",
                (account_id,),
            ).fetchall()
            for row in rows:
                if row["source_key"] not in source_keys:
                    self.db_conn.execute(
                        "DELETE FROM steam_shortcuts WHERE steam_account_id = ? AND source_key = ?",
                        (account_id, row["source_key"]),
                    )
        self._loaded_shortcuts_accounts.add(account_id)

    def _refresh_shortcut_junk_flags(self, user_dir: Path, active_patterns: List[Tuple[str, str]]) -> None:
        """Apply the editable JUNK_PATTERNS rules to the persisted shortcut mirror."""
        rows = self.db_conn.execute(
            "SELECT source_key, app_name, is_junk_filtered FROM steam_shortcuts WHERE steam_account_id = ?",
            (user_dir.name,),
        ).fetchall()
        with self.db_conn:
            for row in rows:
                junk, _reason = is_junk_item(row["app_name"], row["app_name"], active_patterns)
                if int(junk) != row["is_junk_filtered"]:
                    self.db_conn.execute(
                        """
                        UPDATE steam_shortcuts SET is_junk_filtered = ?, updated_at = ?
                        WHERE steam_account_id = ? AND source_key = ?
                        """,
                        (int(junk), self._utc_now(), user_dir.name, row["source_key"]),
                    )

    def _get_db_shortcuts(self, user_dir: Path) -> Dict[str, dict]:
        """Build the in-memory VDF view from the selected account's SQLite mirror."""
        rows = self.db_conn.execute(
            """
            SELECT * FROM steam_shortcuts
            WHERE steam_account_id = ? AND dirty_status != 'delete'
            ORDER BY CASE WHEN vdf_key GLOB '[0-9]*' THEN CAST(vdf_key AS INTEGER) ELSE 2147483647 END,
                     source_key
            """,
            (user_dir.name,),
        ).fetchall()
        shortcuts: Dict[str, dict] = {}
        next_key = 0
        for row in rows:
            try:
                entry = json.loads(row["vdf_entry_json"])
            except (TypeError, json.JSONDecodeError):
                entry = {}
            if not isinstance(entry, dict):
                entry = {}
            entry.update({
                "AppName": row["app_name"],
                "Exe": row["exe_path"],
                "StartDir": row["start_dir"],
                "LaunchOptions": row["launch_options"],
                "icon": row["icon_path"],
                "ShortcutPath": row["shortcut_path"],
            })
            if row["app_id"] is not None:
                entry["appid"] = row["app_id"]
            try:
                tags = json.loads(row["tags_json"])
            except (TypeError, json.JSONDecodeError):
                tags = []
            if isinstance(tags, list):
                entry["tags"] = {str(index): str(tag) for index, tag in enumerate(tags)}

            vdf_key = row["vdf_key"]
            if not vdf_key:
                while str(next_key) in shortcuts:
                    next_key += 1
                vdf_key = str(next_key)
                next_key += 1
                with self.db_conn:
                    self.db_conn.execute(
                        """
                        UPDATE steam_shortcuts SET vdf_key = ?, updated_at = ?
                        WHERE steam_account_id = ? AND source_key = ?
                        """,
                        (vdf_key, self._utc_now(), user_dir.name, row["source_key"]),
                    )
            shortcuts[str(vdf_key)] = entry
        return shortcuts

    def _persist_discovered_games(
        self,
        games: List[Dict],
        filtered_games: List[Dict],
    ) -> Dict[str, int]:
        """Keep the Heroic discovery results and current junk-filter decisions in SQLite."""
        by_uid = {
            f"{game['runner']}:{game['app_name']}": (game, False)
            for game in games
        }
        by_uid.update({
            f"{game['runner']}:{game['app_name']}": (game, True)
            for game in filtered_games
        })
        now = self._utc_now()
        existing_selection = {
            row["game_uid"]: int(row["is_selected"])
            for row in self.db_conn.execute(
                "SELECT game_uid, is_selected FROM discovered_games"
            )
        }
        with self.db_conn:
            for game_uid, (game, is_junk) in by_uid.items():
                self.db_conn.execute(
                    """
                    INSERT INTO discovered_games (
                        game_uid, title, normalized_title, store, app_id, install_path,
                        launch_uri, is_installed, is_junk, junk_reason, last_seen_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
                    ON CONFLICT (game_uid) DO UPDATE SET
                        title = excluded.title,
                        normalized_title = excluded.normalized_title,
                        store = excluded.store,
                        app_id = excluded.app_id,
                        install_path = excluded.install_path,
                        launch_uri = excluded.launch_uri,
                        is_junk = excluded.is_junk,
                        junk_reason = excluded.junk_reason,
                        last_seen_at = excluded.last_seen_at
                    """,
                    (
                        game_uid,
                        str(game.get("title", "")),
                        normalize_title(game.get("title", "")),
                        str(game.get("store", "")),
                        str(game.get("app_name", "")),
                        str(game.get("install_path", "")),
                        str(game.get("launch_uri", "")),
                        int(is_junk),
                        str(game.get("reason", "")) if is_junk else "",
                        now,
                    ),
                )
        return existing_selection

    def _set_game_selected(self, game: Dict, selected: bool) -> None:
        """Persist a library checkbox selection without touching shortcuts.vdf."""
        game_uid = f"{game['runner']}:{game['app_name']}"
        with self.db_conn:
            self.db_conn.execute(
                "UPDATE discovered_games SET is_selected = ? WHERE game_uid = ?",
                (int(selected), game_uid),
            )
            if game.get("shortcut_key") is not None:
                self.db_conn.execute(
                    """
                    UPDATE steam_shortcuts SET is_selected = ?, updated_at = ?
                    WHERE steam_account_id = ? AND source_key = ? AND dirty_status != 'delete'
                    """,
                    (int(selected), self._utc_now(), self.selected_user_var.get(), str(game["shortcut_key"])),
                )

    def _configure_initial_window_size(self):
        """Set initial and minimum window size (~82% height) before building child widgets."""
        self.root.update_idletasks()
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()

        base_w = screen_w if screen_w <= 2560 else 1920
        base_h = screen_h if screen_h <= 1440 else 1080

        win_w = max(920, min(int(base_w * 0.62), 1320))
        max_h = max(560, base_h - 32)
        win_h = max(560, min(int(base_h * 0.82), max_h))

        self.root.minsize(920, 560)
        self.root.geometry(f"{win_w}x{win_h}")

    def _make_bordered_frame(
        self,
        parent: tk.Widget,
        bg: str,
        padx: int = 10,
        pady: int = 8,
    ) -> tk.Frame:
        return tk.Frame(
            parent,
            bg=bg,
            highlightbackground=PALETTE["border"],
            highlightcolor=PALETTE["border"],
            highlightthickness=1,
            padx=padx,
            pady=pady,
        )

    def _bind_canvas_wheel(self, canvas: tk.Canvas, container: tk.Widget) -> None:
        def _is_descendant(widget: Optional[tk.Misc], target_root: tk.Misc) -> bool:
            curr = widget
            while curr is not None:
                if curr == target_root:
                    return True
                parent_name = curr.winfo_parent()
                curr = curr.nametowidget(parent_name) if parent_name else None
            return False

        def _on_wheel(event: tk.Event) -> Optional[str]:
            hovered = self.root.winfo_containing(event.x_root, event.y_root)
            if not _is_descendant(hovered, container):
                return None

            num = getattr(event, "num", None)
            delta = getattr(event, "delta", 0)
            if num == 4:
                canvas.yview_scroll(-3, "units")
                return "break"
            if num == 5:
                canvas.yview_scroll(3, "units")
                return "break"
            if delta:
                steps = int(-delta / 120) or (-1 if delta > 0 else 1)
                canvas.yview_scroll(steps * 3, "units")
                return "break"
            return None

        for seq in ("<Button-4>", "<Button-5>", "<MouseWheel>"):
            self.root.bind_all(seq, _on_wheel, add="+")

    def _make_scrollable_list(
        self,
        parent: tk.Widget,
        height: int = 180,
    ) -> Tuple[tk.Canvas, tk.Frame]:
        wrap = self._make_bordered_frame(parent, bg=PALETTE["bg_main"], padx=0, pady=0)
        wrap.pack(fill="both", expand=True, pady=2)

        canvas = tk.Canvas(
            wrap,
            bg=PALETTE["bg_main"],
            highlightthickness=0,
            height=height,
        )
        scrollbar = ttk.Scrollbar(wrap, orient="vertical", command=canvas.yview)
        inner = tk.Frame(canvas, bg=PALETTE["bg_main"])

        inner.bind(
            "<Configure>",
            lambda _e, c=canvas: c.configure(scrollregion=c.bbox("all")),
        )
        win_id = canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.bind(
            "<Configure>",
            lambda e, c=canvas, wid=win_id: c.itemconfigure(wid, width=e.width),
            add="+",
        )
        canvas.configure(yscrollcommand=scrollbar.set)

        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        self._bind_canvas_wheel(canvas, wrap)
        return canvas, inner

    def _build_ui(self):
        """Build the header, shared activity log, and main tabs."""
        self._configure_initial_window_size()

        # 1. Header
        header = tk.Frame(self.root, bg=PALETTE["bg_main"], padx=14, pady=6)
        header.pack(side="top", fill="x")

        title_wrap = tk.Frame(header, bg=PALETTE["bg_main"])
        title_wrap.pack(side="left")

        tk.Label(
            title_wrap,
            text="Void V",
            bg=PALETTE["bg_main"],
            fg=PALETTE["fg_main"],
            font=("Sans", 14, "bold"),
        ).pack(side="left")

        tk.Label(
            title_wrap,
            text="— Heroic → Steam Sync",
            bg=PALETTE["bg_main"],
            fg=PALETTE["fg_muted"],
            font=("Sans", 11),
        ).pack(side="left", padx=(6, 0), pady=(2, 0))

        self.status_badge = tk.Label(
            header,
            text="Checking Steam...",
            bg=PALETTE["green"],
            fg=PALETTE["on_green"],
            font=("Sans", 9, "bold"),
            padx=12,
            pady=4,
        )
        self.status_badge.pack(side="right")

        tk.Button(
            header,
            text="Help / About",
            command=self.open_help_about_modal,
        ).pack(side="right", padx=(0, 8))

        # 2. Shared activity log at the bottom (packed before the expandable notebook)
        log_frame = tk.Frame(self.root, bg=PALETTE["bg_main"])
        log_frame.pack(side="bottom", fill="x", padx=14, pady=(0, 8))

        tk.Label(
            log_frame,
            text="Activity log",
            bg=PALETTE["bg_main"],
            fg=PALETTE["fg_muted"],
            font=("Sans", 9, "bold"),
        ).pack(anchor="w")

        log_border = self._make_bordered_frame(log_frame, bg=PALETTE["bg_secondary"], padx=0, pady=0)
        log_border.pack(fill="x", pady=2)

        self.log_box = tk.Text(
            log_border,
            height=6,
            bg=PALETTE["bg_secondary"],
            fg=PALETTE["fg_main"],
            font=("Monospace", 9),
            insertbackground=PALETTE["fg_main"],
            state="disabled",
            relief="flat",
            borderwidth=0,
            highlightthickness=0,
            padx=6,
            pady=3,
        )
        log_scrollbar = ttk.Scrollbar(log_border, orient="vertical", command=self.log_box.yview)
        self.log_box.configure(yscrollcommand=log_scrollbar.set)
        self.log_box.pack(side="left", fill="both", expand=True)
        log_scrollbar.pack(side="right", fill="y")

        # 3. Main tabs
        notebook = ttk.Notebook(self.root, style="Dark.TNotebook")
        notebook.pack(side="top", fill="both", expand=True)

        tab_sync = tk.Frame(notebook, bg=PALETTE["bg_main"])
        tab_sgdb = tk.Frame(notebook, bg=PALETTE["bg_main"])
        tab_all_games = tk.Frame(notebook, bg=PALETTE["bg_main"])
        tab_free_to_keep = tk.Frame(notebook, bg=PALETTE["bg_main"])

        notebook.add(tab_sync, text="Sync")
        notebook.add(tab_sgdb, text="SteamGridDB")
        notebook.add(tab_all_games, text="All Games")
        notebook.add(tab_free_to_keep, text="Free to Keep")
        self._f2k_tab_id = str(tab_free_to_keep)
        notebook.bind("<<NotebookTabChanged>>", self._on_tab_changed, add="+")

        self._build_sync_tab(tab_sync)
        self._build_sgdb_tab(tab_sgdb)
        self._build_all_games_tab(tab_all_games)
        self._build_free_to_keep_tab(tab_free_to_keep)
        for row in self.db_conn.execute(
            "SELECT domain, message FROM action_log WHERE level IN ('warning', 'error') ORDER BY id"
        ):
            self.log(f"[{row['domain']}] {row['message']}")

    def _build_sync_tab(self, parent: tk.Frame):
        """Build filters, game selection, and actions for the Sync tab."""
        # Top bar: account selection and primary actions
        top_bar = self._make_bordered_frame(parent, bg=PALETTE["bg_secondary"], padx=12, pady=6)
        top_bar.pack(side="top", fill="x", padx=14, pady=(6, 4))

        tk.Label(
            top_bar,
            text="Steam account:",
            bg=PALETTE["bg_secondary"],
            fg=PALETTE["fg_main"],
            font=("Sans", 9, "bold"),
        ).pack(side="left", padx=4)

        user_ids = [d.name for d in self.user_dirs]
        self.user_combo = ttk.Combobox(
            top_bar,
            textvariable=self.selected_user_var,
            values=user_ids,
            state="readonly",
            style="Dark.TCombobox",
            width=15,
        )
        self.user_combo.pack(side="left", padx=6)
        if user_ids:
            selected = self.preselected_user_id if self.preselected_user_id in user_ids else user_ids[0]
            self.selected_user_var.set(selected)
        self.user_combo.bind("<<ComboboxSelected>>", lambda _e: self.scan_libraries())
        ToolTip(
            self.user_combo,
            "Choose the Steam account whose shortcuts, artwork, and backups you want to manage.",
        )

        make_button(
            top_bar,
            "Preview pending games",
            self.view_pending_dry_run,
            variant="purple",
            tooltip=(
                "Scan Heroic without changing shortcuts.vdf. Lists pending games in the activity log "
                "and lets you turn unwanted titles into JUNK_PATTERNS filters."
            ),
        ).pack(side="left", padx=3)

        make_button(
            top_bar,
            "Restore Steam library",
            self.restore_library,
            variant="card",
            tooltip="Restore the selected Steam account's shortcuts.vdf from its most recent backup.",
        ).pack(side="left", padx=3)

        self.summary_label = tk.Label(
            top_bar,
            text="",
            bg=PALETTE["bg_secondary"],
            fg=PALETTE["fg_muted"],
            font=("Sans", 9),
        )
        self.summary_label.pack(side="right")

        # Filters area (JUNK_PATTERNS and additional options)
        filters_box = self._make_bordered_frame(parent, bg=PALETTE["bg_secondary"], padx=10, pady=6)
        filters_box.pack(side="top", fill="x", padx=14, pady=4)

        left_card = self._make_bordered_frame(filters_box, bg=PALETTE["bg_card"], padx=10, pady=6)
        left_card.pack(side="left", fill="both", expand=True, padx=(0, 4))

        junk_header = tk.Frame(left_card, bg=PALETTE["bg_card"])
        junk_header.pack(fill="x", pady=(0, 2))

        tk.Label(
            junk_header,
            text="Filters (JUNK_PATTERNS)",
            bg=PALETTE["bg_card"],
            fg=PALETTE["fg_main"],
            font=("Sans", 10, "bold"),
        ).pack(side="left")

        make_button(
            junk_header,
            "Uncheck all",
            lambda: self._set_all_junk_filters(False),
            variant="card",
            tooltip="Disable all built-in and custom JUNK_PATTERNS filters.",
        ).pack(side="right", padx=2)

        make_button(
            junk_header,
            "Check all",
            lambda: self._set_all_junk_filters(True),
            variant="card",
            tooltip="Enable all built-in and custom JUNK_PATTERNS filters, including Demo.",
        ).pack(side="right", padx=2)

        patterns_grid = tk.Frame(left_card, bg=PALETTE["bg_card"])
        patterns_grid.pack(fill="x", pady=2)

        cols = 7
        for idx, (label, _pat, _def, tip) in enumerate(DEFAULT_JUNK_ITEMS):
            r, c = divmod(idx, cols)
            cb = make_checkbox(
                patterns_grid,
                text=label,
                variable=self.pattern_vars[label],
                command=self.scan_libraries,
                bg=PALETTE["bg_card"],
                fg=PALETTE["fg_main"],
                font_size=8,
                tooltip=tip,
            )
            cb.grid(row=r, column=c, sticky="w", padx=6, pady=1)

        self.custom_patterns_frame = tk.Frame(left_card, bg=PALETTE["bg_card"])
        self.custom_patterns_frame.pack(fill="x", pady=2)
        self._rebuild_custom_patterns_ui()

        btn_filter_row = tk.Frame(left_card, bg=PALETTE["bg_card"])
        btn_filter_row.pack(fill="x", pady=(2, 0))

        make_button(
            btn_filter_row,
            "Save filters",
            self.on_save_filters,
            variant="purple",
            tooltip="Save the current built-in filters, custom rules, and SteamGridDB preferences.",
        ).pack(side="left", padx=2)

        make_button(
            btn_filter_row,
            "Reset filters",
            self.on_reset_filters,
            variant="card",
            tooltip="Remove custom rules and restore default filters. Demo will be unchecked by default.",
        ).pack(side="left", padx=4)

        right_card = self._make_bordered_frame(filters_box, bg=PALETTE["bg_card"], padx=10, pady=6)
        right_card.pack(side="right", fill="both", expand=True, padx=(0, 4))

        tk.Label(
            right_card,
            text="Options & additional filters",
            bg=PALETTE["bg_card"],
            fg=PALETTE["fg_main"],
            font=("Sans", 10, "bold"),
        ).pack(anchor="w", pady=(0, 2))

        make_checkbox(
            right_card,
            text="Hide filtered items in log",
            variable=self.quiet_filter_var,
            command=self.scan_libraries,
            bg=PALETTE["bg_card"],
            fg=PALETTE["fg_main"],
            font_size=9,
            tooltip="Hide [FILTERED] log entries while scanning or previewing. This does not change which games are filtered.",
        ).pack(anchor="w", pady=1)

        make_checkbox(
            right_card,
            text="Allow changes while Steam is running",
            variable=self.allow_steam_running_var,
            command=self.refresh_steam_status,
            bg=PALETTE["bg_card"],
            fg=PALETTE["fg_main"],
            font_size=9,
            tooltip="Allow shortcuts.vdf changes while Steam is open. Steam may overwrite those changes when it exits.",
        ).pack(anchor="w", pady=1)

        make_checkbox(
            right_card,
            text="Only show games not already in Steam",
            variable=self.only_not_in_steam_var,
            command=self.scan_libraries,
            bg=PALETTE["bg_card"],
            fg=PALETTE["fg_main"],
            font_size=9,
            tooltip="Show only Heroic games not found in this account's shortcuts.vdf. Uncheck to also show existing Heroic games and other Steam shortcuts.",
        ).pack(anchor="w", pady=1)

        make_checkbox(
            right_card,
            text="Download SteamGridDB artwork when syncing",
            variable=self.sgdb_auto_download_var,
            command=self._persist_all,
            bg=PALETTE["bg_card"],
            fg=PALETTE["green_hover"],
            font_size=9,
            tooltip="Automatically look up and download enabled artwork types for newly added games. Requires a SteamGridDB API key.",
        ).pack(anchor="w", pady=1)

        store_row = tk.Frame(right_card, bg=PALETTE["bg_card"])
        store_row.pack(anchor="w", pady=(4, 0))
        tk.Label(
            store_row,
            text="Store:",
            bg=PALETTE["bg_card"],
            fg=PALETTE["fg_main"],
            font=("Sans", 9, "bold"),
        ).pack(side="left", padx=2)

        store_combo = ttk.Combobox(
            store_row,
            textvariable=self.store_filter_var,
            values=["All", "Epic", "GOG", "Amazon", "Heroic-Sideload", "Steam shortcut"],
            state="readonly",
            style="Dark.TCombobox",
            width=16,
        )
        store_combo.pack(side="left", padx=4)
        store_combo.bind("<<ComboboxSelected>>", lambda _e: self.scan_libraries())
        ToolTip(
            store_combo,
            "Filter by Heroic store, choose Steam shortcut for non-Heroic shortcuts, or choose All to include every source.",
        )

        # Pack the bottom action bar before the expandable center area.
        action_bar = tk.Frame(parent, bg=PALETTE["bg_main"])
        action_bar.pack(side="bottom", fill="x", padx=14, pady=(4, 6))

        self.info_footer = tk.Label(
            action_bar,
            text="",
            bg=PALETTE["bg_main"],
            fg=PALETTE["fg_muted"],
            font=("Sans", 9),
        )
        self.info_footer.pack(side="left")

        self.download_for_existing_btn = make_button(
            action_bar,
            "Download selected artwork",
            lambda: self.download_art_for_existing_steam_games(selected_only=True),
            variant="card",
            tooltip=(
                "Download artwork only for selected games already in Steam. Uncheck "
                "'Only show games not already in Steam' to display them. Icon paths are queued "
                "in SQLite; use Save / Sync to write them to shortcuts.vdf."
            ),
        )
        self.download_for_existing_btn.pack(side="right", padx=(0, 8))

        self.sync_btn = make_button(
            action_bar,
            "Save / Sync",
            self.sync_selected,
            variant="green",
            tooltip=(
                "Save selected Heroic games and pending shortcut changes to shortcuts.vdf after creating a backup."
            ),
        )
        self.sync_btn.pack(side="right")

        # Center area: Library (left) + pending titles for JUNK_PATTERNS (right)
        middle_panes = tk.Frame(parent, bg=PALETTE["bg_main"])
        middle_panes.pack(side="top", fill="both", expand=True, padx=14, pady=4)

        games_panel = self._make_bordered_frame(middle_panes, bg=PALETTE["bg_card"], padx=10, pady=8)
        games_panel.pack(side="left", fill="both", expand=True, padx=(0, 4))

        g_head = tk.Frame(games_panel, bg=PALETTE["bg_card"])
        g_head.pack(fill="x", pady=(0, 2))
        tk.Label(
            g_head,
            text="Library",
            bg=PALETTE["bg_card"],
            fg=PALETTE["fg_main"],
            font=("Sans", 10, "bold"),
        ).pack(side="left")

        make_button(
            g_head,
            "Uncheck all",
            lambda: self._set_all_games(False),
            variant="card",
            tooltip="Clear the selection for every game currently shown.",
        ).pack(side="right", padx=2)

        make_button(
            g_head,
            "Check all",
            lambda: self._set_all_games(True),
            variant="card",
            tooltip="Select every game currently shown, including games already in Steam.",
        ).pack(side="right", padx=2)

        self.games_canvas, self.games_frame = self._make_scrollable_list(games_panel, height=180)

        junk_panel = self._make_bordered_frame(middle_panes, bg=PALETTE["bg_card"], padx=10, pady=8)
        junk_panel.pack(side="right", fill="both", expand=True, padx=(4, 0))

        j_head = tk.Frame(junk_panel, bg=PALETTE["bg_card"])
        j_head.pack(fill="x", pady=(0, 2))
        tk.Label(
            j_head,
            text="Pending games → JUNK_PATTERNS",
            bg=PALETTE["bg_card"],
            fg=PALETTE["fg_main"],
            font=("Sans", 10, "bold"),
        ).pack(side="left")

        make_button(
            j_head,
            "Add to filters",
            self.add_selected_pending_to_junk,
            variant="purple",
            tooltip="Turn the checked pending titles below into custom JUNK_PATTERNS filters and save them.",
        ).pack(side="right")

        tk.Label(
            junk_panel,
            text="Click 'Preview pending games', then check titles to add as filters:",
            bg=PALETTE["bg_card"],
            fg=PALETTE["fg_muted"],
            font=("Sans", 8),
        ).pack(anchor="w", pady=(0, 2))

        self.junk_canvas, self.junk_list_frame = self._make_scrollable_list(junk_panel, height=180)

    def _build_sgdb_tab(self, parent: tk.Frame):
        """Build the SteamGridDB settings and connection test."""
        container = tk.Frame(parent, bg=PALETTE["bg_main"], padx=14, pady=12)
        container.pack(fill="both", expand=True)

        api_card = tk.Frame(
            container,
            bg=PALETTE["bg_card"],
            highlightbackground=PALETTE["border"],
            highlightthickness=1,
            padx=14,
            pady=12,
        )
        api_card.pack(fill="x", pady=6)

        tk.Label(
            api_card,
            text="SteamGridDB API settings",
            bg=PALETTE["bg_card"],
            fg=PALETTE["fg_main"],
            font=("Sans", 11, "bold"),
        ).pack(anchor="w", pady=2)

        tk.Label(
            api_card,
            text=f"Create an API key at {SGDB_API_KEY_URL} (API v2: {SGDB_BASE_URL}), then paste it below:",
            bg=PALETTE["bg_card"],
            fg=PALETTE["fg_muted"],
            font=("Sans", 9),
        ).pack(anchor="w", pady=2)

        link_lbl = tk.Label(
            api_card,
            text=f"Open {SGDB_API_KEY_URL}",
            bg=PALETTE["bg_card"],
            fg=PALETTE["purple_hover"],
            font=("Sans", 9, "underline", "bold"),
            cursor="hand2",
        )
        link_lbl.pack(anchor="w", pady=2)
        link_lbl.bind("<Button-1>", lambda _e: webbrowser.open(SGDB_API_KEY_URL))
        ToolTip(link_lbl, "Open the SteamGridDB API key page in your default browser.")

        key_row = tk.Frame(api_card, bg=PALETTE["bg_card"])
        key_row.pack(fill="x", pady=6)

        self.api_edit_btn = make_button(
            key_row,
            "Edit",
            self._toggle_sgdb_api_key_edit,
            variant="card",
            tooltip="Switch the API key field between read-only and edit mode.",
        )
        self.api_edit_btn.pack(side="left", padx=2)

        self.api_edit_status_lbl = tk.Label(
            key_row,
            text="Edit disabled",
            bg=PALETTE["bg_card"],
            fg=PALETTE["green_hover"],
            font=("Sans", 9),
        )
        self.api_edit_status_lbl.pack(side="left", pady=2)

        self.api_entry = tk.Entry(
            key_row,
            textvariable=self.sgdb_api_key_var,
            bg=PALETTE["danger"],
            fg=PALETTE["fg_main"],
            readonlybackground=PALETTE["bg_secondary"],
            insertbackground=PALETTE["fg_main"],
            highlightbackground=PALETTE["border"],
            highlightcolor=PALETTE["purple"],
            highlightthickness=1,
            relief="flat",
            font=("Monospace", 10),
            show="*",
            state="readonly",
        )
        self.api_entry.pack(side="left", fill="x", expand=True, padx=4, ipady=4)

        self.api_visibility_btn = make_button(
            key_row,
            "Show",
            self._toggle_sgdb_api_key_visibility,
            variant="card",
            tooltip="Show or hide the SteamGridDB API key.",
        )
        self.api_visibility_btn.pack(side="left", padx=2)

        make_button(
            key_row,
            "Save API key",
            self.on_save_sgdb_settings,
            variant="purple",
            tooltip="Save the API key and artwork preferences locally.",
        ).pack(side="left", padx=4)

        make_button(
            key_row,
            "Test connection",
            self.on_test_sgdb_key,
            variant="card",
            tooltip="Check that the API key can connect to SteamGridDB.",
        ).pack(side="left", padx=2)

        arts_card = tk.Frame(
            container,
            bg=PALETTE["bg_card"],
            highlightbackground=PALETTE["border"],
            highlightthickness=1,
            padx=14,
            pady=12,
        )
        arts_card.pack(fill="x", pady=6)

        tk.Label(
            arts_card,
            text="Artwork is saved in Steam's config/grid/ folder",
            bg=PALETTE["bg_card"],
            fg=PALETTE["fg_main"],
            font=("Sans", 11, "bold"),
        ).pack(anchor="w", pady=2)

        make_checkbox(
            arts_card,
            text="Automatically download artwork when adding games from the Sync tab",
            variable=self.sgdb_auto_download_var,
            command=self._persist_all,
            bg=PALETTE["bg_card"],
            fg=PALETTE["fg_main"],
            font_size=9,
            tooltip="When enabled, look up and download enabled artwork types for each newly added game.",
        ).pack(anchor="w", pady=1)

        make_checkbox(
            arts_card,
            text="Vertical cover (Grid Portrait 600x900)",
            variable=self.sgdb_portrait_var,
            command=self._persist_all,
            bg=PALETTE["bg_card"],
            fg=PALETTE["fg_main"],
            font_size=9,
            tooltip="The vertical cover shown in the main Steam library grid.",
        ).pack(anchor="w", pady=1)

        make_checkbox(
            arts_card,
            text="Horizontal cover (Wide Grid 920x430 / 460x215)",
            variable=self.sgdb_wide_var,
            command=self._persist_all,
            bg=PALETTE["bg_card"],
            fg=PALETTE["fg_main"],
            font_size=9,
            tooltip="The horizontal cover used in recent-game lists and featured sections.",
        ).pack(anchor="w", pady=1)

        make_checkbox(
            arts_card,
            text="Game header background (Hero 3840x1240 )",
            variable=self.sgdb_hero_var,
            command=self._persist_all,
            bg=PALETTE["bg_card"],
            fg=PALETTE["fg_main"],
            font_size=9,
            tooltip="The background image shown at the top of a game's Steam page.",
        ).pack(anchor="w", pady=1)

        make_checkbox(
            arts_card,
            text="Transparent logo (Logo 1280 px wide and/or 720 px tall)",
            variable=self.sgdb_logo_var,
            command=self._persist_all,
            bg=PALETTE["bg_card"],
            fg=PALETTE["fg_main"],
            font_size=9,
            tooltip="The transparent game logo layered over the Steam header artwork.",
        ).pack(anchor="w", pady=1)

        make_checkbox(
            arts_card,
            text="Game icon (Icon 256x256 / 512x512)",
            variable=self.sgdb_icon_var,
            command=self._persist_all,
            bg=PALETTE["bg_card"],
            fg=PALETTE["fg_main"],
            font_size=9,
            tooltip="The icon shown in the Steam library sidebar and for shortcuts.",
        ).pack(anchor="w", pady=1)

        batch_row = tk.Frame(arts_card, bg=PALETTE["bg_card"])
        batch_row.pack(anchor="w", pady=8)

        make_button(
            batch_row,
            "Download artwork for all games already in Steam",
            self.download_art_for_existing_steam_games,
            variant="attention",
            tooltip= (
                "\u26A0 ATTENTION \u26A0\n"
                "Batch download artwork for every matching Heroic game already in the selected account's shortcuts.vdf.\n"
                "Icon paths are queued in SQLite; use Save / Sync to write them to shortcuts.vdf.\n"
                "This can take a while. Existing artwork files are kept and are not overwritten."
            ),
        ).pack(side="left")

    def _build_all_games_tab(self, parent: tk.Frame):
        """Build the search, filters, and unified Steam games table."""
        self._all_games_cache: List[Tuple[str, str, str, str]] = []
        self.all_games_search_var = tk.StringVar(value="")
        self.all_games_store_var = tk.StringVar(value="All")
        self.all_games_show_tools_var = tk.BooleanVar(value=False)

        tk.Label(
            parent,
            text=(
                "Steam Web API results may differ from the Steam client. Private games, unplayed free-to-play titles, "
                "Family Sharing games, demos, and tools may be missing."
            ),
            bg=PALETTE["bg_main"],
            fg=PALETTE["fg_muted"],
            font=("Sans", 9),
            wraplength=760,
            justify="left",
        ).pack(anchor="w", padx=12, pady=(4, 2))

        filter_bar = tk.Frame(
            parent,
            bg=PALETTE["bg_secondary"],
            highlightbackground=PALETTE["border"],
            highlightthickness=1,
            padx=12,
            pady=8,
        )
        filter_bar.pack(fill="x", padx=14, pady=(10, 6))

        tk.Label(
            filter_bar,
            text="Search:",
            bg=PALETTE["bg_secondary"],
            fg=PALETTE["fg_main"],
            font=("Sans", 9, "bold"),
        ).pack(side="left", padx=(0, 4))

        search_entry = tk.Entry(
            filter_bar,
            textvariable=self.all_games_search_var,
            bg=PALETTE["bg_main"],
            fg=PALETTE["fg_main"],
            insertbackground=PALETTE["fg_main"],
            highlightbackground=PALETTE["border"],
            highlightcolor=PALETTE["purple"],
            highlightthickness=1,
            relief="flat",
            font=("Sans", 9),
            width=26,
        )
        search_entry.pack(side="left", padx=4, ipady=3)
        search_entry.bind("<KeyRelease>", lambda _e: self._apply_all_games_filter())

        tk.Label(
            filter_bar,
            text="Store:",
            bg=PALETTE["bg_secondary"],
            fg=PALETTE["fg_main"],
            font=("Sans", 9, "bold"),
        ).pack(side="left", padx=(10, 4))

        self.all_games_store_combo = ttk.Combobox(
            filter_bar,
            textvariable=self.all_games_store_var,
            values=["All"],
            state="readonly",
            width=18,
        )
        self.all_games_store_combo.pack(side="left", padx=4)
        self.all_games_store_combo.bind("<<ComboboxSelected>>", lambda _e: self._apply_all_games_filter())

        make_checkbox(
            filter_bar,
            text="Show Proton and runtime tools",
            variable=self.all_games_show_tools_var,
            command=self._apply_all_games_filter,
            bg=PALETTE["bg_secondary"],
            fg=PALETTE["fg_main"],
            font_size=9,
            tooltip="Include or hide Proton versions, Steam Linux Runtime entries, and other support tools.",
        ).pack(side="left", padx=(10, 4))

        api_tooltip = (
            "\u26A0 ATTENTION \u26A0\n"
            "Fetch games owned by this Steam account that are not installed locally and cache the results.\n"
            "• Avoid repeated requests; Steam may rate-limit the API.\n"
            "• Private profiles or game details, unplayed free-to-play titles, Family Sharing games, demos, and tools may be omitted.\n"
            "• Requires a Steam Web API key. Void V prompts to save one locally if it is not configured."
        )

        make_button(
            filter_bar,
            "Search Steam not installed",
            self.fetch_uninstalled_steam_games_api,
            variant="card",
            tooltip=api_tooltip,
        ).pack(side="right", padx=(0, 6))

        make_button(
            filter_bar,
            "Refresh list",
            self.refresh_all_games_tab,
            variant="purple",
            tooltip="Reload shortcuts, installed games, and cached account games for the selected Steam account.",
        ).pack(side="right", padx=2)

        self.all_games_count_lbl = tk.Label(
            filter_bar,
            text="",
            bg=PALETTE["bg_secondary"],
            fg=PALETTE["fg_muted"],
            font=("Sans", 9),
        )
        self.all_games_count_lbl.pack(side="right", padx=10)

        table_card = tk.Frame(
            parent,
            bg=PALETTE["bg_card"],
            highlightbackground=PALETTE["border"],
            highlightthickness=1,
            padx=10,
            pady=8,
        )
        table_card.pack(fill="both", expand=True, padx=14, pady=(0, 10))

        cols = ("game", "store", "appid", "detail")
        self.all_games_tree = ttk.Treeview(table_card, columns=cols, show="headings", selectmode="none")
        self.all_games_tree.heading("game", text="Game")
        self.all_games_tree.heading("store", text="Store / Source")
        self.all_games_tree.heading("appid", text="AppID")
        self.all_games_tree.heading("detail", text="Location / Details")

        self.all_games_tree.column("game", width=300, anchor="w")
        self.all_games_tree.column("store", width=150, anchor="w")
        self.all_games_tree.column("appid", width=130, anchor="w")
        self.all_games_tree.column("detail", width=380, anchor="w")

        vsb = ttk.Scrollbar(table_card, orient="vertical", command=self.all_games_tree.yview)
        self.all_games_tree.configure(yscrollcommand=vsb.set)
        self.all_games_tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")

        self.refresh_all_games_tab()

    def _build_free_to_keep_tab(self, parent: tk.Frame) -> None:
        """Build the GamerPower feed, status filters, and action list."""
        self._f2k_cache_path = CACHE_DIR / "f2k_feed_cache.json"
        self._f2k_offers: List[Dict[str, str]] = []
        self._f2k_claimed: Dict[str, dict] = {}
        self._f2k_skipped: Dict[str, dict] = {}
        self._f2k_row_widgets: Dict[str, tk.Widget] = {}
        self._f2k_refresh_in_progress = False
        self._f2k_updated_at = ""

        description = tk.Label(
            parent,
            text="Current free-to-keep game offers from Epic, GOG, Amazon/Luna, and Steam.",
            bg=PALETTE["bg_main"],
            fg=PALETTE["fg_muted"],
            font=("Sans", 9),
            anchor="w",
        )
        description.pack(fill="x", padx=14, pady=(8, 3))

        toolbar = self._make_bordered_frame(parent, bg=PALETTE["bg_secondary"], padx=10, pady=7)
        toolbar.pack(fill="x", padx=14, pady=(2, 5))

        self._f2k_refresh_btn = make_button(
            toolbar,
            "Refresh offers",
            self._refresh_free_to_keep,
            variant="purple",
            tooltip="Manually fetch the latest free-to-keep offers from GamerPower.",
        )
        self._f2k_refresh_btn.pack(side="left", padx=(0, 10))
        self._f2k_updated_lbl = tk.Label(
            toolbar,
            text="Last update: Not available",
            bg=PALETTE["bg_secondary"],
            fg=PALETTE["fg_muted"],
            font=("Sans", 9),
        )
        self._f2k_updated_lbl.pack(side="left", fill="x", expand=True)
        self._f2k_count_lbl = tk.Label(
            toolbar,
            text="",
            bg=PALETTE["bg_secondary"],
            fg=PALETTE["fg_muted"],
            font=("Sans", 9),
        )
        self._f2k_count_lbl.pack(side="right", padx=(8, 0))
        self._f2k_notice_lbl = tk.Label(
            parent,
            text="Click Refresh offers to load current offers.",
            bg=PALETTE["bg_main"],
            fg=PALETTE["fg_muted"],
            font=("Sans", 9),
            anchor="w",
            justify="left",
        )
        self._f2k_notice_lbl.pack(fill="x", padx=16, pady=(0, 3))

        filters = self._make_bordered_frame(parent, bg=PALETTE["bg_secondary"], padx=10, pady=5)
        filters.pack(fill="x", padx=14, pady=(0, 5))
        tk.Label(
            filters,
            text="Show:",
            bg=PALETTE["bg_secondary"],
            fg=PALETTE["fg_main"],
            font=("Sans", 9, "bold"),
        ).pack(side="left", padx=(0, 8))

        self._f2k_filter_vars: Dict[str, tk.BooleanVar] = {}
        for label, selected in (("Pending", True), ("Claimed", False), ("Skip", False)):
            var = tk.BooleanVar(value=selected)
            self._f2k_filter_vars[label] = var
            make_checkbox(
                filters,
                text=f"{label}",
                variable=var,
                command=self._render_f2k_offers,
                bg=PALETTE["bg_secondary"],
                fg=PALETTE["fg_main"],
                font_size=9,
            ).pack(side="left", padx=(0, 10))

        _canvas, self._f2k_list_frame = self._make_scrollable_list(parent, height=250)
        self._reload_f2k_tracking()
        self._f2k_offers, self._f2k_updated_at, cache_error = self._read_f2k_cache()
        if cache_error:
            self.log(f"[Free to Keep] {cache_error}")
        elif self._f2k_offers:
            self._sync_f2k_offers(self._f2k_offers, self._f2k_updated_at)
        self._set_f2k_updated_label(self._f2k_updated_at)
        if self._f2k_offers:
            self._f2k_notice_lbl.configure(text="Showing the locally cached offers.")
        self._render_f2k_offers()

    def _on_tab_changed(self, event: tk.Event) -> None:
        """Expire old skips and refresh the feed when its tab is opened."""
        notebook = event.widget
        if notebook.select() == self._f2k_tab_id:
            self._reload_f2k_tracking()
            self._render_f2k_offers()
            self._refresh_free_to_keep()

    def _reload_f2k_tracking(self) -> None:
        """Remove expired skips and load the current offer statuses from SQLite."""
        now_epoch = datetime.now(timezone.utc).timestamp()
        with self.db_conn:
            self.db_conn.execute(
                "DELETE FROM f2k_state WHERE expires_at < ? AND status = 'skipped'",
                (now_epoch,),
            )
        rows = self.db_conn.execute(
            "SELECT item_key, title, store, stamped_at, status FROM f2k_state"
        ).fetchall()
        self._f2k_claimed = {}
        self._f2k_skipped = {}
        for row in rows:
            target = self._f2k_claimed if row["status"] == "claimed" else self._f2k_skipped
            target[row["item_key"]] = {
                "title": row["title"],
                "store": row["store"],
                "stamped_at": row["stamped_at"],
            }

    def _read_f2k_cache(self) -> Tuple[List[Dict[str, str]], str, str]:
        """Return normalized cached offers, their timestamp, and any cache warning."""
        if not self._f2k_cache_path.is_file():
            db_offers, db_updated_at = self._read_f2k_db_cache()
            return db_offers, db_updated_at, ""
        try:
            payload = json.loads(self._f2k_cache_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            db_offers, db_updated_at = self._read_f2k_db_cache()
            return (
                db_offers,
                db_updated_at,
                f"Could not read the local feed cache; using the SQLite copy: {exc}",
            )
        if not isinstance(payload, dict) or not isinstance(payload.get("offers"), list):
            db_offers, db_updated_at = self._read_f2k_db_cache()
            return (
                db_offers,
                db_updated_at,
                "The local feed cache has an invalid format; using the SQLite copy.",
            )

        offers: Dict[str, Dict[str, str]] = {}
        for raw in payload["offers"]:
            offer = normalize_f2k_offer(raw)
            if offer:
                offers[offer["key"]] = offer
        updated_at = str(payload.get("updated_at", "")).strip()
        return sort_f2k_offers(list(offers.values())), updated_at, ""

    def _read_f2k_db_cache(self) -> Tuple[List[Dict[str, str]], str]:
        rows = self.db_conn.execute(
            """
            SELECT item_key, external_id, title, store, raw_store, offer_type,
                   store_url, worth, end_date
            FROM f2k_offers WHERE is_active = 1
            ORDER BY store ASC, normalized_title ASC
            """
        ).fetchall()
        timestamp = self.db_conn.execute(
            "SELECT MAX(fetched_at) FROM f2k_offers WHERE is_active = 1"
        ).fetchone()[0]
        offers = [
            {
                "key": row["item_key"],
                "id": row["external_id"],
                "title": row["title"],
                "store": row["store"],
                "raw_store": row["raw_store"],
                "type": row["offer_type"],
                "url": row["store_url"],
                "worth": row["worth"],
                "end_date": row["end_date"],
            }
            for row in rows
        ]
        return offers, str(timestamp or "")

    def _save_f2k_cache(self, offers: List[Dict[str, str]], updated_at: str) -> None:
        write_json_atomically(
            self._f2k_cache_path,
            {"version": 1, "updated_at": updated_at, "offers": offers},
        )

    def _sync_f2k_offers(self, offers: List[Dict[str, str]], fetched_at: str) -> None:
        """Synchronize the cached feed into SQLite without changing user statuses."""
        with self.db_conn:
            self.db_conn.execute("UPDATE f2k_offers SET is_active = 0")
            for offer in offers:
                self.db_conn.execute(
                    """
                    INSERT INTO f2k_offers (
                        item_key, external_id, title, normalized_title, store, raw_store,
                        offer_type, store_url, worth, end_date, fetched_at, is_active
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                    ON CONFLICT (item_key) DO UPDATE SET
                        external_id = excluded.external_id,
                        title = excluded.title,
                        normalized_title = excluded.normalized_title,
                        store = excluded.store,
                        raw_store = excluded.raw_store,
                        offer_type = excluded.offer_type,
                        store_url = excluded.store_url,
                        worth = excluded.worth,
                        end_date = excluded.end_date,
                        fetched_at = excluded.fetched_at,
                        is_active = 1
                    """,
                    (
                        offer["key"],
                        offer.get("id", ""),
                        offer["title"],
                        normalize_title(offer["title"]),
                        offer["store"],
                        offer.get("raw_store", offer["store"]),
                        offer.get("type", "game"),
                        offer["url"],
                        offer.get("worth", ""),
                        offer.get("end_date", ""),
                        fetched_at or self._utc_now(),
                    ),
                )

    def _set_f2k_updated_label(self, updated_at: str) -> None:
        if not updated_at:
            self._f2k_updated_lbl.configure(text="Last update: Not available")
            return
        try:
            parsed = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            display_time = parsed.astimezone().strftime("%Y-%m-%d %H:%M")
        except ValueError:
            display_time = updated_at
        self._f2k_updated_lbl.configure(text=f"Last update: {display_time}")

    def _refresh_free_to_keep(self) -> None:
        """Fetch the feed on a worker thread and update Tk only via root.after."""
        if self._f2k_refresh_in_progress:
            return
        self._reload_f2k_tracking()

        self._f2k_refresh_in_progress = True
        set_button_enabled(self._f2k_refresh_btn, False)
        self._f2k_notice_lbl.configure(text="Refreshing offers...")

        def fetch_in_background() -> None:
            try:
                request = urllib.request.Request(
                    F2K_API_URL,
                    headers={"User-Agent": "VoidV-HeroicToSteam/1.0", "Accept": "application/json"},
                )
                with urllib.request.urlopen(request, timeout=12.0) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                if not isinstance(payload, list):
                    raise ValueError("GamerPower returned an unexpected response format.")

                unique_offers: Dict[str, Dict[str, str]] = {}
                for raw in payload:
                    offer = normalize_f2k_offer(raw)
                    if offer:
                        unique_offers[offer["key"]] = offer
                offers = sort_f2k_offers(list(unique_offers.values()))
                updated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
                cache_warning = ""
                try:
                    self._save_f2k_cache(offers, updated_at)
                except OSError as exc:
                    cache_warning = f"Offers were fetched, but the cache could not be saved: {exc}"
                result = (offers, updated_at, False, "", cache_warning)
            except (
                urllib.error.URLError,
                TimeoutError,
                OSError,
                UnicodeDecodeError,
                json.JSONDecodeError,
                ValueError,
                http.client.HTTPException,
            ) as exc:
                cached_offers, cached_updated_at, cache_error = self._read_f2k_cache()
                result = (cached_offers, cached_updated_at, True, str(exc), cache_error)

            try:
                self.root.after(0, lambda result=result: self._finish_f2k_refresh(*result))
            except tk.TclError:
                return

        threading.Thread(
            target=fetch_in_background,
            name="free-to-keep-refresh",
            daemon=True,
        ).start()

    def _finish_f2k_refresh(
        self,
        offers: List[Dict[str, str]],
        updated_at: str,
        used_cache: bool,
        error: str,
        cache_warning: str,
    ) -> None:
        """Apply a completed feed refresh on the Tk main thread."""
        self._f2k_refresh_in_progress = False
        set_button_enabled(self._f2k_refresh_btn, True)
        self._f2k_offers = offers
        self._f2k_updated_at = updated_at
        if not error:
            try:
                self._sync_f2k_offers(offers, updated_at)
            except sqlite3.Error as exc:
                cache_warning = f"Offers were fetched, but SQLite could not be updated: {exc}"
        self._set_f2k_updated_label(updated_at)
        self._render_f2k_offers()

        if error:
            if updated_at or offers:
                status = f"Refresh failed; showing cached offers. {error}"
            else:
                status = f"Refresh failed and no valid cache is available. {error}"
            self._f2k_notice_lbl.configure(text=status, fg=PALETTE["fg_warning"])
            self.log(f"[Free to Keep] {status}")
        elif cache_warning:
            self._f2k_notice_lbl.configure(text=cache_warning, fg=PALETTE["fg_warning"])
            self.log(f"[Free to Keep] {cache_warning}")
        else:
            source = "cached" if used_cache else "updated"
            status = f"Feed {source}: {len(offers)} supported offer(s)."
            self._f2k_notice_lbl.configure(text=status, fg=PALETTE["fg_muted"])
            self.log(f"[Free to Keep] {status}")

    def _f2k_offer_status(self, offer: Dict[str, str]) -> str:
        key = offer["key"]
        if key in self._f2k_claimed:
            return "Claimed"
        if key in self._f2k_skipped:
            return "Skip"
        return "Pending"

    def _render_f2k_offers(self) -> None:
        """Render in-memory offers and statuses without reading files or making requests."""
        if not hasattr(self, "_f2k_list_frame"):
            return
        for child in self._f2k_list_frame.winfo_children():
            child.destroy()
        self._f2k_row_widgets.clear()

        visible_count = 0
        for offer in self._f2k_offers:
            key = offer["key"]
            status = self._f2k_offer_status(offer)
            if not self._f2k_filter_vars[status].get():
                continue
            visible_count += 1

            row = self._make_bordered_frame(
                self._f2k_list_frame,
                bg=PALETTE["bg_secondary"],
                padx=8,
                pady=5,
            )
            row.pack(fill="x", padx=5, pady=3)
            row.grid_columnconfigure(1, weight=1)

            tk.Label(
                row,
                text=offer["store"],
                width=8,
                anchor="w",
                bg=PALETTE["bg_secondary"],
                fg=PALETTE["purple_hover"],
                font=("Sans", 9, "bold"),
            ).grid(row=0, column=0, sticky="w", padx=(0, 8))

            title_label = tk.Label(
                row,
                text=offer["title"],
                anchor="w",
                justify="left",
                wraplength=420,
                bg=PALETTE["bg_secondary"],
                fg=PALETTE["fg_main"],
                font=("Sans", 9),
            )
            title_label.grid(row=0, column=1, sticky="ew", padx=(0, 8))
            row.bind(
                "<Configure>",
                lambda event, label=title_label: label.configure(
                    wraplength=max(160, event.width - 420)
                ),
                add="+",
            )

            make_button(
                row,
                "Open",
                lambda url=offer["url"]: self._open_f2k_offer(url),
                variant="card",
                tooltip="Open the GamerPower claim link in your browser.",
            ).grid(row=0, column=2, padx=3)

            status_colors = {
                "Pending": PALETTE["fg_muted"],
                "Claimed": PALETTE["on_green"],
                "Skip": PALETTE["fg_main"],
            }
            tk.Label(
                row,
                text=f"{status}",
                bg=PALETTE["bg_secondary"],
                fg=status_colors[status],
                font=("Sans", 9, "bold"),
            ).grid(row=0, column=3, padx=5)

            if status == "Pending":
                make_button(
                    row,
                    "Claimed",
                    lambda item=offer: self._mark_f2k_offer(item, "Claimed"),
                    variant="green",
                ).grid(row=0, column=4, padx=3)
                make_button(
                    row,
                    "Skip",
                    lambda item=offer: self._mark_f2k_offer(item, "Skip"),
                    variant="purple",
                ).grid(row=0, column=5, padx=(3, 0))

            self._f2k_row_widgets[key] = row

        self._f2k_count_lbl.configure(
            text=f"Showing {visible_count} of {len(self._f2k_offers)} offers"
        )

    def _open_f2k_offer(self, url: str) -> None:
        """Open an offer's claim URL only in response to a user click."""
        try:
            if not webbrowser.open(url):
                raise webbrowser.Error("No browser accepted the URL.")
        except (webbrowser.Error, OSError) as exc:
            self.log(f"[Free to Keep] Could not open offer URL: {exc}")
            messagebox.showwarning("Free to Keep", f"Could not open the offer URL:\n{exc}")

    def _mark_f2k_offer(self, offer: Dict[str, str], status: str) -> None:
        """Persist a user's status and remove only that offer's current row."""
        key = offer["key"]
        stamped_at = datetime.now(timezone.utc).timestamp()
        db_status = "claimed" if status == "Claimed" else "skipped"
        expires_at = stamped_at + F2K_SKIP_COOLDOWN_SECONDS if db_status == "skipped" else None
        try:
            with self.db_conn:
                self.db_conn.execute(
                    """
                    INSERT INTO f2k_state (item_key, title, store, status, stamped_at, expires_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT (item_key) DO UPDATE SET
                        title = excluded.title,
                        store = excluded.store,
                        status = excluded.status,
                        stamped_at = excluded.stamped_at,
                        expires_at = excluded.expires_at
                    """,
                    (key, offer["title"], offer["store"], db_status, stamped_at, expires_at),
                )
                self._database_log(
                    "info",
                    "free_to_keep",
                    f"{db_status}: {offer['title']} ({offer['store']})",
                )
        except sqlite3.Error as exc:
            self.log(f"[Free to Keep] Could not save {status} status: {exc}")
            messagebox.showerror("Free to Keep", f"Could not save the {status} status:\n{exc}")
            return

        entries = self._f2k_claimed if db_status == "claimed" else self._f2k_skipped
        entries[key] = {
            "title": offer["title"],
            "store": offer["store"],
            "stamped_at": stamped_at,
        }
        other = self._f2k_skipped if db_status == "claimed" else self._f2k_claimed
        other.pop(key, None)

        if status == "Claimed":
            self._f2k_claimed = entries
        else:
            self._f2k_skipped = entries

        row = self._f2k_row_widgets.pop(key, None)
        if row is not None and row.winfo_exists():
            row.destroy()
        self._f2k_count_lbl.configure(
            text=f"Showing {len(self._f2k_row_widgets)} of {len(self._f2k_offers)} offers"
        )
        self.log(f"[Free to Keep] {status}: {offer['title']} ({offer['store']}).")

    def _prompt_steam_api_key_modal(self) -> str:
        """Open a modal to configure the Steam Web API key without exposing it in the main window."""
        result_holder = {"key": ""}
        win = tk.Toplevel(self.root)
        win.title("Steam Web API settings")
        win.configure(bg=PALETTE["bg_secondary"])
        win.resizable(False, False)
        win.transient(self.root)

        card = tk.Frame(
            win,
            bg=PALETTE["bg_secondary"],
            highlightbackground=PALETTE["border"],
            highlightthickness=1,
            padx=16,
            pady=14,
        )
        card.pack(fill="both", expand=True, padx=10, pady=10)

        tk.Label(
            card,
            text="Steam Web API settings",
            bg=PALETTE["bg_secondary"],
            fg=PALETTE["fg_main"],
            font=("Sans", 11, "bold"),
            anchor="w",
        ).pack(fill="x")

        tk.Label(
            card,
            text=(
                "Create a key at https://steamcommunity.com/dev/apikey and paste it below.\n"
                "It will be stored locally in ~/.config/void_v/steam_web_api_config.json "
                "with restricted permissions (0600), and will not be shown in the main window."
            ),
            bg=PALETTE["bg_secondary"],
            fg=PALETTE["fg_muted"],
            font=("Sans", 9),
            justify="left",
            anchor="w",
        ).pack(fill="x", pady=(6, 6))

        link_lbl = tk.Label(
            card,
            text="Open https://steamcommunity.com/dev/apikey",
            bg=PALETTE["bg_secondary"],
            fg=PALETTE["purple"],
            font=("Sans", 9, "bold", "underline"),
            cursor="hand2",
            anchor="w",
        )
        link_lbl.pack(fill="x", pady=(0, 10))
        link_lbl.bind(
            "<Button-1>",
            lambda _e: webbrowser.open("https://steamcommunity.com/dev/apikey"),
        )

        key_var = tk.StringVar(value="")
        row = tk.Frame(card, bg=PALETTE["bg_secondary"])
        row.pack(fill="x")

        entry = tk.Entry(
            row,
            textvariable=key_var,
            show="*",
            bg=PALETTE["bg_main"],
            fg=PALETTE["fg_main"],
            insertbackground=PALETTE["fg_main"],
            highlightbackground=PALETTE["border"],
            highlightcolor=PALETTE["purple"],
            highlightthickness=1,
            relief="flat",
            font=("Sans", 9),
            width=44,
        )
        entry.pack(side="left", fill="x", expand=True, ipady=4, padx=(0, 8))
        entry.focus_set()

        def _save_and_close():
            """Validate and save the key with restricted permissions, then close the modal."""
            typed = key_var.get().strip()
            if not typed:
                messagebox.showwarning(
                    "API key required",
                    "Paste your Steam Web API key before saving.",
                    parent=win,
                )
                return

            cfg_dir = Path.home() / ".config" / "void_v"
            cfg_path = cfg_dir / "steam_web_api_config.json"
            try:
                cfg_dir.mkdir(parents=True, exist_ok=True)
                fd, tmp_name = tempfile.mkstemp(dir=str(cfg_dir), prefix=".steam-api-", suffix=".tmp")
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as stream:
                        os.fchmod(stream.fileno(), stat.S_IRUSR | stat.S_IWUSR)
                        json.dump(
                            {"steam_web_api_key": typed},
                            stream,
                            ensure_ascii=False,
                            indent=2,
                        )
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.replace(tmp_name, cfg_path)
                except Exception:
                    if os.path.exists(tmp_name):
                        os.remove(tmp_name)
                    raise
                self.log("[Steam API] API key saved locally with restricted permissions (0600).")
                result_holder["key"] = typed
                win.destroy()
            except Exception as exc:
                safe_err = self._sanitize_api_log(str(exc))
                self.log(f"[Steam API] Could not save steam_web_api_config.json: {safe_err}")
                messagebox.showerror(
                    "Could not save API key",
                    "Could not create ~/.config/void_v/steam_web_api_config.json.",
                    parent=win,
                )

        make_button(
            row,
            "Save API key",
            _save_and_close,
            variant="purple",
        ).pack(side="left")

        tk.Label(
            card,
            text="Private Steam profiles or private game details may prevent the full library from being returned.",
            bg=PALETTE["bg_secondary"],
            fg=PALETTE["fg_muted"],
            font=("Sans", 8),
            anchor="w",
        ).pack(fill="x", pady=(8, 0))

        win.bind("<Return>", lambda _e: _save_and_close())
        win.bind("<Escape>", lambda _e: win.destroy())
        win.update_idletasks()
        win.grab_set()
        self.root.wait_window(win)
        return result_holder["key"]

    def fetch_uninstalled_steam_games_api(self):
        """Fetch the account's Steam library, update the cache, and reload the table."""
        user_dir = self._get_current_user_dir()
        if not user_dir:
            messagebox.showwarning("Steam account required", "Select a Steam account before querying the API.")
            return

        steamid64 = self._steamid32_to_steamid64(user_dir.name)
        if not steamid64:
            messagebox.showerror("Invalid Steam ID", f"Could not convert account ID: {user_dir.name}")
            return

        api_key = self._get_steam_api_key()
        if not api_key:
            api_key = self._prompt_steam_api_key_modal()
            if not api_key:
                return

        try:
            games = self._fetch_steam_owned_games_api(api_key, steamid64)
            if not games:
                self.log(
                    f"[Steam API] No games were returned for {steamid64} "
                    "(check that the Steam profile and game details are public)."
                )
                messagebox.showwarning(
                    "No games returned",
                    "The API returned no games for this account.\n\n"
                    "This can happen when the Steam profile or game details are set to private.",
                )
                return

            updated_at = self._save_owned_games_cache(steamid64, games)
            self.log(f"[Steam API] Cache updated with {len(games)} account game(s) at {updated_at}.")
            self.refresh_all_games_tab()
            messagebox.showinfo(
                "Cache updated",
                f"Cached {len(games)} game(s) for this account.\n"
                "Games not installed locally will now appear as 'Steam / Not installed'.",
            )
        except urllib.error.HTTPError as exc:
            safe_err = self._sanitize_api_log(str(exc))
            self.log(f"[Steam API] HTTP error while querying the library: {safe_err}")
            messagebox.showerror(
                "Steam API error",
                f"HTTP error while querying the Steam Web API ({exc.code}).\n"
                "Avoid repeated requests and check your API key and profile privacy settings.",
            )
        except Exception as exc:
            safe_err = self._sanitize_api_log(str(exc))
            self.log(f"[Steam API] Request failed: {safe_err}")
            messagebox.showerror(
                "API request failed",
                "Could not refresh uninstalled games right now.\n"
                "The previous cache and local games are still available.",
            )

    def refresh_all_games_tab(self):
        """Refresh the All Games tab data and store options."""
        if not hasattr(self, "all_games_tree"):
            return
        user_dir = self._get_current_user_dir()
        if not user_dir:
            self._all_games_cache = []
            self._apply_all_games_filter()
            return

        self._all_games_cache = self._collect_all_steam_games(user_dir)
        stores = sorted({row[1] for row in self._all_games_cache if row[1]})
        current_store = self.all_games_store_var.get()
        values = ["All"] + stores
        self.all_games_store_combo["values"] = values
        if current_store not in values:
            self.all_games_store_var.set("All")

        self._apply_all_games_filter()

    def _apply_all_games_filter(self):
        """Filter the table by text, store, and auxiliary-entry type."""
        if not hasattr(self, "all_games_tree"):
            return
        for item in self.all_games_tree.get_children():
            self.all_games_tree.delete(item)

        query = self.all_games_search_var.get().strip().lower()
        store_filter = self.all_games_store_var.get()
        show_tools = bool(self.all_games_show_tools_var.get()) if hasattr(self, "all_games_show_tools_var") else False

        filtered = [
            row for row in self._all_games_cache
            if (show_tools or not self._is_proton_or_runtime(row[0], row[1], row[3]))
            and (store_filter == "All" or row[1] == store_filter)
            and (not query or query in f"{row[0]} {row[1]} {row[2]} {row[3]}".lower())
        ]

        for row in filtered:
            self.all_games_tree.insert("", "end", values=row)

        self.all_games_count_lbl.config(
            text=f"{len(filtered)} of {len(self._all_games_cache)} games"
        )    

    @staticmethod
    def _detect_store_from_shortcut(entry: dict) -> str:
        """Infer the source store from a shortcut's tags and launch options."""
        name = str(entry.get("AppName", entry.get("appname", ""))).strip()
        launch = str(entry.get("LaunchOptions", "") or entry.get("Exe", "")).strip()
        tags_dict = entry.get("tags", {})
        tags = [str(v).strip() for v in tags_dict.values()] if isinstance(tags_dict, dict) else []

        combined = f"{name} {launch} {' '.join(tags)}".lower()
        for store_label, key in (
            ("GOG", "gog"),
            ("Epic Games", "epic"),
            ("Amazon Games", "amazon"),
            ("Heroic", "heroic"),
        ):
            if key in combined:
                return store_label

        if tags:
            return ", ".join(tags)
        return "Steam / Non-Steam"

    @staticmethod
    def _is_proton_or_runtime(name: str, store: str = "", detail: str = "") -> bool:
        """Identify Proton, runtimes, and support tools by name and source."""
        text = f"{name} {store} {detail}".lower()
        patterns = (
            "proton ",
            "proton-",
            "proton_",
            "proton experimental",
            "proton hotfix",
            "steam linux runtime",
            "linux runtime",
            "soldier",
            "sniper",
            "scout",
            "steamworks common redistributables",
            "easyanticheat runtime",
            "battleye runtime",
        )
        return any(p in text for p in patterns)

    @staticmethod
    def _sanitize_api_log(text: str) -> str:
        """Remove possible secrets from URLs and messages before logging them."""
        if not text:
            return ""
        # Redact the API key if it appears in a URL or exception message.
        cleaned = re.sub(r"(?i)([?&](?:key|api_key)=)[^&\s]+", r"\1[REDACTED]", str(text))
        return cleaned.strip()

    def _get_steam_api_key(self) -> str:
        """Get the Steam Web API key from the environment or local settings file."""
        env_key = os.environ.get("STEAM_WEB_API_KEY", "").strip()
        if env_key:
            return env_key

        config_paths = (
            Path.home() / ".config" / "void_v" / "steam_web_api_config.json",
            Path.home() / ".config" / "heroic-to-steam" / "api_config.json",
        )
        for cfg_path in config_paths:
            if not cfg_path.is_file():
                continue
            try:
                data = json.loads(cfg_path.read_text(encoding="utf-8"))
                key = str(data.get("steam_web_api_key", "")).strip()
                if key:
                    return key
            except Exception as exc:
                self.log(f"[Steam API] Warning while reading local settings: {self._sanitize_api_log(str(exc))}")
        return ""

    @staticmethod
    def _steamid32_to_steamid64(account_id: str) -> str:
        """Convert a 32-bit Steam user ID to the SteamID64 format used by the Steam API."""
        clean = str(account_id).strip()
        if not clean.isdigit():
            return ""
        val = int(clean)
        if val >= 76561197960265728:
            return str(val)
        return str(val + 76561197960265728)

    def _get_owned_cache_path(self) -> Path:
        """Return the local cache path for games owned by the current account."""
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        return CACHE_DIR / "steam_owned_cache.json"

    def _sync_owned_games_to_db(
        self,
        steamid64: str,
        games: List[dict],
        synced_at: str,
    ) -> None:
        """Mirror the secure Steam-owned JSON cache into indexed SQLite rows."""
        user_dir = self._get_current_user_dir()
        account_id = user_dir.name if user_dir else str(steamid64)
        cache_path = self._get_owned_cache_path()
        with self.db_conn:
            self.db_conn.execute(
                "DELETE FROM steam_owned_games WHERE steam_account_id = ?",
                (account_id,),
            )
            self.db_conn.executemany(
                """
                INSERT INTO steam_owned_games (
                    steam_account_id, app_id, title, normalized_title, source_cache, synced_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        account_id,
                        str(game.get("appid", "")).strip(),
                        str(game.get("name", "")).strip(),
                        normalize_title(game.get("name", "")),
                        str(cache_path),
                        synced_at,
                    )
                    for game in games
                    if str(game.get("appid", "")).strip() and str(game.get("name", "")).strip()
                ],
            )

    def _load_owned_games_cache(self, steamid64: str) -> Tuple[List[dict], str]:
        """Load games from the local cache and return the last update time."""
        cache_path = self._get_owned_cache_path()
        if not cache_path.is_file() or not steamid64:
            return [], ""
        try:
            try:
                os.chmod(cache_path, stat.S_IRUSR | stat.S_IWUSR)
            except OSError as exc:
                self.log(f"[Steam API] Could not restrict cache permissions: {self._sanitize_api_log(str(exc))}")
            payload = json.loads(cache_path.read_text(encoding="utf-8"))
            if str(payload.get("steamid", "")) != str(steamid64):
                return [], ""
            games = payload.get("games", [])
            updated_at = str(payload.get("updated_at", "")).strip()
            if isinstance(games, list):
                self._sync_owned_games_to_db(steamid64, games, updated_at)
                return games, updated_at
        except Exception as exc:
            self.log(f"[Steam API] Warning while reading the local cache: {self._sanitize_api_log(str(exc))}")
        return [], ""

    def _save_owned_games_cache(self, steamid64: str, games: List[dict]) -> str:
        """Save a normalized Steam API response to the local cache."""
        cache_path = self._get_owned_cache_path()
        updated_at = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M")
        payload = {
            "version": 1,
            "steamid": str(steamid64),
            "updated_at": updated_at,
            "games": games,
        }
        write_json_atomically(cache_path, payload)
        os.chmod(cache_path, stat.S_IRUSR | stat.S_IWUSR)
        self._sync_owned_games_to_db(steamid64, games, updated_at)
        return updated_at

    def open_help_about_modal(self) -> None:
        """Open the help and about dialog."""
        win = tk.Toplevel(self.root)
        win.title("Void V — Help & About")
        win.geometry("650x510")
        win.configure(bg=PALETTE["bg_main"])
        win.transient(self.root)

        header = tk.Frame(win, bg=PALETTE["bg_main"], padx=16, pady=12)
        header.pack(fill="x")

        tk.Label(
            header,
            text="Void V — Heroic → Steam Sync",
            bg=PALETTE["bg_main"],
            fg=PALETTE["fg_main"],
            font=("Sans", 13, "bold"),
        ).pack(anchor="w")

        tk.Label(
            header,
            text="Bridging the gap between Heroic and Steam vaults on Linux (MIT License)",
            bg=PALETTE["bg_main"],
            fg=PALETTE["fg_muted"],
            font=("Sans", 9),
        ).pack(anchor="w", pady=(2, 0))

        help_text = (
            "Quick Workflow:\n"
            "1. Select your Steam account and preview pending games before syncing.\n"
            "2. Adjust JUNK_PATTERNS filters and store options as needed.\n"
            "3. Select games and click 'Save / Sync'; Void V backs up shortcuts.vdf before writing it.\n"
            "4. To download artwork for existing games, show already-synced titles, select them, "
            "and click 'Download selected artwork'.\n"
            "5. Close Steam before saving shortcuts.vdf. Use Restore to recover from a backup if needed.\n\n"
            "Full Guide & Terminal Commands:\n"
            "• See USAGE.md in the project root for full setup, .desktop installation, and CLI flags.\n"
            "• Run in terminal: python3 void-v.py --help\n"
            "• Common flags: --dry-run, --quiet-filter, --allow-steam-running, --restore, --user-id <ID>\n\n"
            "Why Steam Web API game count can be lower than the Steam client:\n"
            "• Free-to-Play (F2P) games without recorded playtime are omitted.\n"
            "• Games marked as Private in your library are hidden by the API.\n"
            "• Family Sharing titles belong to another account/library, not your SteamID.\n"
            "• Demos, tools, or client-only entries may differ from GetOwnedGames.\n\n"
            "Local Data Paths:\n"
            "• Steam Web API key: ~/.config/void_v/steam_web_api_config.json (0600)\n"
            "• Local database: cache/void_v.db\n"
            "• Owned games cache: cache/steam_owned_cache.json\n"
            "• Free-to-keep feed cache and status: cache/f2k_feed_cache.json and cache/void_v.db\n\n"
            "About Void V:\n"
            "• Name & Identity: Void V — Heroic → Steam Sync, bridging the void between\n"
            "  Heroic Games Launcher and Steam vaults on Linux.\n"
            "• Stack & Scope: Python + Tkinter desktop tool with shortcuts.vdf management,\n"
            "  SQLite-backed local state, editable JUNK_PATTERNS filters, optional SteamGridDB artwork,\n"
            "  Steam Web API cache, and GamerPower free-to-keep offers.\n"
            "• License: MIT License (see LICENSE in the repository root)."
        )

        txt = tk.Text(
            win,
            wrap="word",
            bg=PALETTE["bg_card"] if "bg_card" in PALETTE else PALETTE["bg_main"],
            fg=PALETTE["fg_main"],
            font=("Sans", 10),
            relief="flat",
            padx=14,
            pady=12,
        )
        txt.insert("1.0", help_text)
        txt.configure(state="disabled")
        txt.pack(fill="both", expand=True, padx=16, pady=(0, 12))

        tk.Button(
            win,
            text="Close",
            command=win.destroy,
            padx=14,
            pady=6,
        ).pack(anchor="e", padx=16, pady=(0, 14))

    def refresh_environment_paths(self) -> None:
        """Rediscover Heroic and Steam directories and update the sync action state."""
        heroic_dirs = discover_heroic_dirs()
        steam_dirs = discover_steam_dirs()

        if not heroic_dirs:
            self._log("[INFO] Heroic directory not found (native ~/.config/heroic or Flatpak).")
        if not steam_dirs:
            self._log("[INFO] Steam directory not found (native ~/.local/share/Steam or Flatpak).")

        # Use the first available directory, or allow switching when multiple are found.
        self.heroic_dir = heroic_dirs[0] if heroic_dirs else None
        self.steam_dir = steam_dirs[0] if steam_dirs else None

        has_both = bool(self.heroic_dir and self.steam_dir)
        if hasattr(self, "sync_btn"):
            self.sync_btn.configure(state="normal" if has_both else "disabled")        

    def _fetch_steam_owned_games_api(self, api_key: str, steamid64: str) -> List[dict]:
        """Query GetOwnedGames and normalize each title's AppID and name."""
        params = urllib.parse.urlencode({
            "key": api_key,
            "steamid": steamid64,
            "include_appinfo": "1",
            "include_played_free_games": "1",
        })
        url = f"https://api.steampowered.com/IPlayerService/GetOwnedGames/v1/?{params}"
        req = urllib.request.Request(url, headers={"User-Agent": "VoidV-HeroicToSteam/1.0"})
        with urllib.request.urlopen(req, timeout=8.0) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        parsed = json.loads(raw)
        response_obj = parsed.get("response", {})
        games_raw = response_obj.get("games", [])
        if not isinstance(games_raw, list):
            return []

        normalized: List[dict] = []
        for item in games_raw:
            if not isinstance(item, dict):
                continue
            appid = item.get("appid")
            name = str(item.get("name", "")).strip()
            if appid is None or not name:
                continue
            normalized.append({
                "appid": str(appid).strip(),
                "name": name,
            })
        return normalized

    def _collect_all_steam_games(self, user_dir: Path) -> List[Tuple[str, str, str, str]]:
        """Return tuples of (game, source_store, appid, details)."""
        rows: List[Tuple[str, str, str, str]] = []
        seen_keys = set()
        installed_appids = set()

        # 1. Shortcuts mirrored from shortcuts.vdf into SQLite at account load.
        for entry in self._get_db_shortcuts(user_dir).values():
            title = str(entry.get("AppName", entry.get("appname", ""))).strip()
            if not title:
                continue
            raw_appid = entry.get("appid", "")
            appid_str = str(int(raw_appid) & 0xFFFFFFFF) if isinstance(raw_appid, int) else str(raw_appid)
            store = self._detect_store_from_shortcut(entry)
            detail = str(entry.get("LaunchOptions", "") or entry.get("Exe", "") or "Steam shortcut").strip()
            key = ("shortcut", appid_str, title.lower())
            if key not in seen_keys:
                seen_keys.add(key)
                rows.append((title, store, appid_str, detail))

        # 2. Native games installed in steamapps directories (appmanifest_*.acf).
        steam_root = user_dir.parent.parent
        steamapps_dirs = [steam_root / "steamapps"]
        lib_vdf = steam_root / "steamapps" / "libraryfolders.vdf"
        if lib_vdf.exists():
            try:
                with open(lib_vdf, "r", encoding="utf-8", errors="replace") as f:
                    parsed = vdf.load(f)
                folders = parsed.get("libraryfolders", {})
                if isinstance(folders, dict):
                    for folder_info in folders.values():
                        if isinstance(folder_info, dict) and folder_info.get("path"):
                            sa = Path(folder_info["path"]) / "steamapps"
                            if sa.is_dir() and sa not in steamapps_dirs:
                                steamapps_dirs.append(sa)
            except Exception:
                pass

        for sa_dir in steamapps_dirs:
            if not sa_dir.is_dir():
                continue
            for manifest in sorted(sa_dir.glob("appmanifest_*.acf")):
                try:
                    with open(manifest, "r", encoding="utf-8", errors="replace") as f:
                        app_data = vdf.load(f)
                    state = app_data.get("AppState", {})
                    title = str(state.get("name", "")).strip()
                    appid_str = str(state.get("appid", "")).strip()
                    if not title or not appid_str:
                        continue
                    installed_appids.add(appid_str)
                    key = ("native", appid_str, title.lower())
                    if key not in seen_keys:
                        seen_keys.add(key)
                        rows.append((title, "Steam", appid_str, str(sa_dir.parent)))
                except Exception:
                    continue

        # 3. Account games mirrored from the secure JSON cache into SQLite.
        steamid64 = self._steamid32_to_steamid64(user_dir.name)
        owned_games = self.db_conn.execute(
            "SELECT app_id, title, synced_at FROM steam_owned_games WHERE steam_account_id = ?",
            (user_dir.name,),
        ).fetchall()
        if not owned_games:
            self._load_owned_games_cache(steamid64)
            owned_games = self.db_conn.execute(
                "SELECT app_id, title, synced_at FROM steam_owned_games WHERE steam_account_id = ?",
                (user_dir.name,),
            ).fetchall()
        updated_at = owned_games[0]["synced_at"] if owned_games else ""
        cache_note = f"Cache API ({updated_at})" if updated_at else "Cache API"
        for item in owned_games:
            appid_str = str(item["app_id"]).strip()
            title = str(item["title"]).strip()
            if not appid_str or not title or appid_str in installed_appids:
                continue
            key = ("uninstalled_steam", appid_str, title.lower())
            if key not in seen_keys:
                seen_keys.add(key)
                rows.append((title, "Steam / Not installed", appid_str, cache_note))

        rows.sort(key=lambda r: r[0].lower())
        return rows

    def _toggle_sgdb_api_key_visibility(self):
        """Show or mask the SteamGridDB API key without changing other fields."""
        visible = self.api_entry.cget("show") == "*"
        self.api_entry.configure(show="" if visible else "*")
        self.api_visibility_btn.configure(text="Hide" if visible else "Show")

    def _toggle_sgdb_api_key_edit(self):
        """Toggle editability of only the SteamGridDB API key field."""
        editing = self.api_entry.cget("state") == "readonly"
        self.api_entry.configure(state="normal" if editing else "readonly")
        self.api_edit_btn.configure(text="Ready" if editing else "Edit")
        self.api_edit_status_lbl.configure(
            text="Edit on" if editing else "Edit disabled",
            fg=PALETTE["on_warning"] if editing else PALETTE["green_hover"],
            bg=PALETTE["attention"] if editing else PALETTE["bg_card"]
        )
    ''
    def on_save_sgdb_settings(self):
        """Save the SteamGridDB API key and artwork options."""
        self._persist_all()
        self.log("[SteamGridDB] Settings and API key saved.")
        messagebox.showinfo("Settings saved", "SteamGridDB settings were saved successfully.")

    def on_test_sgdb_key(self):
        """Test the configured SteamGridDB key and show the result."""
        ok, msg = test_sgdb_api_key(self.sgdb_api_key_var.get())
        self.log(f"[SteamGridDB] {msg}")
        if ok:
            messagebox.showinfo("SteamGridDB", msg)
        else:
            messagebox.showwarning("SteamGridDB", msg)

    def _download_art_list(self, items: List[Tuple[str, int]], user_dir: Path) -> Dict[int, str]:
        """Download artwork for a list of games, several games at a time."""
        api_key = self.sgdb_api_key_var.get().strip()
        if not api_key:
            self.log("[SteamGridDB] Skipped: no API key is configured.")
            return {}
        if requests is None:
            self.log("[SteamGridDB] Skipped: install the 'requests' library (pip install --user requests).")
            return {}

        grid_dir = user_dir / "config" / "grid"
        opts = self._get_sgdb_options()  # read Tk variables on the main thread
        ok_count = 0
        icon_paths: Dict[int, str] = {}

        def fetch(item):
            title, appid = item
            return appid, download_steamgriddb_art_for_game(
                title=title, signed_appid=appid, grid_dir=grid_dir,
                api_key=api_key, art_options=opts,
            )

        with ThreadPoolExecutor(max_workers=4) as pool:
            for appid, (success, saved_files, detail) in pool.map(fetch, items):
                if success:
                    ok_count += 1
                    self.log(f"  [ART] {detail}")
                    for fname in saved_files:
                        if "_icon." in fname:
                            icon_paths[appid] = str(grid_dir / fname)
                            break
                else:
                    self.log(f"  [ART WARNING] {detail}")

        self.log(f"[SteamGridDB] Finished: artwork saved for {ok_count}/{len(items)} game(s) in {grid_dir}.")
        return icon_paths
    
    def download_art_for_existing_steam_games(self, selected_only: bool = False):
        """Download artwork for games already registered in the selected account's shortcuts."""
        user_dir = self._get_current_user_dir()
        if not user_dir:
            messagebox.showerror("Error", "No Steam account is selected.")
            return
        if not self.sgdb_api_key_var.get().strip():
            messagebox.showwarning(
                "API key missing",
                "Enter and save your SteamGridDB API key in the SteamGridDB tab first.",
            )
            return

        shortcuts = self._get_db_shortcuts(user_dir)
        targets: List[Tuple[str, int]] = []
        selected_shortcut_keys = set()

        if selected_only:
            for game in self.already_synced:
                key = f"{game.get('runner', '')}:{game.get('app_name', '')}"
                selected_var = self.game_vars.get(key)
                shortcut_key = game.get("shortcut_key")
                if selected_var and selected_var.get() and shortcut_key is not None:
                    selected_shortcut_keys.add(str(shortcut_key))

        seen_appids = set()
        for shortcut_key, shortcut in shortcuts.items():
            if not isinstance(shortcut, dict):
                continue
            if selected_only and str(shortcut_key) not in selected_shortcut_keys:
                continue

            title = str(shortcut.get("AppName", shortcut.get("appname", ""))).strip()
            appid = shortcut.get("appid")
            if not title or not isinstance(appid, int) or isinstance(appid, bool) or appid in seen_appids:
                continue
            targets.append((title, appid))
            seen_appids.add(appid)

        if not targets:
            if selected_only:
                messagebox.showinfo(
                    "No synced games selected",
                    "Select an already-synced game with a Steam shortcut. Uncheck 'Only show games not already in Steam' to display them.",
                )
            else:
                messagebox.showinfo("Nothing to download", "No Steam shortcuts with a title and AppID were found for the selected account.")
            return

        self.log(f"[SteamGridDB] Downloading artwork for {len(targets)} game(s) already in Steam...")
        icon_paths = self._download_art_list(targets, user_dir)
        self._update_shortcuts_icons(user_dir, icon_paths)
        messagebox.showinfo("SteamGridDB", "Artwork download finished. See the activity log for details.")

    def _update_shortcuts_icons(self, user_dir: Path, icon_paths: Dict[int, str]):
        """Queue downloaded icon paths in SQLite for the next Save / Sync."""
        if not icon_paths:
            return
        if self.refresh_steam_status() and not self.allow_steam_running_var.get():
            self.log("[ICON] Steam is running: icon files were saved, but shortcut changes remain queued.")
            return

        updated = 0
        with self.db_conn:
            for row in self.db_conn.execute(
                "SELECT source_key, app_id, dirty_status, vdf_entry_json FROM steam_shortcuts "
                "WHERE steam_account_id = ? AND dirty_status != 'delete'",
                (user_dir.name,),
            ).fetchall():
                if isinstance(row["app_id"], int) and row["app_id"] in icon_paths:
                    icon_path = icon_paths[row["app_id"]]
                    try:
                        entry = json.loads(row["vdf_entry_json"])
                    except (TypeError, json.JSONDecodeError):
                        entry = {}
                    if not isinstance(entry, dict):
                        entry = {}
                    if entry.get("icon") != icon_path:
                        entry["icon"] = icon_path
                        self.db_conn.execute(
                            """
                            UPDATE steam_shortcuts
                            SET icon_path = ?, vdf_entry_json = ?,
                                dirty_status = CASE WHEN dirty_status = 'clean' THEN 'update' ELSE dirty_status END,
                                updated_at = ?
                            WHERE steam_account_id = ? AND source_key = ?
                            """,
                            (
                                icon_path,
                                json.dumps(entry, ensure_ascii=False),
                                self._utc_now(),
                                user_dir.name,
                                row["source_key"],
                            ),
                        )
                        self.db_conn.execute(
                            """
                            INSERT OR REPLACE INTO sgdb_cache
                                (cache_key, game_title, sgdb_game_id, asset_type, local_path, remote_url, fetched_at)
                            SELECT ?, app_name, '', 'icon', ?, '', ?
                            FROM steam_shortcuts WHERE steam_account_id = ? AND source_key = ?
                            """,
                            (
                                f"{user_dir.name}:{row['app_id']}:icon",
                                icon_path,
                                self._utc_now(),
                                user_dir.name,
                                row["source_key"],
                            ),
                        )
                        updated += 1

        if updated == 0:
            return
        self.log(f"[ICON] Queued {updated} shortcut icon change(s); use Save / Sync to write them.")
        self._update_selected_count()

    def _set_all_junk_filters(self, value: bool):
        """Enable or disable all default and custom filters at once."""
        for var in self.pattern_vars.values():
            var.set(value)
        for idx, var in enumerate(self.custom_pattern_vars):
            var.set(value)
            if idx < len(self.custom_patterns):
                self.custom_patterns[idx]["enabled"] = bool(value)
        self.scan_libraries()

    def _rebuild_custom_patterns_ui(self):
        """Rebuild the controls for custom JUNK_PATTERNS rules."""
        for w in self.custom_patterns_frame.winfo_children():
            w.destroy()
        self.custom_pattern_vars.clear()

        if not self.custom_patterns:
            return

        tk.Label(
            self.custom_patterns_frame,
            text="Custom rules created from pending games:",
            bg=PALETTE["bg_card"],
            fg=PALETTE["fg_muted"],
            font=("Sans", 8, "bold"),
        ).pack(anchor="w", pady=2)

        for item in self.custom_patterns:
            var = tk.BooleanVar(value=bool(item.get("enabled", True)))
            self.custom_pattern_vars.append(var)
            cb = make_checkbox(
                self.custom_patterns_frame,
                text=f"{item.get('label')}",
                variable=var,
                command=self._on_custom_toggle,
                bg=PALETTE["bg_card"],
                fg=PALETTE["purple_hover"],
                font_size=8
            )
            cb.pack(anchor="w")

    def _on_custom_toggle(self):
        """Update the custom rule state and save the related preferences."""
        for idx, var in enumerate(self.custom_pattern_vars):
            if idx < len(self.custom_patterns):
                self.custom_patterns[idx]["enabled"] = bool(var.get())
        self.scan_libraries()

    def on_save_filters(self):
        """Save default filters, custom rules, and SteamGridDB settings."""
        self._persist_all()
        self.log(f"[FILTERS] Saved to {FILTER_CONFIG_PATH.name}")
        messagebox.showinfo("Filters saved", "Your filter settings were saved.")

    def on_reset_filters(self):
        """Restore default filters after confirming removal of custom rules."""
        if not messagebox.askyesno(
            "Reset filters",
            "This removes all custom rules created from pending games and restores the default filters. Continue?",
        ):
            return

        default_map = {label: default_en for label, _pat, default_en, _tip in DEFAULT_JUNK_ITEMS}
        for label, var in self.pattern_vars.items():
            var.set(default_map.get(label, False))

        self.custom_patterns.clear()
        self._rebuild_custom_patterns_ui()
        self._persist_all()
        self.log("[FILTERS] Restored the default filters and removed all custom rules.")
        self.scan_libraries()

    def log(self, message: str):
        """Append a message to the shared activity log."""
        self.log_box.configure(state="normal")
        self.log_box.insert("end", f"{message}\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def _get_active_patterns(self) -> List[Tuple[str, str]]:
        """Return the filter rules currently enabled in the interface."""
        enabled_map = {label: bool(var.get()) for label, var in self.pattern_vars.items()}
        for idx, var in enumerate(self.custom_pattern_vars):
            if idx < len(self.custom_patterns):
                self.custom_patterns[idx]["enabled"] = bool(var.get())
        return get_active_patterns(enabled_map, self.custom_patterns)

    def _set_all_games(self, value: bool):
        """Select or deselect all currently displayed games."""
        for game in self.displayed_games:
            key = f"{game['runner']}:{game['app_name']}"
            var = self.game_vars.get(key)
            if var is None:
                continue
            var.set(value)
            self._set_game_selected(game, value)
        self._update_selected_count()

    def _on_game_selection_changed(self, game: Dict) -> None:
        """Persist a checkbox change before updating the shared selection count."""
        key = f"{game['runner']}:{game['app_name']}"
        selected = self.game_vars[key].get()
        self._set_game_selected(game, selected)
        self._update_selected_count()

    def _has_pending_vdf_changes(self) -> bool:
        account_id = self.selected_user_var.get()
        if not account_id:
            return False
        return self.db_conn.execute(
            """
            SELECT 1 FROM steam_shortcuts
            WHERE steam_account_id = ? AND dirty_status != 'clean'
            LIMIT 1
            """,
            (account_id,),
        ).fetchone() is not None

    def _has_selected_games(self) -> bool:
        return self.db_conn.execute(
            "SELECT 1 FROM discovered_games WHERE is_selected = 1 AND is_junk = 0 LIMIT 1"
        ).fetchone() is not None

    def _update_selected_count(self):
        """Update the selected-game count in the footer."""
        count = sum(1 for var in self.game_vars.values() if var.get())
        self.info_footer.config(text=f"{count} selected of {len(self.displayed_games)} shown")
        set_button_enabled(
            self.download_for_existing_btn,
            bool(self.only_not_in_steam_var.get() == False ) and count > 0,
        )
        if hasattr(self, "sync_btn"):
            set_button_enabled(
                self.sync_btn,
                count > 0 or self._has_selected_games() or self._has_pending_vdf_changes(),
            )

    def refresh_steam_status(self) -> bool:
        """Check for Steam processes and enable or block syncing based on the setting."""
        running = get_running_steam_processes()
        allow_running = bool(self.allow_steam_running_var.get())

        if running:
            if allow_running:
                self.status_badge.config(
                    text="● Steam running (sync allowed)",
                    bg=PALETTE["attention"],
                    fg=PALETTE["on_warning"],
                )
                set_button_enabled(
                    self.sync_btn,
                    bool(sum(var.get() for var in self.game_vars.values()))
                    or self._has_selected_games()
                    or self._has_pending_vdf_changes(),
                )
            else:
                self.status_badge.config(
                    text="● Steam running (sync blocked)",
                    bg=PALETTE["danger"],
                    fg=PALETTE["on_warning"],
                )
                set_button_enabled(self.sync_btn, False)
            return True
        else:
            self.status_badge.config(
                text="● Steam closed (safe to sync)",
                bg=PALETTE["green"],
                fg=PALETTE["on_green"],
            )
            set_button_enabled(
                self.sync_btn,
                bool(sum(var.get() for var in self.game_vars.values()))
                or self._has_selected_games()
                or self._has_pending_vdf_changes(),
            )
            return False

    def _get_current_user_dir(self) -> Optional[Path]:
        """Resolve the Steam directory for the account selected in the interface."""
        uid = self.selected_user_var.get()
        for d in self.user_dirs:
            if d.name == uid:
                return d
        return None

    def scan_libraries(self):
        """Rescan libraries, apply filters, and rebuild the pending-games list."""
        for widget in self.games_frame.winfo_children():
            widget.destroy()
        self.game_vars.clear()
        self.displayed_games.clear()
        self.filtered_games.clear()
        self.already_synced.clear()
        self._update_selected_count()

        user_dir = self._get_current_user_dir()
        if not user_dir:
            self.log("[ERROR] No Steam account was found.")
            return

        active_patterns = self._get_active_patterns()
        self._ensure_shortcuts_loaded(user_dir, active_patterns)
        self._refresh_shortcut_junk_flags(user_dir, active_patterns)
        self.refresh_all_games_tab()
        if not self.heroic_dir:
            self.log("[ERROR] Heroic library folder was not found.")
            return

        games, filtered = collect_heroic_games(self.heroic_dir, active_patterns)
        self.filtered_games = filtered
        saved_selection = self._persist_discovered_games(games, filtered)
        shortcuts = self._get_db_shortcuts(user_dir)

        selected_store = self.store_filter_var.get()
        only_not_in_steam = bool(self.only_not_in_steam_var.get())
        quiet_filter = bool(self.quiet_filter_var.get())

        pending_all: List[Dict] = []
        matched_heroic_titles = set()
        matched_heroic_uris = set()
        matched_shortcut_keys = set()
        index = ShortcutIndex(shortcuts)
        in_steam_keys = set()
        for game in games:
            uri = game["launch_uri"].lower()
            title = game["title"].lower()
            shortcut_key = index.find(title, uri)
            in_steam = shortcut_key is not None
            if in_steam:
                matched_heroic_titles.add(title)
                matched_heroic_uris.add(uri)
                matched_shortcut_keys.add(str(shortcut_key))
                game["shortcut_key"] = str(shortcut_key)
                game["is_steam_shortcut"] = True
                self.already_synced.append({**game, "shortcut_key": str(shortcut_key)})
                in_steam_keys.add(f"{game['runner']}:{game['app_name']}")
            else:
                pending_all.append(game)

            store_ok = selected_store == "All" or game["store"] == selected_store
            if store_ok and (not only_not_in_steam or not in_steam):
                self.displayed_games.append(game)

        if not only_not_in_steam:
            for shortcut_key, shortcut in shortcuts.items():
                if not isinstance(shortcut, dict):
                    continue

                key = str(shortcut_key)
                title = str(shortcut.get("AppName", shortcut.get("appname", ""))).strip()
                launch_options = str(shortcut.get("LaunchOptions", "")).strip()
                launch_options_lower = launch_options.lower()
                if (
                    key in matched_shortcut_keys
                    or (title and title.lower() in matched_heroic_titles)
                    or any(uri and uri in launch_options_lower for uri in matched_heroic_uris)
                ):
                    continue

                display_title = title or f"Untitled Steam shortcut {key}"
                exe = str(shortcut.get("Exe", "")).strip()
                shortcut_game = {
                    "app_name": key,
                    "title": display_title,
                    "runner": "steam-shortcut",
                    "store": "Steam shortcut",
                    "launch_uri": launch_options or exe or f"steam-shortcut://{key}",
                    "shortcut_key": key,
                    "is_steam_shortcut": True,
                }
                self.already_synced.append(shortcut_game)

                store_ok = selected_store in ("All", "Steam shortcut")
                if store_ok:
                    self.displayed_games.append(shortcut_game)

        self.last_pending_candidates = pending_all

        self.summary_label.config(
            text=f"Already in Steam: {len(self.already_synced)} | Pending: {len(pending_all)} | Filtered: {len(filtered)}"
        )

        if not quiet_filter:
            for item in filtered:
                self.log(f"  [FILTERED] {item['title']} ({item['store']}) -> {item['reason']}")

        if not self.displayed_games:
            tk.Label(
                self.games_frame,
                text="No games match the current filters.",
                bg=PALETTE["bg_main"],
                fg=PALETTE["fg_muted"],
                font=("Sans", 10),
                pady=16,
            ).pack(anchor="w", padx=8)
        else:
            for game in self.displayed_games:
                key = f"{game['runner']}:{game['app_name']}"
                in_steam = game.get("is_steam_shortcut", False) or key in in_steam_keys
                if key in saved_selection:
                    selected = bool(saved_selection[key])
                else:
                    selected = not in_steam
                var = tk.BooleanVar(value=selected)
                self.game_vars[key] = var
                self._set_game_selected(game, selected)

                suffix = " (already in Steam)" if in_steam else ""
                cb = make_checkbox(
                    self.games_frame,
                    text=f"{game['title']}  {game['store']}{suffix}",
                    variable=var,
                    command=lambda current=game: self._on_game_selection_changed(current),
                    bg=PALETTE["bg_main"],
                    fg=PALETTE["fg_muted"] if in_steam else PALETTE["fg_main"],
                    font_size=9
                )
                cb.pack(fill="x", padx=6, pady=1)

        self._update_selected_count()
        self.refresh_steam_status()

    def view_pending_dry_run(self):
        """Show pending games without changing shortcuts.vdf."""
        self.scan_libraries()
        user_dir = self._get_current_user_dir()
        uid_str = user_dir.name if user_dir else "?"

        self.log(f"=== [--dry-run] Pending games (Steam ID {uid_str}) ===")
        for game in self.last_pending_candidates:
            self.log(f" PENDING: {game['title']} ({game['store']}) -> {game['launch_uri']}")
        self.log(f"Pending total: {len(self.last_pending_candidates)} | No files were changed.")

        for w in self.junk_list_frame.winfo_children():
            w.destroy()
        self.pending_for_junk_vars.clear()

        if not self.last_pending_candidates:
            tk.Label(
                self.junk_list_frame,
                text="No pending games are available to add as filters.",
                bg=PALETTE["bg_main"],
                fg=PALETTE[""],
                font=("Sans", 9),
                pady=10,
            ).pack(anchor="w", padx=6)
            return

        for game in self.last_pending_candidates:
            key = f"{game['runner']}:{game['app_name']}"
            var = tk.BooleanVar(value=False)
            self.pending_for_junk_vars[key] = var
            cb = make_checkbox(
                self.junk_list_frame,
                text=f"{game['title']} {game['store']}",
                variable=var,
                bg=PALETTE["bg_main"],
                fg=PALETTE["fg_main"],
                font_size=9,
                tooltip=f"Select '{game['title']}' to create a custom JUNK_PATTERNS filter.",
            )
            cb.pack(fill="x", padx=6, pady=1)

    def add_selected_pending_to_junk(self):
        """Promote selected pending titles to custom JUNK_PATTERNS rules."""
        selected = [
            g for g in self.last_pending_candidates
            if self.pending_for_junk_vars.get(f"{g['runner']}:{g['app_name']}", tk.BooleanVar(value=False)).get()
        ]
        if not selected:
            messagebox.showinfo(
                "Nothing selected",
                "Select at least one pending game to add it as a JUNK_PATTERNS filter.",
            )
            return

        existing_pats = {str(p.get("pattern", "")).lower() for p in self.custom_patterns}
        added = 0

        for game in selected:
            title = game["title"]
            escaped = re.escape(title.strip().lower())
            pattern = rf"\b{escaped}\b" if re.match(r"^[a-z0-9\s\-]+$", title.strip().lower()) else escaped
            if pattern.lower() not in existing_pats:
                self.custom_patterns.append({
                    "label": title,
                    "pattern": pattern,
                    "enabled": True,
                })
                existing_pats.add(pattern.lower())
                added += 1
                self.log(f"[JUNK_PATTERNS] Added '{title}' -> {pattern}")

        if added > 0:
            self._rebuild_custom_patterns_ui()
            self._persist_all()
            self.view_pending_dry_run()
        else:
            self.log("[JUNK_PATTERNS] All selected games already have custom rules.")

    def restore_library(self):
        """Restore shortcuts.vdf from the most suitable available backup."""
        steam_running = self.refresh_steam_status()
        if steam_running and not self.allow_steam_running_var.get():
            messagebox.showwarning(
                "Steam is running",
                "Fully exit Steam before restoring the library, or enable '--allow-steam-running' and proceed with caution.",
            )
            return

        user_dir = self._get_current_user_dir()
        if not user_dir:
            messagebox.showerror("Error", "No Steam account is selected.")
            return

        config_dir = user_dir / "config"
        shortcuts_path = config_dir / "shortcuts.vdf"
        bak_path = config_dir / "shortcuts.vdf.bak"

        if not bak_path.exists():
            backups = sorted(config_dir.glob("shortcuts.vdf.*.bak"), reverse=True)
            if backups:
                bak_path = backups[0]
            else:
                messagebox.showerror(
                    "Backup not found",
                    f"No shortcuts.vdf backup was found in:\n{config_dir}",
                )
                return

        if not messagebox.askyesno(
            "Restore Steam library",
            f"Restore shortcuts.vdf from:\n{bak_path.name}\n\nFor Steam account: {user_dir.name}?",
        ):
            return

        try:
            shutil.copy2(bak_path, shortcuts_path)
            self.log(f"[RESTORED] {bak_path.name} -> {shortcuts_path}")
            messagebox.showinfo("Restore complete", "The Steam library (shortcuts.vdf) was restored successfully.")
            self._loaded_shortcuts_accounts.discard(user_dir.name)
            self.scan_libraries()
        except Exception as e:
            self.log(f"[ERROR] Could not restore the Steam library: {e}")
            messagebox.showerror("Restore failed", str(e))

    def _write_pending_shortcuts(self, user_dir: Path) -> bool:
        """Write only dirty database records to shortcuts.vdf, then mark them clean."""
        account_id = user_dir.name
        dirty_rows = self.db_conn.execute(
            """
            SELECT source_key, dirty_status FROM steam_shortcuts
            WHERE steam_account_id = ? AND dirty_status != 'clean'
            """,
            (account_id,),
        ).fetchall()
        if not dirty_rows:
            return True

        config_dir = user_dir / "config"
        config_dir.mkdir(parents=True, exist_ok=True)
        shortcuts_path = config_dir / "shortcuts.vdf"
        shortcuts = self._get_db_shortcuts(user_dir)
        data = {"shortcuts": shortcuts}

        try:
            if shortcuts_path.is_file():
                shutil.copy2(shortcuts_path, config_dir / "shortcuts.vdf.bak")
                self.log("[BACKUP] Saved as shortcuts.vdf.bak")

            buffer = io.BytesIO()
            vdf.binary_dump(data, buffer)
            fd, tmp_name = tempfile.mkstemp(dir=str(config_dir), prefix=".shortcuts_", suffix=".tmp")
            try:
                with os.fdopen(fd, "wb") as tmp_file:
                    tmp_file.write(buffer.getvalue())
                    tmp_file.flush()
                    os.fsync(tmp_file.fileno())
                os.replace(tmp_name, shortcuts_path)
            except Exception:
                if os.path.exists(tmp_name):
                    os.remove(tmp_name)
                raise
        except Exception as exc:
            self.log(f"[ERROR] Could not write shortcuts.vdf: {exc}")
            messagebox.showerror("Save failed", str(exc))
            return False

        new_mtime = shortcuts_path.stat().st_mtime
        with self.db_conn:
            self.db_conn.execute(
                """
                UPDATE steam_shortcuts
                SET dirty_status = 'clean', is_selected = 0, vdf_mtime_seen = ?, updated_at = ?
                WHERE steam_account_id = ? AND dirty_status IN ('clean', 'insert', 'update')
                """,
                (new_mtime, self._utc_now(), account_id),
            )
            self.db_conn.execute(
                "DELETE FROM steam_shortcuts WHERE steam_account_id = ? AND dirty_status = 'delete'",
                (account_id,),
            )
            self.db_conn.execute(
                "UPDATE discovered_games SET is_selected = 0 WHERE is_selected = 1"
            )
            self._database_log(
                "info",
                "shortcuts",
                f"Saved {len(dirty_rows)} dirty shortcut record(s) for Steam account {account_id}.",
            )
        return True

    def sync_selected(self, close_after: bool = False) -> bool:
        """Stage selected games in SQLite and commit pending VDF changes on demand."""
        steam_running = self.refresh_steam_status()
        if steam_running and not self.allow_steam_running_var.get():
            messagebox.showwarning(
                "Steam is running",
                "Fully exit Steam before saving shortcuts.vdf, or enable '--allow-steam-running' and proceed with caution.",
            )
            return False

        if steam_running and self.allow_steam_running_var.get():
            if not messagebox.askyesno(
                "Steam is still running",
                "The '--allow-steam-running' option is enabled.\n"
                "Changes to shortcuts.vdf may conflict with Steam or be overwritten when Steam exits.\n"
                "Continue anyway?",
            ):
                return False

        user_dir = self._get_current_user_dir()
        if not user_dir:
            return False

        selected_games = [
            {
                "runner": row["game_uid"].split(":", 1)[0],
                "app_name": row["game_uid"].split(":", 1)[1],
                "title": row["title"],
                "store": row["store"],
                "launch_uri": row["launch_uri"],
            }
            for row in self.db_conn.execute(
                """
                SELECT game_uid, title, store, launch_uri
                FROM discovered_games WHERE is_selected = 1 AND is_junk = 0
                """
            )
        ]

        shortcuts = self._get_db_shortcuts(user_dir)
        existing_titles = {
            str(entry.get("AppName", entry.get("appname", ""))).strip().casefold()
            for entry in shortcuts.values()
        }
        existing_uris = {
            str(entry.get("LaunchOptions", "")).strip().casefold()
            for entry in shortcuts.values()
        }
        numeric_keys = [int(key) for key in shortcuts if str(key).isdigit()]
        next_vdf_key = max(numeric_keys, default=-1) + 1
        start_dir = f'"{Path.home()}"'
        exe_cmd = "xdg-open"
        added_items: List[Tuple[str, int]] = []
        now = self._utc_now()
        with self.db_conn:
            for game in selected_games:
                title = game["title"]
                uri = game["launch_uri"]
                title_key = title.casefold()
                uri_key = uri.casefold()
                if title_key in existing_titles or uri_key in existing_uris:
                    self.db_conn.execute(
                        "UPDATE discovered_games SET is_selected = 0 WHERE game_uid = ?",
                        (f"{game['runner']}:{game['app_name']}",),
                    )
                    continue

                appid = generate_steam_appid(exe_cmd, title)
                entry = {
                    "appid": appid,
                    "AppName": title,
                    "Exe": f'"{exe_cmd}"',
                    "StartDir": start_dir,
                    "icon": "",
                    "ShortcutPath": "",
                    "LaunchOptions": uri,
                    "IsHidden": 0,
                    "AllowDesktopConfig": 1,
                    "AllowOverlay": 1,
                    "OpenVR": 0,
                    "Devkit": 0,
                    "DevkitGameID": "",
                    "DevkitOverrideAppID": 0,
                    "LastPlayTime": 0,
                    "FlatpakAppID": "",
                    "tags": {"0": "Heroic", "1": game["store"]},
                }
                source_key = f"pending:{game['runner']}:{game['app_name']}"
                self.db_conn.execute(
                    """
                    INSERT INTO steam_shortcuts (
                        steam_account_id, app_id, app_name, source_store, source_key,
                        exe_path, start_dir, launch_options, icon_path, shortcut_path,
                        tags_json, is_selected, is_junk_filtered, dirty_status,
                        vdf_mtime_seen, updated_at, vdf_key, vdf_entry_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, 1, 0, 'insert', NULL, ?, ?, ?)
                    ON CONFLICT (steam_account_id, source_key) DO UPDATE SET
                        app_id = excluded.app_id,
                        app_name = excluded.app_name,
                        source_store = excluded.source_store,
                        exe_path = excluded.exe_path,
                        start_dir = excluded.start_dir,
                        launch_options = excluded.launch_options,
                        tags_json = excluded.tags_json,
                        is_selected = 1,
                        dirty_status = CASE
                            WHEN steam_shortcuts.dirty_status = 'clean' THEN 'update'
                            ELSE steam_shortcuts.dirty_status
                        END,
                        updated_at = excluded.updated_at,
                        vdf_key = excluded.vdf_key,
                        vdf_entry_json = excluded.vdf_entry_json
                    """,
                    (
                        user_dir.name,
                        appid,
                        title,
                        game["store"],
                        source_key,
                        entry["Exe"],
                        entry["StartDir"],
                        uri,
                        entry["icon"],
                        json.dumps(["Heroic", game["store"]], ensure_ascii=False),
                        now,
                        str(next_vdf_key),
                        json.dumps(entry, ensure_ascii=False),
                    ),
                )
                next_vdf_key += 1
                existing_titles.add(title_key)
                existing_uris.add(uri_key)
                added_items.append((title, appid))
                self.db_conn.execute(
                    "UPDATE discovered_games SET is_selected = 0 WHERE game_uid = ?",
                    (f"{game['runner']}:{game['app_name']}",),
                )

        if not added_items and not self._has_pending_vdf_changes():
            if close_after:
                self._close_application()
                return True
            if selected_games:
                messagebox.showinfo(
                    "Nothing to sync",
                    "All selected games are already in Steam; no shortcut changes were needed.",
                )
            else:
                messagebox.showinfo("Nothing to sync", "Select pending games or make shortcut changes before saving.")
            return False

        if added_items:
            self.log(f"[SYNC] Queued {len(added_items)} new game(s) in SQLite.")
            if self.sgdb_auto_download_var.get():
                self.log("[SteamGridDB] Downloading artwork for the newly selected games...")
                icon_paths = self._download_art_list(added_items, user_dir)
                self._update_shortcuts_icons(user_dir, icon_paths)

        if not self._write_pending_shortcuts(user_dir):
            return False

        if added_items:
            self.log(f"[SUCCESS] Added {len(added_items)} game(s) to Steam account {user_dir.name}.")
        else:
            self.log(f"[SUCCESS] Saved pending shortcut changes for Steam account {user_dir.name}.")

        if close_after:
            self._close_application()
            return True
        messagebox.showinfo(
            "Sync complete",
            f"Saved {len(added_items)} new game(s) and pending shortcut changes to Steam.",
        )
        self.scan_libraries()
        return True

    def _on_close(self) -> None:
        """Require an explicit save before closing with pending selections or VDF changes."""
        if self._has_selected_games() or self._has_pending_vdf_changes():
            if not messagebox.askyesno(
                "Save / Sync before closing",
                "There are selected games or unsaved shortcut changes. Save / Sync them now?\n\n"
                "Choose No to keep the application open and review the changes.",
            ):
                return
            self.sync_selected(close_after=True)
            return
        if messagebox.askyesno("Close Void V", "Close the application?"):
            self._close_application()

    def _close_application(self) -> None:
        self.db_conn.close()
        self.root.destroy()

def parse_cli_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    """Parse command-line arguments and register the available examples."""
    parser = argparse.ArgumentParser(
        prog="void-v.py",
        description="Void V — Heroic to Steam Sync (GUI and CLI)",
        epilog=(
            "Examples:\n"
            "  python3 void-v.py\n"
            "  python3 void-v.py --dry-run\n"
            "  python3 void-v.py --dry-run --quiet-filter\n"
            "  python3 void-v.py --allow-steam-running\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview pending games without changing shortcuts.vdf.",
    )
    parser.add_argument(
        "--quiet-filter",
        action="store_true",
        help="Hide [FILTERED] log entries while scanning or previewing.",
    )
    parser.add_argument(
        "--allow-steam-running",
        action="store_true",
        help="Allow changes while Steam is running (use with caution).",
    )
    parser.add_argument(
        "--restore",
        action="store_true",
        help="Restore shortcuts.vdf from its .bak backup.",
    )
    parser.add_argument(
        "--user-id",
        type=str,
        default=None,
        help="Preselect a Steam User ID.",
    )
    return parser.parse_args(argv)


def main():
    """Initialize the Tkinter interface and apply startup flags after building the window."""
    args = parse_cli_args()
    root = tk.Tk()
    app = heroicToSteamApp(root, user_id=args.user_id)

    # Apply startup flags passed from the terminal.
    if args.quiet_filter:
        app.quiet_filter_var.set(True)
    if args.allow_steam_running:
        app.allow_steam_running_var.set(True)
        app.refresh_steam_status()

    if args.restore:
        root.after(150, app.restore_library)
    elif args.dry_run:
        root.after(150, app.view_pending_dry_run)

    root.mainloop()


if __name__ == "__main__":
    main()
