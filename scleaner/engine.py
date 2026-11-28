from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
import fnmatch
import json
import os
from pathlib import Path
import stat
import threading
import time

from . import leftovers
from .catalog import Catalog, protected_name
from .models import CleanResult, Finding, ScanResult
from .registry import RegistryCleaner
from .safety import absolute, allowed, delete_file, excluded, fingerprint, has_link_ancestor, is_reparse, running_processes
from .storage import Storage

MAX_FINDINGS = 250_000


class Engine:
    def __init__(self, catalog: Catalog | None = None, storage: Storage | None = None, process_provider=None, inventory_provider=None):
        self.catalog = catalog or Catalog()
        self.storage = storage or Storage()
        self.process_provider = process_provider or running_processes
        self.registry = RegistryCleaner(self.storage)
        self.inventory_provider = inventory_provider or (lambda cancel: leftovers.build_inventory(self.catalog, self.registry, cancel))

    def _walk(self, root: Path, cancel, exclusions, notes):
        """Yield (path, cached stat) for regular files below root; links are never entered.

        The stat comes from the directory listing (no extra system call on Windows) and
        lacks inode and link counts: callers stat the files they keep.
        """
        try:
            if not root.exists() or has_link_ancestor(root) or excluded(root, exclusions):
                return
        except OSError as error:
            if len(notes) < 200:
                notes.append(f"Недоступно: {root} ({error.strerror})")
            return
        stack = [str(root)]
        while stack and not cancel.is_set():
            folder = stack.pop()
            try:
                with os.scandir(folder) as entries:
                    for entry in entries:
                        if cancel.is_set():
                            return
                        try:
                            info = entry.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        if is_reparse(info) or excluded(entry.path, exclusions):
                            continue
                        if stat.S_ISDIR(info.st_mode):
                            stack.append(entry.path)
                        elif stat.S_ISREG(info.st_mode):
                            yield entry.path, info
            except OSError as error:
                if len(notes) < 200:
                    notes.append(f"Недоступно: {folder} ({error.strerror})")

    def scan(self, categories, settings, cancel=None, progress=None) -> ScanResult:
        cancel, progress = cancel or threading.Event(), progress or (lambda *args: None)
        result, seen = ScanResult(), set()
        cutoff = time.time() - max(1, settings.get("age_hours", 24)) * 3600
        exclusions = [*settings.get("exclusions", []), str(self.storage.root)]
        processes = self.process_provider()
        targets = [t for t in self.catalog.targets() if t.category in categories]
        for index, target in enumerate(targets):
            if cancel.is_set():
                break
            if target.processes and (processes is None or processes.intersection(target.processes)):
                try:
                    exists = target.root.exists()
                except OSError:
                    exists = True
                if exists:
                    result.notes.append(f"Пропущено: {target.label} — приложение работает или список процессов недоступен.")
                continue
            progress(index, len(targets), target.label)
            for path, info in self._walk(target.root, cancel, exclusions, result.notes):
                # Cheap checks on the cached listing first; only survivors get a real stat.
                if info.st_mtime > cutoff or (target.pattern != "*" and not fnmatch.fnmatch(os.path.basename(path), target.pattern)):
                    continue
                identity = os.path.normcase(path)
                if identity in seen:
                    continue
                try:
                    full = os.stat(path, follow_symlinks=False)
                except OSError:
                    continue
                # Hard links may not release space and can refer to data outside the cache.
                if full.st_nlink > 1 or full.st_mtime > cutoff:
                    continue
                seen.add(identity)
                result.findings.append(Finding(target.category, target.label, path, full.st_size,
                    root=str(target.root), stamp=(full.st_dev, full.st_ino, full.st_size, full.st_mtime_ns),
                    processes=target.processes, selected=target.selected, details=target.details))
                if len(result.findings) >= MAX_FINDINGS:
                    result.notes.append("Достигнут лимит 250 000 объектов. После очистки повторите сканирование.")
                    result.cancelled = cancel.is_set()
                    return result
                if len(result.findings) % 1000 == 0:
                    progress(index, len(targets), f"{target.label} · найдено {len(result.findings):,}")
        if "orphans" in categories and not cancel.is_set():
            progress(0, 0, "Собираем сведения об установленных программах")
            inventory = self.inventory_provider(cancel)
            if inventory is None:
                if not cancel.is_set():
                    result.notes.append("Папки программ: проверка пропущена — список установленных программ прочитан не полностью.")
            else:
                items, notes = leftovers.scan(self.catalog, inventory, cutoff, exclusions, cancel, progress)
                result.findings.extend(items)
                result.notes.extend(notes)
        if "empty" in categories and not cancel.is_set():
            for root in self.catalog.empty_roots():
                for path in self.catalog.children(root):
                    if cancel.is_set():
                        break
                    if protected_name(path.name) or excluded(path, exclusions):
                        continue
                    try:
                        if path.stat().st_mtime <= cutoff and not any(path.iterdir()):
                            result.findings.append(Finding("empty", "Пустая папка приложения", str(path), kind="directory",
                                root=str(root), stamp=fingerprint(path), selected=False,
                                details="Папка пуста; это не доказывает удаление приложения. Проверьте название."))
                    except OSError:
                        pass
        if "registry" in categories and not cancel.is_set():
            items, notes = self.registry.scan(cancel, progress, include_review=bool(settings.get("registry_review", False)))
            result.findings.extend(items)
            result.notes.extend(notes)
        result.notes = list(dict.fromkeys(result.notes))
        result.cancelled = cancel.is_set()
        progress(len(targets), len(targets), "Сканирование завершено")
        return result

    def clean(self, findings, settings, cancel=None, progress=None, *, confirmed_registry_ids=()) -> CleanResult:
        """Delete the selected findings. `confirmed_registry_ids` lists review items the user confirmed."""
        cancel, progress = cancel or threading.Event(), progress or (lambda *args: None)
        chosen = [f for f in findings if f.selected]
        confirmed_registry_ids = frozenset(confirmed_registry_ids)
        result = CleanResult()
        if not chosen:
            return result
        session, history_path = self.storage.new_session()
        result.history_path = str(history_path)
        record = {"id": session, "date": datetime.now(timezone.utc).isoformat(), "status": "running", "requested": len(chosen)}
        # Require a writable audit trail before the first mutation.
        self.storage.write_json(history_path, record)
        targets = {(os.path.normcase(str(absolute(t.root))), t.category): t for t in self.catalog.targets()}
        empty_roots = {absolute(p) for p in self.catalog.empty_roots()}
        exclusions = [*settings.get("exclusions", []), str(self.storage.root)]
        cutoff = time.time() - max(1, settings.get("age_hours", 24)) * 3600
        processes, process_time = self.process_provider(), time.monotonic()
        # Folders of removed programs are re-checked against a fresh list of installed software.
        inventory = self.inventory_provider(cancel) if any(f.kind == "tree" for f in chosen) else None
        completed = set()
        finished_normally = False
        try:
            with history_path.with_suffix(".jsonl").open("a", encoding="utf-8") as audit:
                for index, item in enumerate(chosen):
                    if cancel.is_set():
                        result.cancelled = True
                        break
                    progress(index, len(chosen), item.label)
                    freed = item.size
                    try:
                        identity = (item.kind, item.path, item.registry.get("view") if item.kind == "registry" else None)
                        if identity in completed:
                            raise ValueError("Повторяющийся объект")
                        completed.add(identity)
                        if item.kind == "registry":
                            result.backups.append(self.registry.remove(item, session, allow_unverified=item.id in confirmed_registry_ids))
                        elif item.kind == "tree":
                            if item.id not in confirmed_registry_ids:
                                raise ValueError("Требуется подтверждение, что программа удалена")
                            if inventory is None:
                                raise ValueError("Список установленных программ прочитан не полностью")
                            freed = leftovers.remove(self.catalog, item, inventory, cutoff, exclusions, cancel)
                            result.freed += freed
                        else:
                            path, root = absolute(item.path), absolute(item.root)
                            if not allowed(path, root) or excluded(path, exclusions):
                                raise ValueError("Путь защищён, исключён или содержит ссылку")
                            if item.stamp is None or fingerprint(path) != tuple(item.stamp):
                                raise ValueError("Объект изменился после сканирования")
                            if path.stat().st_mtime > cutoff:
                                raise ValueError("Объект используется недавно")
                            if item.kind == "file":
                                target = targets.get((os.path.normcase(str(root)), item.category))
                                if target is None or not fnmatch.fnmatch(path.name, target.pattern):
                                    raise ValueError("Путь не входит в список разрешённых кэшей")
                                if time.monotonic() - process_time > 1:
                                    processes, process_time = self.process_provider(), time.monotonic()
                                if target.processes and (processes is None or processes.intersection(target.processes)):
                                    raise ValueError("Приложение запущено; закройте его и повторите сканирование")
                                delete_file(path, root, item.stamp)
                                result.freed += item.size
                            elif item.kind == "directory":
                                if root not in empty_roots or path.parent != root or protected_name(path.name):
                                    raise ValueError("Папка защищена")
                                path.rmdir()  # Atomic empty-directory removal; never recursive.
                            else:
                                raise ValueError("Неизвестный тип объекта")
                        result.removed += 1
                        audit.write(json.dumps({"path": item.path, "kind": item.kind, "bytes": freed, "status": "removed",
                            "registry_view": item.registry.get("view"), "user_confirmed_uninstall": item.id in confirmed_registry_ids}, ensure_ascii=False) + "\n")
                    except (OSError, ValueError, KeyError, TypeError) as error:
                        if getattr(error, "backup_path", None):
                            result.backups.append(error.backup_path)
                        result.freed += getattr(error, "freed", 0)  # Part of a folder may already be gone.
                        result.skipped += 1
                        if len(result.errors) < 1000:
                            result.errors.append(f"{item.path}: {error}")
                        audit.write(json.dumps({"path": item.path, "status": "skipped", "reason": str(error)}, ensure_ascii=False) + "\n")
                    audit.flush()
            finished_normally = True
        finally:
            record.update(asdict(result))
            record["status"] = "cancelled" if result.cancelled else "complete" if finished_normally else "failed"
            self.storage.write_json(history_path, record)
        progress(len(chosen), len(chosen), "Очистка завершена")
        return result

    def large_files(self, root, settings, cancel=None, progress=None) -> ScanResult:
        cancel, progress = cancel or threading.Event(), progress or (lambda *args: None)
        root, result = absolute(root), ScanResult()
        if not root.is_dir() or has_link_ancestor(root):
            raise ValueError("Выберите доступную папку без символических ссылок")
        threshold = max(10, settings.get("large_mb", 500)) * 1024 * 1024
        for index, (path, info) in enumerate(self._walk(root, cancel, settings.get("exclusions", []), result.notes)):
            try:
                # Listings keep a stale size for files open for writing (e.g. a running VM disk).
                info = os.stat(path, follow_symlinks=False)
            except OSError:
                continue
            if info.st_size >= threshold:
                result.findings.append(Finding("large", os.path.basename(path), path, info.st_size, kind="large", selected=False,
                                               details="Обзор места на диске · откройте расположение файла для управления"))
            if index % 500 == 0:
                progress(0, 0, f"Проверено файлов: {index:,}")
            if len(result.findings) >= MAX_FINDINGS:
                result.notes.append("Достигнут лимит результатов. Выберите папку меньшего размера.")
                break
        result.findings.sort(key=lambda f: f.size, reverse=True)
        result.cancelled = cancel.is_set()
        return result
