from __future__ import annotations

import os
from pathlib import Path
import re
import stat

from .models import Target
from .safety import absolute, has_link_ancestor, is_reparse, known_folder, within, windows_directory


CATEGORIES = {
    "browsers": ("Браузеры", "Кэш страниц, скриптов и шейдеров. Пароли, история и сессии сохраняются.", "globe"),
    "apps": ("Приложения", "Мессенджеры, редакторы, игровые клиенты и инструменты разработки.", "grid"),
    "temp": ("Временные файлы", "Temp, временные папки приложений Store и Prefetch.", "file"),
    "system": ("Система и графика", "Отчёты об ошибках, дампы сбоев, кэши шейдеров и обновлений.", "chip"),
    "orphans": ("Папки удалённых программ", "Данные программ, которых больше нет в системе. Требуют проверки.", "box"),
    "registry": ("Следы в реестре", "Записи удаления и ключи приложений в HKLM\\SOFTWARE.", "layers"),
    "empty": ("Пустые папки", "Пустые папки верхнего уровня в AppData. Требуют проверки.", "folder"),
}
DEFAULT_CATEGORIES = ["browsers", "apps", "temp", "system"]
LEFTOVER_CATEGORIES = ["orphans", "registry", "empty"]

KNOWN_FOLDERS = {
    "profile": "5E6C858F-0E22-4760-9AFE-EA3317B67173",
    "local": "F1B32785-6FBA-4FCF-9D55-7B8E7F157091",
    "roaming": "3EB685DB-65F9-4CF6-A03A-E3EF65729F3D",
    "locallow": "A520A1A4-1780-4FF6-BD18-167343C5AF16",
    "programdata": "62AB5D82-FDC1-4DC3-A9DD-070D1D495D97",
    "programfiles": "905E63B6-C1BF-494E-B29C-65B732D3D21A",
    "programfiles86": "7C5A40EF-A0FB-4BFC-874A-C0F2E0B9FA8E",
}
ENVIRONMENT = {"profile": "USERPROFILE", "local": "LOCALAPPDATA", "roaming": "APPDATA", "windows": "SystemRoot",
               "programdata": "ProgramData", "programfiles": "ProgramFiles", "programfiles86": "ProgramFiles(x86)"}

# Chromium user-data folders under LOCALAPPDATA: (category, label, path, process).
CHROMIUM = [
    ("browsers", "Google Chrome", "Google/Chrome/User Data", "chrome.exe"),
    ("browsers", "Chrome Beta", "Google/Chrome Beta/User Data", "chrome.exe"),
    ("browsers", "Chrome Dev", "Google/Chrome Dev/User Data", "chrome.exe"),
    ("browsers", "Chrome Canary", "Google/Chrome SxS/User Data", "chrome.exe"),
    ("browsers", "Microsoft Edge", "Microsoft/Edge/User Data", "msedge.exe"),
    ("browsers", "Edge Beta", "Microsoft/Edge Beta/User Data", "msedge.exe"),
    ("browsers", "Edge Dev", "Microsoft/Edge Dev/User Data", "msedge.exe"),
    ("browsers", "Edge Canary", "Microsoft/Edge SxS/User Data", "msedge.exe"),
    ("browsers", "Brave", "BraveSoftware/Brave-Browser/User Data", "brave.exe"),
    ("browsers", "Brave Beta", "BraveSoftware/Brave-Browser-Beta/User Data", "brave.exe"),
    ("browsers", "Brave Nightly", "BraveSoftware/Brave-Browser-Nightly/User Data", "brave.exe"),
    ("browsers", "Vivaldi", "Vivaldi/User Data", "vivaldi.exe"),
    ("browsers", "Chromium", "Chromium/User Data", "chrome.exe"),
    ("browsers", "Яндекс Браузер", "Yandex/YandexBrowser/User Data", "browser.exe"),
    ("browsers", "Thorium", "Thorium/User Data", "thorium.exe"),
    ("browsers", "Cent Browser", "CentBrowser/User Data", "chrome.exe"),
    ("browsers", "Iridium", "Iridium/User Data", "iridium.exe"),
    ("browsers", "Epic Privacy Browser", "Epic Privacy Browser/User Data", "epic.exe"),
    ("browsers", "Comodo Dragon", "Comodo/Dragon/User Data", "dragon.exe"),
    ("browsers", "Slimjet", "Slimjet/User Data", "slimjet.exe"),
    ("browsers", "Atom", "Mail.Ru/Atom/User Data", "atom.exe"),
    ("apps", "Microsoft Teams", "Packages/MSTeams_8wekyb3d8bbwe/LocalCache/Microsoft/MSTeams/EBWebView", "ms-teams.exe"),
]
CHROMIUM_CACHES = ("Cache", "Code Cache", "GPUCache", "DawnCache", "DawnGraphiteCache", "DawnWebGPUCache",
                   "GraphiteDawnCache", "GrShaderCache", "Media Cache")
