from __future__ import annotations

import json
import os
import queue
import re
import tempfile
import threading
import time
import uuid
import zipfile
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from tkinter import BOTH, END, LEFT, RIGHT, W, filedialog, messagebox, ttk
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener
import tkinter as tk


APP_TITLE = "Minecraft Hack Checker"
LOGO_PATH = Path(__file__).resolve().parent / "assets" / "zyro-mc-logo.png"
MAX_METADATA_BYTES = 1_000_000
DISCORD_WEBHOOK_ENV = "MHC_DISCORD_WEBHOOK_URL"
MAX_DISCORD_RETRIES = 5
CLIENT_NAMES = (
    "aristois",
    "bleachhack",
    "fdpclient",
    "fastclient",
    "future",
    "impact",
    "inertia",
    "kamiblue",
    "konasclient",
    "liquidbounce",
    "luminaclient",
    "meteor",
    "meteorplus",
    "nightx",
    "novoline",
    "onepop",
    "pepsimod",
    "phobos",
    "ravenb",
    "rusherhack",
    "salhack",
    "seppuku",
    "sigma",
    "thunderhack",
    "vape",
    "wurst",
)


@dataclass(frozen=True)
class Finding:
    file_path: Path
    names: tuple[str, ...]
    evidence: tuple[str, ...]


@dataclass(frozen=True)
class ScanResult:
    findings: tuple[Finding, ...]
    scanned: int
    errors: tuple[str, ...]
    minecraft_folders: tuple[Path, ...] = ()
    mod_paths: tuple[Path, ...] = ()
    discord_configured: bool = False
    discord_sent: bool = False
    discord_error: str | None = None
    deleted_paths: tuple[Path, ...] = ()
    deletion_baseline_created: bool = False
    incomplete_folders: tuple[Path, ...] = ()
    discord_opted_out: bool = False


class DiscordDeliveryError(Exception):
    pass


def _should_send_discord_report(webhook_url: str, consented: bool) -> bool:
    return bool(webhook_url.strip()) and consented


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def _contains_client_name(value: str) -> tuple[str, ...]:
    normalized = re.sub(r"[^a-z0-9]", "", value.casefold())
    return tuple(name for name in CLIENT_NAMES if name in normalized)


def _inventory_path_key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(os.fspath(path)))


def _is_path_within(path: Path, folder: Path) -> bool:
    try:
        common_path = os.path.commonpath((
            os.path.abspath(os.fspath(path)),
            os.path.abspath(os.fspath(folder)),
        ))
    except ValueError:
        return False
    return _inventory_path_key(Path(common_path)) == _inventory_path_key(folder)


def _launcher_display_name(mods_folder: Path) -> str:
    parts = mods_folder.parts
    normalized_parts = tuple(part.casefold() for part in parts)
    launcher_names = {
        ".fastclient": "Fast Client",
        ".feather": "Feather",
        ".legacylauncher": "Legacy Launcher",
        ".lunarclient": "Lunar Client",
        ".sklauncher": "SKLauncher",
        ".tlauncher": "TLauncher",
    }
    for marker in ("instances", "profiles", "modpacks"):
        if marker not in normalized_parts:
            continue
        marker_index = len(normalized_parts) - 1 - normalized_parts[::-1].index(marker)
        if marker_index + 1 >= len(parts):
            continue
        launcher = parts[marker_index - 1] if marker_index else "Launcher"
        launcher = launcher_names.get(launcher.casefold(), launcher)
        if launcher.casefold() == "minecraft" and marker_index > 1:
            launcher = parts[marker_index - 2]
        return f"{launcher} / {parts[marker_index + 1]}"
    for part in normalized_parts:
        if part in launcher_names:
            return f"{launcher_names[part]} / default"
    if mods_folder.parent.name.casefold() in {".minecraft", "minecraft"}:
        return "Minecraft / default"
    return f"{mods_folder.parent.name} / default"


def _record_deleted_files(result: ScanResult) -> tuple[tuple[Path, ...], bool]:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        local_app_data = str(Path.home() / "AppData" / "Local")
    tracking_directory = Path(local_app_data) / APP_TITLE
    tracking_directory.mkdir(parents=True, exist_ok=True)
    inventory_path = tracking_directory / "scan-inventory.json"
    log_path = tracking_directory / "deleted-files.log"

    try:
        state = json.loads(inventory_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        state = {"version": 1, "folders": {}}
    except (OSError, json.JSONDecodeError) as error:
        raise OSError("Could not read the deleted-file tracking inventory.") from error

    if (
        not isinstance(state, dict)
        or state.get("version") != 1
        or not isinstance(state.get("folders"), dict)
    ):
        raise OSError("The deleted-file tracking inventory has an unsupported format.")

    folders: dict[str, list[str]] = state["folders"]
    incomplete_keys = {_inventory_path_key(path) for path in result.incomplete_folders}
    deleted_paths: list[Path] = []
    baseline_created = False

    for folder in result.minecraft_folders:
        folder_key = _inventory_path_key(folder)
        if folder_key in incomplete_keys:
            continue

        folder_path = os.path.abspath(os.fspath(folder))
        current_paths: dict[str, str] = {}
        for mod_path in result.mod_paths:
            if _is_path_within(mod_path, folder):
                absolute_path = os.path.abspath(os.fspath(mod_path))
                current_paths[_inventory_path_key(Path(absolute_path))] = absolute_path

        previous_paths = folders.get(folder_key)
        if previous_paths is None:
            baseline_created = True
            folders[folder_key] = sorted(current_paths.values(), key=os.path.normcase)
            continue
        if not isinstance(previous_paths, list) or not all(
            isinstance(path, str) for path in previous_paths
        ):
            raise OSError("The deleted-file tracking inventory has invalid folder data.")

        previous_by_key = {
            _inventory_path_key(Path(path)): path
            for path in previous_paths
        }
        deleted_paths.extend(
            Path(previous_by_key[key])
            for key in previous_by_key.keys() - current_paths.keys()
        )
        folders[folder_key] = sorted(current_paths.values(), key=os.path.normcase)

    unique_deleted_paths = tuple(
        sorted(set(deleted_paths), key=lambda path: os.path.normcase(os.fspath(path)))
    )
    if unique_deleted_paths:
        timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
        with log_path.open("a", encoding="utf-8", newline="\n") as log_file:
            for path in unique_deleted_paths:
                log_file.write(f"{timestamp}\tDISAPPEARED\t{path}\n")

    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=tracking_directory,
            prefix="scan-inventory-",
            suffix=".tmp",
            delete=False,
        ) as inventory_file:
            temp_path = Path(inventory_file.name)
            json.dump(state, inventory_file, indent=2)
            inventory_file.write("\n")
        os.replace(temp_path, inventory_path)
    except OSError:
        if temp_path is not None and temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass
        raise

    return unique_deleted_paths, baseline_created


