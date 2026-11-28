"""Folders left behind by programs that are no longer installed.

A folder is offered only when nothing ties it to installed software: no
matching uninstall entry, install folder, Start menu entry, Store package,
App Paths entry, running process or folder with program files of the same
name. It must hold no programs, links, hard links or credentials, and nothing
inside may have changed recently. Every finding requires individual review.
"""
from __future__ import annotations

from datetime import datetime
import json
import ntpath
import os
from pathlib import Path
import re
import stat

from .catalog import GUID, Catalog, protected_name
from .models import Finding
from .registry import executable
from .safety import absolute, delete_file, excluded, fingerprint, has_link_ancestor, is_reparse
from .software_registry import keys_match, name_key

BINARIES = frozenset({".exe", ".dll", ".sys", ".ocx", ".ax", ".cpl", ".drv", ".com", ".scr", ".msi", ".msp",
                      ".efi", ".vst", ".vst3", ".aaxplugin", ".node", ".pyd"})
SECRETS = frozenset({".kdbx", ".kdb", ".key", ".pem", ".pfx", ".p12", ".ppk", ".jks", ".keystore", ".wallet",
                     ".gpg", ".pgp", ".ovpn", ".kwallet"})
SECRET_NAMES = frozenset({"wallet.dat", "key3.db", "key4.db", "logins.json", "login data", "id_rsa", "id_ed25519",
                          "id_ecdsa", "id_dsa", "credentials", "credentials.json", "secrets.json", "keystore", ".env"})
DOCUMENTS = frozenset({".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".odt", ".ods", ".pdf", ".psd",
                       ".sav", ".save", ".sqlite", ".db"})
SHORTCUTS = (".lnk", ".url", ".appref-ms")
APP_PATHS = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
MAX_FILES = 200_000
# Plugins are installed without uninstall entries; their names protect licenses and presets.
PLUGIN_FOLDERS = ("Common Files/VST3", "Common Files/VST2", "Common Files/VST", "Common Files/CLAP",
                  "Common Files/Avid/Audio/Plug-Ins", "VSTPlugins", "Steinberg/VSTPlugins")


class Inventory:
    """Evidence that software is installed: names and folders."""

    def __init__(self, names=(), paths=()):
        self.keys = {name_key(name) for name in names if isinstance(name, str) and name.strip()}
        self.paths = {ntpath.normcase(ntpath.normpath(p)).rstrip("\\") for p in paths if isinstance(p, str) and ntpath.isabs(p)}

    def matches(self, name: str) -> bool:
        key = name_key(name)
        return any(keys_match(key, other) for other in self.keys)

    def owns(self, folder: Path) -> bool:
        text = ntpath.normcase(str(folder))
        return any(path == text or path.startswith(text + "\\") for path in self.paths)


# Developer tools usually arrive through package managers, not installers: treat them as installed.
TOOLS = Inventory(["npm", "pnpm", "pip", "pipx", "python", "node", "nodejs", "yarn", "uv", "poetry", "cargo", "rustup",
                   "deno", "bun", "nuget", "dotnet", "gradle", "maven", "conda", "anaconda", "miniconda", "jupyter",
                   "electron", "playwright", "puppeteer", "cypress", "docker", "vscode"])


def installed(inventory: Inventory, folder: Path) -> bool:
    return inventory.owns(folder) or inventory.matches(folder.name) or TOOLS.matches(folder.name)


def _tree(root: Path, depth: int):
    """DirEntries up to `depth` levels below root; never enters links."""
    stack = [(root, 0)]
    while stack:
        folder, level = stack.pop()
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if is_reparse(info):
                        continue
                    yield entry, info
                    if stat.S_ISDIR(info.st_mode) and level < depth:
                        stack.append((entry.path, level + 1))
        except OSError:
            continue


def contains_binary(folder: Path, depth: int, budget: int = 4000) -> bool:
    for entry, info in _tree(folder, depth):
        budget -= 1
        if budget < 0:
            return True  # Too large to rule out: treat as an installation.
        if not stat.S_ISDIR(info.st_mode) and ntpath.splitext(entry.name)[1].casefold() in BINARIES:
            return True
    return False


def _add_path(value: str, names: list, paths: list):
    value = re.sub(r",\s*-?\d+$", "", os.path.expandvars(value.strip()))  # Icon resource index.
    exe = executable(value)
    path = exe if exe and ntpath.isabs(exe) else value.strip('"') if ntpath.isabs(value.strip('"')) else None
    if not path:
        return
    path = ntpath.normpath(path)
    if exe:
        names.append(ntpath.splitext(ntpath.basename(path))[0])
        path = ntpath.dirname(path)
    names.append(ntpath.basename(path))
    paths.append(path)
    try:  # Executables in the install folder name the product too.
        with os.scandir(path) as entries:
            names.extend(ntpath.splitext(e.name)[0] for e in entries if e.name.casefold().endswith(".exe"))
    except OSError:
        pass