CHROMIUM_SHARED = ("ShaderCache", "GrShaderCache", "GraphiteDawnCache")
GECKO = [
    ("browsers", "Firefox", "Mozilla/Firefox/Profiles", "firefox.exe"),
    ("browsers", "Zen Browser", "zen/Profiles", "zen.exe"),
    ("browsers", "Waterfox", "Waterfox/Profiles", "waterfox.exe"),
    ("browsers", "LibreWolf", "librewolf/Profiles", "librewolf.exe"),
    ("browsers", "Floorp", "Floorp/Profiles", "floorp.exe"),
    ("browsers", "Pale Moon", "Moonchild Productions/Pale Moon/Profiles", "palemoon.exe"),
    ("browsers", "SeaMonkey", "Mozilla/SeaMonkey/Profiles", "seamonkey.exe"),
    ("apps", "Thunderbird", "Thunderbird/Profiles", "thunderbird.exe"),
]
GECKO_CACHES = ("cache2", "startupCache", "shader-cache", "jumpListCache", "thumbnails", "OfflineCache")
# Electron apps under APPDATA: (label, folder, process).
ELECTRON = [
    ("Discord", "discord", "discord.exe"), ("Discord PTB", "discordptb", "discordptb.exe"),
    ("Discord Canary", "discordcanary", "discordcanary.exe"), ("Slack", "Slack", "slack.exe"),
    ("Visual Studio Code", "Code", "code.exe"), ("VS Code Insiders", "Code - Insiders", "code - insiders.exe"),
    ("VSCodium", "VSCodium", "vscodium.exe"), ("Cursor", "Cursor", "cursor.exe"), ("Windsurf", "Windsurf", "windsurf.exe"),
    ("Microsoft Teams (classic)", "Microsoft/Teams", "teams.exe"), ("Notion", "Notion", "notion.exe"),
    ("Obsidian", "obsidian", "obsidian.exe"), ("Figma", "Figma", "figma.exe"), ("Postman", "Postman", "postman.exe"),
    ("GitHub Desktop", "GitHub Desktop", "githubdesktop.exe"), ("Signal", "Signal", "signal.exe"),
    ("Element", "Element", "element.exe"), ("Skype", "Microsoft/Skype for Desktop", "skype.exe"),
    ("WhatsApp", "WhatsApp", "whatsapp.exe"),
]
ELECTRON_CACHES = ("Cache", "Code Cache", "GPUCache", "DawnCache", "DawnGraphiteCache", "DawnWebGPUCache",
                   "GrShaderCache", "CachedData", "CachedExtensionVSIXs", "logs")
DOTNET = ("dotnet.exe", "nuget.exe", "devenv.exe", "msbuild.exe")
ADOBE = ("adobe premiere pro.exe", "afterfx.exe", "adobe media encoder.exe", "audition.exe")
# Not scanned for embedded browsers: system folders or ones the explicit list already covers.
NO_DISCOVERY = {"microsoft", "packages", "programs", "temp", "google", "mozilla", "nvidia", "amd", "intel",
                "crashdumps", "d3dscache", "scleaner", "virtualstore", "comms", "connecteddevicesplatform"}