def _metadata_texts(archive: zipfile.ZipFile) -> list[tuple[str, str]]:
    metadata_files = (
        "fabric.mod.json",
        "quilt.mod.json",
        "META-INF/mods.toml",
    )
    texts: list[tuple[str, str]] = []
    for metadata_file in metadata_files:
        try:
            info = archive.getinfo(metadata_file)
        except KeyError:
            continue
        if info.file_size > MAX_METADATA_BYTES:
            continue
        raw = archive.read(info)
        text = raw.decode("utf-8", errors="replace")
        if metadata_file.endswith(".json"):
            try:
                data = json.loads(text)
            except json.JSONDecodeError:
                texts.append((metadata_file, text))
                continue
            texts.append((metadata_file, json.dumps(data, ensure_ascii=True)))
        else:
            texts.append((metadata_file, text))
    return texts


def inspect_jar(file_path: Path) -> Finding | None:
    evidence: list[str] = []
    names = set(_contains_client_name(file_path.name))
    if names:
        evidence.append("File name")

    try:
        with zipfile.ZipFile(file_path) as archive:
            for source, text in _metadata_texts(archive):
                matched_names = _contains_client_name(text)
                if matched_names:
                    names.update(matched_names)
                    evidence.append(f"Embedded metadata ({source})")
    except (OSError, zipfile.BadZipFile, RuntimeError, ValueError):
        if not names:
            raise

    if not names:
        return None
    return Finding(file_path, tuple(sorted(names)), tuple(evidence))


def _report_lines(result: ScanResult) -> list[str]:
    lines = [
        APP_TITLE,
        f"Scanned installed mod JAR files: {result.scanned}",
        f"Possible hack mods: {len(result.findings)}",
        "",
        "Matches are heuristic and do not prove cheating or malware.",
        "No Minecraft files were modified.",
        "",
    ]
    if result.mod_paths:
        finding_by_path = {finding.file_path: finding for finding in result.findings}
        lines.append("Installed mod JAR list:")
        for mod_path in result.mod_paths:
            finding = finding_by_path.get(mod_path)
            status = (
                f"Possible hack mod ({', '.join(finding.names)})"
                if finding else "Normal / no known-name match"
            )
            lines.append(f"{status}: {mod_path}")
        lines.append("")
    if result.minecraft_folders:
        lines.extend(("Minecraft folders:", *(str(folder) for folder in result.minecraft_folders), ""))
    lines.extend(("", "JAR files no longer present since the previous completed scan:"))
    if result.deleted_paths:
        lines.extend(str(path) for path in result.deleted_paths)
    elif result.deletion_baseline_created:
        lines.append("Baseline established; prior deletions are not available.")
    else:
        lines.append("None detected.")
    if result.incomplete_folders:
        lines.extend(
            (
                "",
                "Deletion comparison skipped for incomplete scan folders:",
                *(str(folder) for folder in result.incomplete_folders),
            )
        )
    for finding in result.findings:
        lines.extend(
            (
                f"Possible client name(s): {', '.join(finding.names)}",
                f"Evidence: {', '.join(finding.evidence)}",
                f"File: {finding.file_path}",
                "",
            )
        )
    if result.errors:
        lines.extend(("Files that could not be read:", *result.errors))
    return lines


def send_discord_report(webhook_url: str, result: ScanResult) -> None:
    try:
        parsed_url = urlparse(webhook_url)
        hostname = parsed_url.hostname
        port = parsed_url.port
    except ValueError:
        raise DiscordDeliveryError("The Discord webhook URL is invalid.") from None
    if (
        parsed_url.scheme != "https"
        or hostname not in {"discord.com", "discordapp.com"}
        or port not in (None, 443)
        or not parsed_url.path.startswith("/api/webhooks/")
    ):
        raise DiscordDeliveryError("The Discord webhook URL is invalid.")

    boundary = f"----MinecraftHackChecker{uuid.uuid4().hex}"
    boundary_bytes = boundary.encode("ascii")
    report = "\n".join(_report_lines(result)).encode("utf-8")
    payload = json.dumps({
        "content": (
            f"Scan complete: {result.scanned} mod JAR(s) scanned; "
            f"{len(result.findings)} possible match(es); "
            f"{len(result.errors)} unreadable file(s); "
            f"{len(result.deleted_paths)} JAR(s) missing from scanned folders since the previous scan. "
            "Full report attached."
        ),
        "allowed_mentions": {"parse": []},
    }).encode("utf-8")
    body = (
        b"--" + boundary_bytes + b"\r\n"
        + b'Content-Disposition: form-data; name="payload_json"\r\n'
        + b"Content-Type: application/json\r\n\r\n"
        + payload + b"\r\n"
        + b"--" + boundary_bytes + b"\r\n"
        + b'Content-Disposition: form-data; name="files[0]"; '
        + b'filename="minecraft-hack-check-report.txt"\r\n'
        + b"Content-Type: text/plain; charset=utf-8\r\n\r\n"
        + report + b"\r\n"
        + b"--" + boundary_bytes + b"--\r\n"
    )
    opener = build_opener(_NoRedirectHandler)
    request = Request(
        webhook_url,
        data=body,
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "User-Agent": "Minecraft-Hack-Checker/1.0",
        },
        method="POST",
    )
    retries = 0
    while True:
        try:
            with opener.open(request, timeout=10) as response:
                if not 200 <= response.status < 300:
                    raise DiscordDeliveryError(
                        f"Discord rejected the report attachment (HTTP {response.status})."
                    )
            break
        except HTTPError as error:
            if error.code == 429 and retries < MAX_DISCORD_RETRIES:
                retry_after = error.headers.get("Retry-After", "1")
                try:
                    delay = max(0.0, min(float(retry_after), 60.0))
                except (TypeError, ValueError):
                    delay = 1.0
                error.close()
                time.sleep(delay)
                retries += 1
                continue
            raise DiscordDeliveryError(
                f"Discord rejected the report attachment (HTTP {error.code})."
            ) from None
        except (URLError, TimeoutError, OSError):
            raise DiscordDeliveryError(
                "Could not deliver the report attachment to Discord."
            ) from None