def running_programs():
    try:
        import psutil
        names, paths = [], []
        for process in psutil.process_iter(["name", "exe"]):
            name, exe = process.info.get("name"), process.info.get("exe")
            if name:
                names.append(ntpath.splitext(name)[0])
            if exe:
                paths.append(ntpath.dirname(exe))
        return names, paths
    except Exception:
        return None  # A failed inventory must not turn into permission to delete.


def build_inventory(catalog: Catalog, registry, cancel) -> Inventory | None:
    names, paths = [], []
    if registry.api is not None:
        from .software_registry import SoftwareRegistry
        records = SoftwareRegistry(registry).inventory(cancel)
        if records is None:
            return None
        for record in records:
            for key in ("displayname", "publisher", "keyname"):
                value = record.get(key)
                if isinstance(value, str) and not GUID.fullmatch(value.strip()):
                    names.append(value)
            for value in record.values():
                if isinstance(value, str):
                    _add_path(value, names, paths)
        _app_paths(registry.api, names, paths)
    _game_libraries(catalog, registry.api, names, paths)
    programs = running_programs()
    if programs is None or cancel.is_set():
        return None
    names += programs[0]
    paths += programs[1]
    for base in (catalog.roaming, catalog.programdata):
        if base is not None:
            for entry, info in _tree(base / "Microsoft/Windows/Start Menu/Programs", 3):
                if stat.S_ISDIR(info.st_mode):
                    names.append(entry.name)
                elif entry.name.casefold().endswith(SHORTCUTS):
                    names.append(ntpath.splitext(entry.name)[0])
    if catalog.local is not None:
        for package in catalog.children(catalog.local / "Packages"):
            identity = package.name.split("_")[0]
            names += [identity, *identity.split(".")]
    installs = [catalog.local, catalog.roaming, catalog.locallow, catalog.programdata, catalog.programfiles, catalog.programfiles86,
                catalog.local / "Programs" if catalog.local is not None else None]
    for base in (catalog.programfiles, catalog.programfiles86):
        if base is not None:
            installs.append(base / "Common Files")
            for relative in PLUGIN_FOLDERS:
                names += [ntpath.splitext(entry.name)[0] for entry, _ in _tree(base / relative, 1)]
    for base in filter(None, installs):
        for folder in catalog.children(base):
            if cancel.is_set():
                return None
            if contains_binary(folder, 5):
                names.append(folder.name)
                for child in catalog.children(folder):
                    if contains_binary(child, 4):  # Vendor\Product, Game\Project (Unreal) and similar layouts.
                        names += [child.name, *(grandchild.name for grandchild in catalog.children(child))]
    return Inventory(names, paths)