# Never offered as an empty or leftover folder: Windows, shared runtimes, tools and cache roots.
PROTECTED_FOLDERS = frozenset({
    "microsoft", "windows", "packages", "programs", "temp", "tmp", "scleaner", "application data",
    "connecteddevicesplatform", "comms", "credentials", "crypto", "local", "locallow", "roaming",
    "virtualstore", "fonts", "publishers", "nvidia", "nvidia corporation", "amd", "ati", "ati technologies",
    "intel", "intel corporation", "realtek", "history", "identities", "isolatedstorage", "assembly",
    "crashdumps", "crashpad", "d3dscache", "squirreltemp", "cache", "caches", "logs", "log", "desktop",
    "documents", "start menu", "templates", "favorites", "package cache", "packagemanagement", "ssh",
    "softwaredistribution", "usoprivate", "usoshared", "deliveryoptimization", "peerdistrepub",
    "placeholdertilelogofolder", "elevateddiagnostics", "downloaded installations", "cef", "fontconfig",
    "common files", "internet explorer", "windowsapps", "modifiablewindowsapps", "uninstall information",
    "reference assemblies", "msbuild", "dotnet", "iis", "iis express", "installshield installation information",
    "vstplugins", "steinberg", "dell", "hp", "lenovo", "asus", "acer", "oem",
    "npm", "npm-cache", "pip", "pypa", "python", "pypoetry", "uv", "pipx", "yarn", "pnpm", "node-gyp", "deno",
    "bun", "go", "go-build", "nuget", "composer", "electron", "electron-builder", "ms-playwright", "jupyter",
    "ipython", "matplotlib", "conda", "gradle", "cargo", "rustup",
    # Shared by every game or app built on the engine/library.
    "unrealengine", "unreal engine", "unity", "unity3d", "boost_interprocess", "steam", "epic", "epicgameslauncher",
})
PROTECTED_PREFIXES = ("microsoft", "windows", "regid.", ".", "$", "{", "~")
GUID = re.compile(r"\{?[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\}?", re.I)


def protected_name(name: str) -> bool:
    name = name.casefold()
    return name in PROTECTED_FOLDERS or name.startswith(PROTECTED_PREFIXES) or bool(GUID.fullmatch(name))


def process_guess(name: str) -> tuple[str, ...]:
    # shortcut: guesses the process from the folder name; locked files are still skipped if it differs.
    name = name.casefold()
    first = re.split(r"[\s._-]+", name)[0]
    return tuple(dict.fromkeys((name + ".exe", name.replace(" ", "") + ".exe", *([first + ".exe"] if len(first) > 2 else []))))


def plain_directory(entry: os.DirEntry) -> bool:
    try:
        info = entry.stat(follow_symlinks=False)  # Cached from the directory listing on Windows.
    except OSError:
        return False
    return stat.S_ISDIR(info.st_mode) and not is_reparse(info)