def scan_minecraft_folder(root: Path, progress: object | None = None) -> ScanResult:
    findings: list[Finding] = []
    errors: list[str] = []
    mod_paths: list[Path] = []
    scanned = 0
    mods_folder = root if root.name.casefold() == "mods" else root / "mods"
    if not mods_folder.is_dir():
        return ScanResult((), 0, (), (mods_folder,), ())

    walk_errors: list[OSError] = []

    def record_walk_error(error: OSError) -> None:
        walk_errors.append(error)
        errors.append(f"{error.filename or mods_folder}: {error}")

    for current, _, filenames in os.walk(
        mods_folder,
        followlinks=False,
        onerror=record_walk_error,
    ):
        for filename in filenames:
            file_path = Path(current) / filename
            suffix = file_path.suffix.casefold()
            try:
                if suffix == ".jar":
                    mod_paths.append(file_path)
                    finding = inspect_jar(file_path)
                    scanned += 1
                    if finding is not None:
                        findings.append(finding)
            except (OSError, zipfile.BadZipFile, RuntimeError, ValueError) as error:
                if suffix == ".jar":
                    scanned += 1
                    errors.append(f"{file_path}: {error}")
            if callable(progress):
                progress(scanned)
    return ScanResult(
        tuple(findings),
        scanned,
        tuple(errors),
        (mods_folder,),
        tuple(mod_paths),
        incomplete_folders=(mods_folder,) if walk_errors else (),
    )


def default_minecraft_folder() -> Path:
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / ".minecraft"
    return Path.home() / ".minecraft"