def _game_libraries(catalog: Catalog, api, names, paths):
    """Steam and Epic games have no uninstall entries of their own names; saves and configs follow the game."""
    steam = {base / "Steam" for base in (catalog.programfiles86, catalog.programfiles) if base is not None}
    if api is not None:
        try:
            with api.OpenKey(api.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
                steam.add(Path(api.QueryValueEx(key, "SteamPath")[0]))
        except (OSError, TypeError, ValueError):
            pass
    libraries = set(steam)
    for root in steam:
        try:
            text = (root / "steamapps" / "libraryfolders.vdf").read_text(encoding="utf-8", errors="replace")
            libraries.update(Path(match.replace("\\\\", "\\")) for match in re.findall(r'"path"\s+"([^"]+)"', text))
        except OSError:
            continue
    for library in libraries:
        for game in Catalog.children(library / "steamapps" / "common"):
            names += [game.name, *(child.name for child in Catalog.children(game))]
            paths.append(str(game))
    if catalog.programdata is not None:
        for manifest in (catalog.programdata / "Epic/EpicGamesLauncher/Data/Manifests").glob("*.item"):
            try:
                data = json.loads(manifest.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict):
                names += [data[k] for k in ("DisplayName", "AppName", "MainGameAppName") if isinstance(data.get(k), str)]
                if isinstance(data.get("InstallLocation"), str):
                    _add_path(data["InstallLocation"], names, paths)


def _app_paths(api, names, paths):
    for hive in (api.HKEY_LOCAL_MACHINE, api.HKEY_CURRENT_USER):
        for view in (api.KEY_WOW64_64KEY, api.KEY_WOW64_32KEY):
            try:
                with api.OpenKey(hive, APP_PATHS, 0, api.KEY_READ | view) as parent:
                    for index in range(api.QueryInfoKey(parent)[0]):
                        name = api.EnumKey(parent, index)
                        names.append(ntpath.splitext(name)[0])
                        try:
                            with api.OpenKey(parent, name, 0, api.KEY_READ | view) as key:
                                for value_name in ("", "Path"):
                                    try:
                                        value = api.QueryValueEx(key, value_name)[0]
                                    except OSError:
                                        continue
                                    if isinstance(value, str):
                                        _add_path(value, names, paths)
                        except OSError:
                            continue
            except OSError:
                continue  # Extra evidence only; the uninstall inventory is required.


def measure(folder: Path, cutoff: float, cancel=None):
    """Return ((files, bytes, newest mtime, documents), "") or (None, reason) when removal is unsafe."""
    files = size = documents = 0
    try:
        newest = os.stat(folder, follow_symlinks=False).st_mtime
    except OSError:
        return None, "папка недоступна"
    stack = [folder]
    while stack:
        if cancel is not None and cancel.is_set():
            return None, ""
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    info = entry.stat(follow_symlinks=False)
                    name = entry.name.casefold()
                    suffix = ntpath.splitext(name)[1]
                    if is_reparse(info):
                        return None, "внутри есть ссылка или точка подключения"
                    if stat.S_ISDIR(info.st_mode):
                        stack.append(entry.path)
                        newest = max(newest, info.st_mtime)
                        continue
                    if not stat.S_ISREG(info.st_mode) or suffix in BINARIES:
                        return None, "внутри есть программные файлы — возможно, программа установлена без регистрации"
                    if suffix in SECRETS or name in SECRET_NAMES:
                        return None, "внутри могут быть ключи, пароли или кошельки"
                    full = os.stat(entry.path, follow_symlinks=False)  # Link counts need a real stat on Windows.
                    if full.st_nlink > 1:
                        return None, "внутри есть жёсткие ссылки"
                    files += 1
                    size += full.st_size
                    newest = max(newest, full.st_mtime)
                    documents += suffix in DOCUMENTS
                    if newest > cutoff:
                        return None, "внутри есть недавно изменённые файлы"
                    if files > MAX_FILES:
                        return None, "слишком много файлов для надёжной проверки"
        except OSError:
            return None, "часть папки недоступна"
    if newest > cutoff:
        return None, "папка недавно изменялась"
    return (files, size, newest, documents), ""


def scan(catalog: Catalog, inventory: Inventory, cutoff: float, exclusions, cancel, progress):
    findings, notes = [], []
    for base, place in catalog.orphan_roots():
        for folder in catalog.children(base):
            if cancel.is_set():
                return findings, notes
            if protected_name(folder.name) or excluded(folder, exclusions) or installed(inventory, folder):
                continue
            progress(0, 0, f"Остатки программ · {place}\\{folder.name}")
            measured, reason = measure(folder, cutoff, cancel)
            if measured is None:
                if reason:
                    notes.append(f"{place}\\{folder.name}: не предложено — {reason}.")
                continue
            files, size, newest, documents = measured
            if not files:
                continue  # Empty folders belong to the separate, non-recursive check.
            try:
                info = folder.stat(follow_symlinks=False)
            except OSError:
                continue
            details = (f"{place} · файлов: {files:,} · изменялась {datetime.fromtimestamp(newest):%d.%m.%Y}. ".replace(",", " ")
                       + "Не найдено установленной программы с похожим именем, папкой, ярлыком, пакетом Store или процессом; "
                       + "программных файлов внутри нет. ")
            if documents:
                details += f"Похоже, внутри есть документы, базы или сохранения ({documents}). "
            details += "Удаление безвозвратно — выбирайте, только если программа удалена и её данные не нужны."
            findings.append(Finding("orphans", folder.name, str(folder), size, kind="tree", root=str(base),
                                    stamp=(info.st_dev, info.st_ino, size, files), selected=False, details=details))
    return findings, notes


def remove(catalog: Catalog, item: Finding, inventory: Inventory, cutoff: float, exclusions, cancel) -> int:
    """Re-verify a reviewed folder, then delete it file by file through verified handles."""
    path, base = absolute(item.path), absolute(item.root)
    if (base not in {absolute(p) for p, _ in catalog.orphan_roots()} or path.parent != base or protected_name(path.name)
            or excluded(path, exclusions) or has_link_ancestor(path)):
        raise ValueError("Папка защищена, исключена или содержит ссылку")
    if installed(inventory, path):
        raise ValueError("Папка относится к установленной программе")
    measured, reason = measure(path, cutoff, cancel)
    if measured is None:
        raise ValueError(reason.capitalize() if reason else "Операция остановлена")
    info = path.stat(follow_symlinks=False)
    if item.stamp is None or (info.st_dev, info.st_ino, measured[1], measured[0]) != tuple(item.stamp):
        raise ValueError("Содержимое папки изменилось после сканирования")
    return remove_tree(path, base, cancel)


def remove_tree(path: Path, base: Path, cancel) -> int:
    freed, folders, stack = 0, [], [path]
    try:
        while stack:
            folder = stack.pop()
            folders.append(folder)
            with os.scandir(folder) as listing:
                entries = list(listing)
            for entry in entries:
                if cancel.is_set():
                    raise ValueError("Операция остановлена, папка удалена частично")
                if is_reparse(entry.stat(follow_symlinks=False)):
                    raise ValueError("Внутри появилась ссылка")
                child = Path(entry.path)
                if entry.is_dir(follow_symlinks=False):
                    stack.append(child)
                    continue
                stamp = fingerprint(child)
                delete_file(child, path, stamp)
                freed += stamp[2]
        for folder in reversed(folders):  # Children before parents; each must already be empty.
            delete_file(folder, base if folder == path else path, None, directory=True)
    except (OSError, ValueError) as error:
        error.freed = freed
        raise
    return freed