class Catalog:
    def __init__(self, env: dict[str, str] | None = None):
        self.env = {key.upper(): value for key, value in (os.environ if env is None else env).items()}
        if env is None and os.name == "nt":
            roots = self._trusted_roots()
        else:
            roots = {name: self._env_path(variable) for name, variable in ENVIRONMENT.items()}
            local = roots["local"]
            roots["locallow"] = local.parent / "LocalLow" if local is not None and local.name.casefold() == "local" else None
        self.profile, self.local, self.roaming, self.locallow = (roots.get(k) for k in ("profile", "local", "roaming", "locallow"))
        self.windows, self.programdata = roots.get("windows"), roots.get("programdata")
        self.programfiles, self.programfiles86 = roots.get("programfiles"), roots.get("programfiles86")

    @staticmethod
    def _trusted_roots() -> dict[str, Path | None]:
        """Elevated runs inherit user-editable environment variables, so roots come from Windows."""
        roots = {}
        for name, guid in KNOWN_FOLDERS.items():
            try:
                roots[name] = known_folder(guid)
            except OSError:
                roots[name] = None
        for name in ("local", "roaming", "locallow"):
            # Per-user folders can be redirected through HKCU; only accept them inside the profile.
            if roots["profile"] is None or roots[name] is None or not within(roots[name], roots["profile"]):
                roots[name] = None
        try:
            roots["windows"] = windows_directory()
        except OSError:
            roots["windows"] = None
        return roots

    def _env_path(self, key: str) -> Path | None:
        value = self.env.get(key.upper())
        return absolute(value) if value and Path(value).is_absolute() else None

    def temp_root(self) -> Path | None:
        path = self._env_path("TEMP")
        if path is None or path == Path(path.anchor):
            return None
        # A misconfigured TEMP must not allow scanning an entire profile or Windows.
        protected = (self.local, self.roaming, self.windows, self.profile, self.programdata, self.programfiles, self.programfiles86)
        if any(base is not None and within(base, path, allow_root=True) for base in protected):
            return None
        windows_temp = self.windows is not None and within(path, self.windows / "Temp", allow_root=True)
        if self.windows is not None and within(path, self.windows) and not windows_temp:
            return None
        # %TEMP% is user-editable and inherited by the elevated process: stay inside the profile.
        if self.profile is not None and not within(path, self.profile) and not windows_temp:
            return None
        return path

    @staticmethod
    def children(path: Path):
        try:
            if has_link_ancestor(path):
                return []
            with os.scandir(path) as entries:
                return [Path(entry.path) for entry in entries if plain_directory(entry)]
        except OSError:
            return []

    def targets(self) -> list[Target]:
        targets: list[Target] = []
        seen: set[str] = set()

        def add(category, label, base, relative, processes=(), pattern="*", **options):
            if base is None:
                return
            root = absolute(base / relative)
            key = os.path.normcase(str(root))
            if key not in seen:  # One target per folder: cleanup looks targets up by root.
                seen.add(key)
                targets.append(Target(category, label, root, tuple(processes), pattern, **options))

        local, roaming, windows = self.local, self.roaming, self.windows
        for category, label, relative, process in CHROMIUM:
            if local is None:
                continue
            root = local / relative
            for profile in self.children(root):
                if profile.name in ("Default", "Guest Profile") or profile.name.startswith("Profile "):
                    for cache in CHROMIUM_CACHES:
                        add(category, f"{label} · {profile.name}", profile, cache, (process,))
            for cache in CHROMIUM_SHARED:
                add(category, label, root, cache, (process,))
            add("system", f"{label} · отчёты о сбоях", root, "Crashpad/reports", (process,), pattern="*.dmp")
        for label, relative in [("Opera", "Opera Software/Opera Stable"), ("Opera GX", "Opera Software/Opera GX Stable"),
                                ("Opera Beta", "Opera Software/Opera Next"), ("Opera Developer", "Opera Software/Opera Developer")]:
            for base in (local, roaming):
                if base is None:
                    continue
                root = base / relative
                for profile in [root, *[p for p in self.children(root) if p.name == "Default" or p.name.startswith("Profile ")]]:
                    for cache in ("Cache", "Code Cache", "GPUCache", "ShaderCache"):
                        add("browsers", label, profile, cache, ("opera.exe",))
        for category, label, relative, process in GECKO:
            if local is not None:
                for profile in self.children(local / relative):
                    for cache in GECKO_CACHES:
                        add(category, f"{label} · {profile.name}", profile, cache, (process,))
        add("browsers", "Internet Explorer и WinINet", local, "Microsoft/Windows/INetCache")

        for label, relative, process in ELECTRON:
            for cache in ELECTRON_CACHES:
                add("apps", label, roaming, f"{relative}/{cache}", (process,))
        add("apps", "Spotify · сетевой кэш", local, "Spotify/Browser/Cache", ("spotify.exe",))
        add("apps", "Spotify · кэш музыки", local, "Spotify/Data", ("spotify.exe",))
        add("apps", "Steam · веб-кэш", local, "Steam/htmlcache", ("steam.exe", "steamwebhelper.exe"))
        for cache in ("webcache", "webcache_4147", "webcache_4430"):
            add("apps", "Epic Games Launcher", local, f"EpicGamesLauncher/Saved/{cache}", ("epicgameslauncher.exe",))
        add("apps", "Battle.net · кэш браузера", local, "Battle.net/BrowserCaches", ("battle.net.exe", "agent.exe"))
        add("apps", "GOG Galaxy · веб-кэш", self.programdata, "GOG.com/Galaxy/webcache", ("galaxyclient.exe",))
        for cache in ("cache", "media_cache"):
            add("apps", "Telegram · кэш медиа", roaming, f"Telegram Desktop/tdata/user_data/{cache}", ("telegram.exe",))
        for cache in ("Media Cache Files", "Media Cache"):
            add("apps", "Adobe · кэш медиа", roaming, f"Adobe/Common/{cache}", ADOBE)
        add("apps", "pip · кэш пакетов", local, "pip/Cache", ("python.exe", "pip.exe"))
        add("apps", "npm · кэш пакетов", local, "npm-cache", ("node.exe",))
        add("apps", "Yarn · кэш пакетов", local, "Yarn/Cache", ("node.exe",))
        add("apps", "NuGet · HTTP-кэш", local, "NuGet/v3-cache", DOTNET)
        add("apps", "NuGet · кэш плагинов", local, "NuGet/plugins-cache", DOTNET)
        add("apps", "Go · кэш сборки", local, "go-build", ("go.exe",))
        add("apps", "Composer · кэш пакетов", local, "Composer", ("php.exe",))
        add("apps", "Electron · кэш загрузок", local, "electron/Cache", ("node.exe",))
        add("apps", "electron-builder · кэш", local, "electron-builder/Cache", ("node.exe",))
        add("apps", "Unity · кэш пакетов", local, "Unity/cache", ("unity.exe", "unity hub.exe"))
        add("apps", "Cargo · архивы пакетов", self.profile, ".cargo/registry/cache", ("cargo.exe", "rustc.exe"))
        add("apps", "Gradle · кэш сборок", self.profile, ".gradle/caches", ("java.exe", "javaw.exe", "studio64.exe", "idea64.exe"),
            selected=False, details="Загруженные зависимости и результаты сборок Gradle · выбирается вручную. Следующая сборка скачает их заново.")
        self._discover(add)

        add("temp", "Временные файлы пользователя", local, "Temp")
        add("temp", "Временные файлы Windows", windows, "Temp")
        temp = self.temp_root()
        if temp is not None:
            add("temp", "Временные файлы · %TEMP%", temp, "")
        add("temp", "Установщики Squirrel · временные", local, "SquirrelTemp")
        add("temp", "Windows · Prefetch (по выбору)", windows, "Prefetch", pattern="*.pf", selected=False,
            details="Кэш запуска приложений · требуется выбор для очистки. После удаления первые запуски могут быть медленнее; Windows создаст кэш заново.")
        if local is not None:
            for package in self.children(local / "Packages"):
                for relative in ("TempState", "AC/Temp", "AC/INetCache"):
                    if (package / relative).is_dir():
                        add("temp", "Store · " + package.name.split("_")[0], package, relative)

        add("system", "Дампы сбоев приложений", local, "CrashDumps", pattern="*.dmp")
        for base, suffix in ((local, ""), (self.programdata, " · все пользователи")):
            add("system", "Отчёты об ошибках Windows" + suffix, base, "Microsoft/Windows/WER/ReportArchive")
            add("system", "Очередь отчётов об ошибках" + suffix, base, "Microsoft/Windows/WER/ReportQueue")
        add("system", "Windows · мини-дампы", windows, "Minidump", pattern="*.dmp")
        add("system", "Windows · отчёты ядра", windows, "LiveKernelReports", pattern="*.dmp")
        add("system", "Удалённый рабочий стол · кэш", local, "Microsoft/Terminal Server Client/Cache", ("mstsc.exe",))
        add("system", "DirectX · кэш шейдеров", local, "D3DSCache")
        add("system", "NVIDIA · кэш DirectX", local, "NVIDIA/DXCache")
        add("system", "NVIDIA · кэш OpenGL", local, "NVIDIA/GLCache")
        add("system", "NVIDIA · кэш DirectX", self.locallow, "NVIDIA/PerDriverVersion/DXCache")
        add("system", "NVIDIA · кэш OpenGL", self.locallow, "NVIDIA/PerDriverVersion/GLCache")
        add("system", "NVIDIA · кэш шейдеров", local, "NVIDIA Corporation/NV_Cache")
        add("system", "NVIDIA · кэш шейдеров", self.programdata, "NVIDIA Corporation/NV_Cache")
        add("system", "AMD · кэш DirectX", local, "AMD/DxCache")
        add("system", "AMD · кэш DXC", local, "AMD/DxcCache")
        add("system", "AMD · кэш OpenGL", local, "AMD/GLCache")
        add("system", "AMD · кэш Vulkan", local, "AMD/VkCache")
        add("system", "Intel · кэш шейдеров", local, "Intel/ShaderCache")
        add("system", "Центр обновления · загрузки (по выбору)", windows, "SoftwareDistribution/Download", selected=False,
            details="Скачанные обновления Windows · требуется выбор. Незавершённые обновления будут загружены заново.")
        add("system", "Оптимизация доставки (по выбору)", windows,
            "ServiceProfiles/NetworkService/AppData/Local/Microsoft/Windows/DeliveryOptimization/Cache", selected=False,
            details="Кэш раздачи обновлений между компьютерами · требуется выбор. Windows заполнит его заново при необходимости.")
        return targets

    def _discover(self, add):
        """Find caches of apps that embed Chromium (Electron, CEF) and Squirrel update packages."""
        for base in (self.roaming, self.local):
            for folder in self.children(base) if base is not None else []:
                if folder.name.casefold() in NO_DISCOVERY:
                    continue
                processes = process_guess(folder.name)
                for app in (folder, *self.children(folder)):
                    name = folder.name if app == folder else f"{folder.name} / {app.name}"
                    if (app / "Cache" / "Cache_Data").is_dir() or ((app / "Code Cache").is_dir() and (app / "GPUCache").is_dir()):
                        for cache in CHROMIUM_CACHES:
                            add("apps", name + " · кэш", app, cache, processes)
                    if (app / "Crashpad" / "reports").is_dir():
                        add("system", name + " · отчёты о сбоях", app, "Crashpad/reports", processes, pattern="*.dmp")
                if base == self.local and (folder / "Update.exe").is_file() and (folder / "packages").is_dir():
                    add("apps", folder.name + " · пакеты обновлений", folder, "packages", (*process_guess(folder.name), "update.exe"),
                        pattern="*.nupkg", selected=False,
                        details="Полные пакеты обновлений Squirrel · выбираются вручную. Следующее обновление скачает пакет заново.")

    def empty_roots(self) -> list[Path]:
        return [p for p in (self.local, self.roaming, self.locallow) if p is not None]

    def orphan_roots(self) -> list[tuple[Path, str]]:
        """Folders whose direct children are checked for programs that are no longer installed."""
        roots, seen = [], set()
        for path, label in ((self.roaming, "AppData\\Roaming"), (self.local, "AppData\\Local"), (self.locallow, "AppData\\LocalLow"),
                            (self.programdata, "ProgramData"), (self.programfiles, "Program Files"),
                            (self.programfiles86, "Program Files (x86)")):
            if path is not None and os.path.normcase(str(path)) not in seen:
                seen.add(os.path.normcase(str(path)))
                roots.append((path, label))
        return roots