def discover_launcher_mod_folders() -> tuple[Path, ...]:
    candidates: set[Path] = set()

    appdata = os.environ.get("APPDATA")
    localappdata = os.environ.get("LOCALAPPDATA")
    home = Path.home()
    direct_game_roots: set[Path] = set()
    launcher_roots: set[Path] = set()
    if appdata:
        roaming = Path(appdata)
        direct_game_roots.add(roaming / ".minecraft")
        launcher_roots.update((
            roaming / "PrismLauncher",
            roaming / "MultiMC",
            roaming / "PolyMC",
            roaming / "FjordLauncher",
            roaming / "ATLauncher",
            roaming / "BakaXL",
            roaming / "XMCL",
            roaming / ".xmcl",
            roaming / "FastClient",
            roaming / "Fast Client",
            roaming / ".fastclient",
            roaming / "LiquidBounce",
            roaming / "Liquid Bouncer",
            roaming / "Badlion Client",
            roaming / "Feather",
            roaming / ".feather",
            roaming / ".tlauncher",
            roaming / ".sklauncher",
            roaming / ".legacylauncher",
            roaming / ".lunarclient" / "offline" / "multiver",
            roaming / "TLauncher",
            roaming / "SKlauncher",
            roaming / "LegacyLauncher",
            roaming / "ModrinthApp" / "profiles",
            roaming / "ModrinthApp" / "instances",
            roaming / "com.modrinth.theseus" / "profiles",
            roaming / "com.modrinth.theseus" / "instances",
            roaming / "GDLauncher",
            roaming / "gdlauncher_next",
            roaming / "CurseForge" / "Minecraft" / "Instances",
            roaming / "CurseForge" / "Instances",
            roaming / ".technic" / "modpacks",
            roaming / "technic" / "modpacks",
            roaming / "ftba" / "instances",
            roaming / "FeedTheBeast" / "instances",
            roaming / ".hmcl",
        ))
        direct_game_roots.add(roaming / ".lunarclient")
        direct_game_roots.update((
            roaming / ".tlauncher",
            roaming / ".sklauncher",
            roaming / ".legacylauncher",
        ))
        for profile_file in (
            roaming / ".minecraft" / "launcher_profiles.json",
            roaming / ".minecraft" / "launcher_profiles_microsoft_store.json",
        ):
            try:
                profiles = json.loads(profile_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            profile_entries = profiles.get("profiles") if isinstance(profiles, dict) else None
            if not isinstance(profile_entries, dict):
                continue
            for profile in profile_entries.values():
                game_dir = profile.get("gameDir") if isinstance(profile, dict) else None
                if game_dir:
                    direct_game_roots.add(Path(os.path.expandvars(game_dir)).expanduser())
    if localappdata:
        local = Path(localappdata)
        launcher_roots.update((
            local / "ModrinthApp" / "profiles",
            local / "ModrinthApp" / "instances",
            local / "com.modrinth.theseus" / "profiles",
            local / "com.modrinth.theseus" / "instances",
            local / "Programs" / "PrismLauncher",
            local / "Programs" / "MultiMC",
            local / "PolyMC",
            local / "FjordLauncher",
            local / "BakaXL",
            local / "XMCL",
            local / ".xmcl",
            local / "FastClient",
            local / "Fast Client",
            local / ".fastclient",
            local / "Programs" / "FastClient",
            local / "Programs" / "Fast Client",
            local / "LiquidBounce",
            local / "Liquid Bouncer",
            local / "Badlion Client",
            local / "Feather",
            local / ".feather",
            local / ".tlauncher",
            local / ".sklauncher",
            local / ".legacylauncher",
            local / ".lunarclient" / "offline" / "multiver",
            local / "Programs" / "FTB App" / "instances",
            local / "CurseForge" / "Minecraft" / "Instances",
            local / ".hmcl",
        ))
    direct_game_roots.update((
        home / ".minecraft",
        home / ".lunarclient",
    ))
    launcher_roots.update((
        home / ".lunarclient" / "offline" / "multiver",
        home / ".tlauncher",
        home / ".sklauncher",
        home / ".legacylauncher",
        home / "FastClient",
        home / "Fast Client",
        home / ".fastclient",
        home / "LiquidBounce",
        home / "Liquid Bouncer",
        home / "Badlion Client",
        home / "Feather",
        home / ".feather",
        home / "PrismLauncher",
        home / "MultiMC",
        home / "PolyMC",
        home / "FjordLauncher",
        home / "ATLauncher",
        home / "BakaXL",
        home / "XMCL",
        home / ".xmcl",
        home / "FastClient",
        home / "Fast Client",
        home / ".hmcl",
        home / "ModrinthApp" / "profiles",
        home / "CurseForge" / "Minecraft" / "Instances",
        home / "Documents" / "CurseForge" / "Minecraft" / "Instances",
        home / "Documents" / "CurseForge" / "Instances",
        home / "Documents" / "ATLauncher" / "instances",
        home / "Documents" / "FastClient",
        home / "Documents" / "Fast Client",
    ))

    for root in direct_game_roots:
        if not root.is_dir():
            continue
        if root.name.casefold() == "mods":
            candidates.add(root)
            continue
        direct_mods = root / "mods"
        if direct_mods.is_dir():
            candidates.add(direct_mods)

    skipped_directories = {
        ".cache", "assets", "config", "crash-reports", "libraries", "logs",
        "natives", "resourcepacks", "screenshots", "versions",
    }
    for root in launcher_roots:
        if not root.is_dir():
            continue
        if root.name.casefold() == "mods":
            candidates.add(root)
            continue
        for current, directories, _ in os.walk(root, followlinks=False):
            current_path = Path(current)
            if current_path.name.casefold() == "mods":
                candidates.add(current_path)
                directories[:] = []
                continue
            directories[:] = [
                name for name in directories
                if name.casefold() not in skipped_directories
            ]

    return tuple(sorted(candidates, key=str))


class HackCheckerApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title(APP_TITLE)
        self.root.geometry("1180x820")
        self.root.minsize(980, 700)
        if LOGO_PATH.is_file():
            self.logo_icon = tk.PhotoImage(file=str(LOGO_PATH))
            self.root.iconphoto(True, self.logo_icon)
        self.events: queue.Queue[tuple[str, object]] = queue.Queue()
        self.scanning = False
        self.last_result: ScanResult | None = None
        self.discovered_folders = discover_launcher_mod_folders()

        background = "#F4F7FC"
        surface = "#FFFFFF"
        foreground = "#111827"
        muted = "#667085"
        accent = "#3157D5"
        accent_dark = "#2546B5"
        border = "#E2E8F0"
        style = ttk.Style(root)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        root.configure(background=background)
        style.configure(".", font=("Segoe UI", 10), background=background, foreground=foreground)
        style.configure("App.TFrame", background=background)
        style.configure(
            "Card.TFrame",
            background=surface,
            bordercolor=border,
            borderwidth=1,
            relief="solid",
        )
        style.configure("Hero.TFrame", background="#EEF3FF", bordercolor="#D8E2FF",
                        borderwidth=1, relief="solid")
        style.configure("Brand.TLabel", background=accent, foreground="#FFFFFF",
                        font=("Segoe UI", 15, "bold"), anchor="center")
        style.configure("Title.TLabel", background=background, foreground=foreground,
                        font=("Segoe UI", 24, "bold"))
        style.configure("Subtitle.TLabel", background=background, foreground=muted,
                        font=("Segoe UI", 10))
        style.configure("Section.TLabel", background=surface, foreground=foreground,
                        font=("Segoe UI", 12, "bold"))
        style.configure("Card.TLabel", background=surface, foreground=foreground)
        style.configure("Card.TCheckbutton", background=surface, foreground=foreground)
        style.map(
            "Card.TCheckbutton",
            foreground=[("disabled", muted), ("active", accent)],
        )
        style.configure("MutedCard.TLabel", background=surface, foreground="#77859A",
                        font=("Segoe UI", 8, "bold"))
        style.configure("MetricValue.TLabel", background=surface, foreground=foreground,
                        font=("Segoe UI", 22, "bold"))
        style.configure("StatusBadge.TLabel", background="#EAF8EF", foreground="#18864B",
                        font=("Segoe UI", 9, "bold"), padding=(11, 7))
        style.configure("ScanningBadge.TLabel", background="#EEF3FF", foreground=accent,
                        font=("Segoe UI", 9, "bold"), padding=(11, 7))
        style.configure("AlertBadge.TLabel", background="#FFF1F0", foreground="#B42318",
                        font=("Segoe UI", 9, "bold"), padding=(11, 7))
        style.configure("Hint.TLabel", background=background, foreground=muted)
        style.configure("CardHint.TLabel", background=surface, foreground=muted)
        style.configure("Discord.TLabel", background=surface, foreground="#52647D")
        style.configure("Accent.TButton", background=accent, foreground="#FFFFFF",
                        font=("Segoe UI", 10, "bold"), padding=(18, 10), borderwidth=0)
        style.map(
            "Accent.TButton",
            background=[("disabled", "#A9B9D2"), ("pressed", accent_dark), ("active", "#4168DF")],
            foreground=[("disabled", "#F5F7FA"), ("active", "#FFFFFF")],
        )
        style.configure("Secondary.TButton", background="#FFFFFF", foreground=foreground,
                        padding=(14, 9), borderwidth=1, relief="solid")
        style.map(
            "Secondary.TButton",
            background=[("disabled", "#F1F5F9"), ("active", "#EEF3FF")],
            foreground=[("disabled", "#94A3B8"), ("active", accent)],
            bordercolor=[("active", "#C7D2FE")],
        )
        style.configure("TCombobox", padding=(10, 9), fieldbackground=surface,
                        bordercolor=border, lightcolor=surface, darkcolor=border)
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", surface), ("disabled", "#F1F5F9")],
            bordercolor=[("focus", accent)],
        )
        style.configure("TNotebook", background=background, borderwidth=0)
        style.configure("TNotebook.Tab", background="#EDF1F7", foreground="#64748B",
                        padding=(16, 9), font=("Segoe UI", 9, "bold"))
        style.map(
            "TNotebook.Tab",
            background=[("selected", surface), ("active", "#E5EBF5")],
            foreground=[("selected", foreground), ("active", accent)],
        )
        style.configure("Horizontal.TProgressbar", background=accent, troughcolor="#E8EEF8",
                        borderwidth=0, thickness=5)
        style.configure("Vertical.TScrollbar", background="#CBD5E1", troughcolor="#F1F5F9",
                        borderwidth=0, arrowsize=12)
        style.configure("Horizontal.TScrollbar", background="#CBD5E1", troughcolor="#F1F5F9",
                        borderwidth=0, arrowsize=12)
        style.configure(
            "Treeview",
            background=surface,
            fieldbackground=surface,
            foreground=foreground,
            rowheight=30,
            borderwidth=0,
            font=("Segoe UI", 9),
        )
        style.configure(
            "Treeview.Heading",
            background="#EAF0F8",
            foreground="#334155",
            font=("Segoe UI", 9, "bold"),
            padding=(8, 8),
            relief="flat",
        )
        style.map(
            "Treeview",
            background=[("selected", "#DBEAFE")],
            foreground=[("selected", "#172033")],
        )

        main = ttk.Frame(root, style="App.TFrame", padding=(28, 22))
        main.pack(fill=BOTH, expand=True)
        header = ttk.Frame(main, style="App.TFrame")
        header.pack(fill="x", pady=(0, 16))
        if LOGO_PATH.is_file():
            self.header_logo = self.logo_icon.subsample(8, 8)
            brand = tk.Label(
                header,
                image=self.header_logo,
                background=background,
                borderwidth=0,
                highlightthickness=0,
            )
        else:
            brand = ttk.Label(
                header,
                text="ZY",
                style="Brand.TLabel",
                width=4,
                padding=(10, 8),
            )
        brand.pack(side=LEFT, padx=(0, 12), pady=(2, 0))
        title_block = ttk.Frame(header, style="App.TFrame")
        title_block.pack(side=LEFT, fill="x", expand=True)
        ttk.Label(title_block, text=APP_TITLE, style="Title.TLabel").pack(anchor=W)
        ttk.Label(
            title_block,
            text="Local mod inventory and known hack-client name review",
            style="Subtitle.TLabel",
        ).pack(anchor=W, pady=(4, 0))
        self.scan_state_var = tk.StringVar(value="READY")
        self.scan_state_label = ttk.Label(
            header,
            textvariable=self.scan_state_var,
            style="StatusBadge.TLabel",
        )
        self.scan_state_label.pack(side=RIGHT, anchor="n", pady=(6, 0))

        path_card = ttk.Frame(main, style="Hero.TFrame", padding=(18, 16))
        path_card.pack(fill="x")
        ttk.Label(path_card, text="SCAN LOCATION", background="#EEF3FF",
                  foreground="#64748B", font=("Segoe UI", 8, "bold")).pack(anchor=W)
        path_controls = ttk.Frame(path_card, style="Hero.TFrame")
        path_controls.pack(fill="x", pady=(9, 0))
        if len(self.discovered_folders) == 1:
            initial_folder = str(self.discovered_folders[0])
        elif self.discovered_folders:
            initial_folder = f"All detected launcher folders ({len(self.discovered_folders)} found)"
        else:
            initial_folder = str(default_minecraft_folder())
        self.all_folders_option = f"All detected launcher folders ({len(self.discovered_folders)} found)"
        if self.discovered_folders:
            initial_folder = self.all_folders_option
        self.path_var = tk.StringVar(value=initial_folder)
        self.path_entry = ttk.Combobox(
            path_controls,
            textvariable=self.path_var,
            values=(self.all_folders_option, *(str(folder) for folder in self.discovered_folders)),
        )
        self.path_entry.pack(side=LEFT, fill="x", expand=True)
        self.browse_button = ttk.Button(
            path_controls,
            text="Browse...",
            style="Secondary.TButton",
            command=self.browse,
        )
        self.browse_button.pack(side=LEFT, padx=(8, 0))
        self.scan_button = ttk.Button(
            path_controls,
            text="Scan mods",
            style="Accent.TButton",
            command=self.start_scan,
        )
        self.scan_button.pack(side=LEFT, padx=(8, 0))

        status_card = ttk.Frame(main, style="Card.TFrame", padding=(16, 13))
        status_card.pack(fill="x", pady=(10, 0))
        status_top = ttk.Frame(status_card, style="Card.TFrame")
        status_top.pack(fill="x")
        self.status_var = tk.StringVar(
            value=f"Ready to scan. {len(self.discovered_folders)} launcher mods folder(s) found."
        )
        status_text = ttk.Frame(status_top, style="Card.TFrame")
        status_text.pack(side=LEFT, fill="x", expand=True)
        ttk.Label(
            status_text,
            text="CURRENT STATUS",
            style="MutedCard.TLabel",
        ).pack(anchor=W)
        ttk.Label(
            status_text,
            textvariable=self.status_var,
            style="Card.TLabel",
            wraplength=760,
        ).pack(anchor=W, pady=(3, 0))
        self.discord_webhook_configured = bool(
            os.environ.get(DISCORD_WEBHOOK_ENV, "").strip()
        )
        self.discord_opt_in_var = tk.BooleanVar(value=False)
        discord_status = (
            "Discord: webhook ready; reports are opt-in for each scan."
            if self.discord_webhook_configured
            else f"Discord: off; {DISCORD_WEBHOOK_ENV} is not set."
        )
        self.discord_status_var = tk.StringVar(value=discord_status)
        ttk.Label(
            status_top,
            textvariable=self.discord_status_var,
            style="Discord.TLabel",
        ).pack(side=RIGHT, padx=(16, 0))
        self.discord_opt_in = ttk.Checkbutton(
            status_card,
            text="Send this scan's full report to Discord (includes local paths and mod names)",
            variable=self.discord_opt_in_var,
            style="Card.TCheckbutton",
            state="normal" if self.discord_webhook_configured else "disabled",
        )
        self.discord_opt_in.pack(anchor=W, pady=(8, 0))
        self.progress = ttk.Progressbar(status_card, mode="indeterminate", length=180)
        self.progress.pack(fill="x", pady=(10, 0))

        metrics = ttk.Frame(main, style="App.TFrame")
        metrics.pack(fill="x", pady=(10, 0))
        self.metric_vars: dict[str, tk.StringVar] = {}
        metric_items = (
            ("scanned", "JARS SCANNED"),
            ("matches", "POSSIBLE MATCHES"),
            ("missing", "MISSING SINCE LAST SCAN"),
            ("errors", "UNREADABLE"),
        )
        for column, (key, label) in enumerate(metric_items):
            metrics.columnconfigure(column, weight=1)
            card = ttk.Frame(metrics, style="Card.TFrame", padding=(14, 11))
            card.grid(row=0, column=column, sticky="nsew",
                      padx=(0 if column == 0 else 6, 0 if column == len(metric_items) - 1 else 6))
            ttk.Label(card, text=label, style="MutedCard.TLabel").pack(anchor=W)
            value = tk.StringVar(value="-")
            self.metric_vars[key] = value
            ttk.Label(card, textvariable=value, style="MetricValue.TLabel").pack(anchor=W, pady=(4, 0))

        results_card = ttk.Frame(main, style="Card.TFrame", padding=(16, 14))
        results_card.pack(fill=BOTH, expand=True, pady=(12, 0))
        results_header = ttk.Frame(results_card, style="Card.TFrame")
        results_header.pack(fill="x", pady=(0, 10))
        ttk.Label(results_header, text="Scan details", style="Section.TLabel").pack(anchor=W)
        ttk.Label(
            results_header,
            text="Browse mod results or review each discovered launcher folder.",
            style="CardHint.TLabel",
        ).pack(anchor=W, pady=(3, 0))

        details_tabs = ttk.Notebook(results_card)
        details_tabs.pack(fill=BOTH, expand=True, pady=(10, 0))
        mods_tab = ttk.Frame(details_tabs, style="Card.TFrame", padding=(8, 10))
        launchers_tab = ttk.Frame(details_tabs, style="Card.TFrame", padding=(8, 10))
        details_tabs.add(mods_tab, text="Mod results")
        details_tabs.add(
            launchers_tab,
            text=f"Launcher folders ({len(self.discovered_folders)})",
        )

        self.empty_state = ttk.Label(
            mods_tab,
            text="Scan results will appear here.",
            style="CardHint.TLabel",
            anchor="center",
            justify="center",
        )
        self.empty_state.pack(fill=BOTH, expand=True, pady=20)

        table_frame = ttk.Frame(mods_tab, style="Card.TFrame")
        self.table_frame = table_frame
        columns = ("mod", "status", "location")
        self.table = ttk.Treeview(table_frame, columns=columns, show="headings", height=12)
        self.table.tag_configure("suspicious", foreground="#B42318", background="#FFF1F0")
        self.table.tag_configure("normal", foreground=foreground, background=surface)
        self.table.tag_configure("alternate", foreground=foreground, background="#F7F9FC")
        self.table.heading("mod", text="MOD FILE", anchor=W)
        self.table.heading("status", text="ASSESSMENT", anchor=W)
        self.table.heading("location", text="LOCATION", anchor=W)
        self.table.column("mod", width=260, minwidth=180, stretch=False, anchor=W)
        self.table.column("status", width=300, minwidth=230, stretch=False, anchor=W)
        self.table.column("location", width=520, minwidth=260, stretch=True, anchor=W)
        vertical_scrollbar = ttk.Scrollbar(table_frame, orient="vertical", command=self.table.yview)
        horizontal_scrollbar = ttk.Scrollbar(
            table_frame,
            orient="horizontal",
            command=self.table.xview,
        )
        self.table.configure(
            yscrollcommand=vertical_scrollbar.set,
            xscrollcommand=horizontal_scrollbar.set,
        )
        self.table.grid(row=0, column=0, sticky="nsew")
        vertical_scrollbar.grid(row=0, column=1, sticky="ns")
        horizontal_scrollbar.grid(row=1, column=0, sticky="ew")
        table_frame.columnconfigure(0, weight=1)
        table_frame.rowconfigure(0, weight=1)

        ttk.Label(
            launchers_tab,
            text="Detected Minecraft mods folders",
            style="Section.TLabel",
        ).pack(anchor=W, pady=(0, 8))
        launcher_table_frame = ttk.Frame(launchers_tab, style="Card.TFrame")
        launcher_table_frame.pack(fill=BOTH, expand=True)
        self.launcher_table = ttk.Treeview(
            launcher_table_frame,
            columns=("launcher", "folder", "jars", "matches"),
            show="headings",
            height=6,
        )
        self.launcher_table.tag_configure("alternate", background="#F7F9FC")
        self.launcher_table.heading("launcher", text="LAUNCHER / INSTANCE", anchor=W)
        self.launcher_table.heading("folder", text="MODS FOLDER", anchor=W)
        self.launcher_table.heading("jars", text="JARS", anchor="center")
        self.launcher_table.heading("matches", text="MATCHES", anchor="center")
        self.launcher_table.column("launcher", width=220, minwidth=170, stretch=False, anchor=W)
        self.launcher_table.column("folder", width=600, minwidth=300, stretch=True, anchor=W)
        self.launcher_table.column("jars", width=80, minwidth=65, stretch=False, anchor="center")
        self.launcher_table.column("matches", width=95, minwidth=80, stretch=False, anchor="center")
        launcher_vertical_scrollbar = ttk.Scrollbar(
            launcher_table_frame,
            orient="vertical",
            command=self.launcher_table.yview,
        )
        launcher_horizontal_scrollbar = ttk.Scrollbar(
            launcher_table_frame,
            orient="horizontal",
            command=self.launcher_table.xview,
        )
        self.launcher_table.configure(
            yscrollcommand=launcher_vertical_scrollbar.set,
            xscrollcommand=launcher_horizontal_scrollbar.set,
        )
        self.launcher_table.grid(row=0, column=0, sticky="nsew")
        launcher_vertical_scrollbar.grid(row=0, column=1, sticky="ns")
        launcher_horizontal_scrollbar.grid(row=1, column=0, sticky="ew")
        launcher_table_frame.columnconfigure(0, weight=1)
        launcher_table_frame.rowconfigure(0, weight=1)
        self._show_launcher_folders(self.discovered_folders)

        footer = ttk.Frame(main, style="App.TFrame")
        footer.pack(fill="x", pady=(12, 0))
        self.export_button = ttk.Button(
            footer,
            text="Save report...",
            style="Secondary.TButton",
            command=self.export_report,
            state="disabled",
        )
        self.export_button.pack(side=LEFT)
        ttk.Label(
            footer,
            text="Heuristic only; not proof of cheating. Minecraft files are not changed.",
            style="Hint.TLabel",
            wraplength=700,
            justify="right",
        ).pack(side=RIGHT, padx=(12, 0))
        if self.discovered_folders:
            self.root.after(500, self.start_scan)

    def browse(self) -> None:
        selected = filedialog.askdirectory(
            title="Choose the Minecraft folder",
            initialdir=str(default_minecraft_folder()),
        )
        if selected:
            self.path_var.set(selected)

    def start_scan(self) -> None:
        if self.scanning:
            return
        selected = self.path_var.get()
        if selected == self.all_folders_option:
            folders = self.discovered_folders
        else:
            folder = Path(selected).expanduser()
            if not folder.is_dir():
                messagebox.showerror("Folder not found", "Choose an existing Minecraft folder.")
                return
            folders = (folder,)

        webhook_url = os.environ.get(DISCORD_WEBHOOK_ENV, "").strip()
        send_to_discord = _should_send_discord_report(
            webhook_url,
            self.discord_opt_in_var.get(),
        )
        self.discord_opt_in_var.set(False)
        self.scanning = True
        self.last_result = None
        self.export_button.configure(state="disabled")
        self.scan_button.configure(state="disabled")
        self.browse_button.configure(state="disabled")
        self.path_entry.configure(state="disabled")
        self.discord_opt_in.configure(state="disabled")
        self.table.delete(*self.table.get_children())
        self.empty_state.pack_forget()
        self.table_frame.pack(fill=BOTH, expand=True)
        self.status_var.set("Scanning installed mod JAR files...")
        self.scan_state_var.set("SCANNING")
        self.scan_state_label.configure(style="ScanningBadge.TLabel")
        for value in self.metric_vars.values():
            value.set("...")
        self.progress.start(12)
        if send_to_discord:
            self.discord_status_var.set("Discord: opted in; full report will be sent when the scan finishes.")
        elif webhook_url:
            self.discord_status_var.set("Discord: no report will be sent; opt-in is off for this scan.")
        else:
            self.discord_status_var.set("Discord: off; no report will be sent.")

        def worker() -> None:
            try:
                findings: list[Finding] = []
                mod_paths: list[Path] = []
                errors: list[str] = []
                mods_folders: list[Path] = []
                incomplete_folders: list[Path] = []
                scanned = 0
                for folder in folders:
                    result = scan_minecraft_folder(
                        folder,
                        progress=lambda count, base=scanned: self.events.put(
                            ("progress", base + count)
                        ),
                    )
                    findings.extend(result.findings)
                    mod_paths.extend(result.mod_paths)
                    errors.extend(result.errors)
                    mods_folders.extend(result.minecraft_folders)
                    incomplete_folders.extend(result.incomplete_folders)
                    scanned += result.scanned
                result = ScanResult(
                    tuple(findings),
                    scanned,
                    tuple(errors),
                    tuple(mods_folders),
                    tuple(mod_paths),
                    incomplete_folders=tuple(incomplete_folders),
                )
                deleted_paths, baseline_created = _record_deleted_files(result)
                result = replace(
                    result,
                    deleted_paths=deleted_paths,
                    deletion_baseline_created=baseline_created,
                )
                if webhook_url:
                    result = replace(
                        result,
                        discord_configured=True,
                        discord_opted_out=not send_to_discord,
                    )
                    if send_to_discord:
                        self.events.put(("discord_sending", None))
                        try:
                            send_discord_report(webhook_url, result)
                        except DiscordDeliveryError as error:
                            result = replace(result, discord_error=str(error))
                        else:
                            result = replace(result, discord_sent=True)
                self.events.put(("complete", result))
            except OSError as error:
                self.events.put(("failure", str(error)))

        threading.Thread(target=worker, daemon=True).start()
        self.root.after(120, self.process_events)

    def process_events(self) -> None:
        try:
            while True:
                event, payload = self.events.get_nowait()
                if event == "progress":
                    self.status_var.set(f"Scanning installed mod JAR files... ({payload} checked)")
                    self.metric_vars["scanned"].set(str(payload))
                elif event == "discord_sending":
                    self.discord_status_var.set("Discord: sending full report...")
                elif event == "complete":
                    self.show_result(payload)
                elif event == "failure":
                    self.finish_scan()
                    self.scan_state_var.set("FAILED")
                    self.scan_state_label.configure(style="AlertBadge.TLabel")
                    messagebox.showerror("Scan failed", str(payload))
                    self.status_var.set("Scan could not be completed.")
        except queue.Empty:
            pass
        if self.scanning:
            self.root.after(120, self.process_events)

    def finish_scan(self) -> None:
        self.scanning = False
        self.progress.stop()
        self.scan_state_var.set("COMPLETE")
        self.scan_state_label.configure(style="StatusBadge.TLabel")
        self.scan_button.configure(state="normal")
        self.browse_button.configure(state="normal")
        self.path_entry.configure(state="normal")
        self.discord_opt_in.configure(
            state="normal" if self.discord_webhook_configured else "disabled"
        )

    def show_result(self, result: ScanResult) -> None:
        self.last_result = result
        self.finish_scan()
        if result.findings:
            self.scan_state_var.set("NEEDS REVIEW")
            self.scan_state_label.configure(style="AlertBadge.TLabel")
        self.metric_vars["scanned"].set(str(result.scanned))
        self.metric_vars["matches"].set(str(len(result.findings)))
        self.metric_vars["missing"].set(str(len(result.deleted_paths)))
        self.metric_vars["errors"].set(str(len(result.errors)))
        if result.mod_paths:
            self.empty_state.pack_forget()
            self.table_frame.pack(fill=BOTH, expand=True)
        else:
            self.table_frame.pack_forget()
            self.empty_state.configure(text="No .jar files found in the selected mods folder.")
            self.empty_state.pack(fill=BOTH, expand=True, pady=20)
        self._show_launcher_folders(
            result.minecraft_folders,
            result.mod_paths,
            result.findings,
            scanned=True,
        )
        finding_by_path = {finding.file_path: finding for finding in result.findings}
        for row_index, mod_path in enumerate(result.mod_paths):
            finding = finding_by_path.get(mod_path)
            if finding:
                status = f"SUSPICIOUS: possible hack client ({', '.join(finding.names)})"
                tags = ("suspicious",)
            else:
                status = "Normal / no known-name match"
                tags = ("normal" if row_index % 2 == 0 else "alternate",)
            self.table.insert(
                "",
                END,
                values=(mod_path.name, status, str(mod_path)),
                tags=tags,
            )
        if result.findings:
            summary = f"Found {len(result.findings)} possible hack mod(s) in {result.scanned} installed JAR(s)."
        else:
            summary = f"No known hack-mod matches in {result.scanned} installed JAR(s)."
        if result.errors:
            summary += f" {len(result.errors)} file(s) could not be read; see saved report for details."
        if result.deleted_paths:
            summary += (
                f" {len(result.deleted_paths)} .jar file(s) disappeared from scanned folders "
                "since the previous scan; "
                "see the report and deleted-files.log."
            )
        elif result.deletion_baseline_created:
            summary += " Deletion tracking baseline established for newly scanned folder(s)."
        self.status_var.set(summary)
        if result.discord_sent:
            self.discord_status_var.set("Discord: full report sent.")
        elif result.discord_error:
            self.discord_status_var.set(f"Discord: delivery failed: {result.discord_error}")
        elif result.discord_opted_out:
            self.discord_status_var.set("Discord: not sent; opt-in was off for this scan.")
        elif not result.discord_configured:
            self.discord_status_var.set(
                f"Discord: off; set {DISCORD_WEBHOOK_ENV} before launching the app."
            )
        else:
            self.discord_status_var.set("Discord: not sent.")
        self.export_button.configure(state="normal")

    def _show_launcher_folders(
        self,
        folders: tuple[Path, ...],
        mod_paths: tuple[Path, ...] = (),
        findings: tuple[Finding, ...] = (),
        scanned: bool = False,
    ) -> None:
        self.launcher_table.delete(*self.launcher_table.get_children())
        finding_paths = {finding.file_path for finding in findings}
        for index, folder in enumerate(folders):
            paths = tuple(path for path in mod_paths if _is_path_within(path, folder))
            tags = ("alternate",) if index % 2 else ()
            self.launcher_table.insert(
                "",
                END,
                values=(
                    _launcher_display_name(folder),
                    str(folder),
                    str(len(paths)) if scanned else "-",
                    str(sum(path in finding_paths for path in paths)) if scanned else "-",
                ),
                tags=tags,
            )

    def export_report(self) -> None:
        if self.last_result is None:
            return
        destination = filedialog.asksaveasfilename(
            title="Save scan report",
            defaultextension=".txt",
            filetypes=(("Text report", "*.txt"), ("All files", "*.*")),
            initialfile="minecraft-hack-check-report.txt",
        )
        if not destination:
            return
        result = self.last_result
        lines = _report_lines(result)
        try:
            Path(destination).write_text("\n".join(lines), encoding="utf-8")
        except OSError as error:
            messagebox.showerror("Could not save report", str(error))
            return
        self.status_var.set(f"Report saved to {destination}")


def main() -> None:
    root = tk.Tk()
    HackCheckerApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
