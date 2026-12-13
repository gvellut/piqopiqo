"""Unified background manager for EXIF extraction, EXIF writing and thumbnails.

All background work runs in multiprocessing worker processes and results are applied
on the Qt thread via signals.
"""

from __future__ import annotations

import logging
import multiprocessing
import os
from pathlib import Path
import queue
import shutil
import time

from attrs import define
from PySide6.QtCore import QObject, QTimer, Signal

from piqopiqo.cache_paths import ensure_thumb_dir
from piqopiqo.metadata.db_fields import DBFields
from piqopiqo.metadata.metadata_db import MetadataDBManager, MetadataDBUnavailableError
from piqopiqo.ssf.settings_state import (
    RuntimeSettingKey,
    UserSettingKey,
    get_effective_exif_panel_field_keys,
    get_runtime_setting,
    get_user_setting,
)
from piqopiqo.storage import StorageWriteFault, storage_fault_from_payload

from . import media_worker

logger = logging.getLogger(__name__)

COMBINED_MAX_RETRIES = 4

FileFingerprint = tuple[int, int, int, int]


def _file_fingerprint(file_path: str) -> FileFingerprint:
    stat = os.stat(file_path)
    return (
        int(getattr(stat, "st_mtime_ns", 0)),
        int(getattr(stat, "st_size", 0)),
        int(getattr(stat, "st_dev", 0)),
        int(getattr(stat, "st_ino", 0)),
    )


def _unique_field_keys(field_keys: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for key in field_keys:
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(key)
    return out


def _metadata_has_preservable_values(metadata: dict) -> bool:
    for field in (
        DBFields.TITLE,
        DBFields.DESCRIPTION,
        DBFields.LATITUDE,
        DBFields.LONGITUDE,
        DBFields.KEYWORDS,
        DBFields.TIME_TAKEN,
        DBFields.LABEL,
        *DBFields.MANUAL_LENS_FIELDS,
    ):
        if metadata.get(field) not in (None, "", []):
            return True

    orientation = metadata.get(DBFields.ORIENTATION)
    if orientation in (None, ""):
        return False
    try:
        return int(orientation) not in (0, 1)
    except (TypeError, ValueError):
        return True


@define
class _FileInfo:
    file_path: str
    source_folder: str
    thumb_dir: str
    base_name: str

    @property
    def embedded_cache_path(self) -> str:
        return str(Path(self.thumb_dir) / "embedded" / f"{self.base_name}.jpg")

    @property
    def hq_cache_path(self) -> str:
        return str(Path(self.thumb_dir) / "hq" / f"{self.base_name}.jpg")

    @property
    def legacy_embedded_cache_path(self) -> str:
        return str(Path(self.thumb_dir) / f"{self.base_name}_embedded.jpg")

    @property
    def legacy_hq_cache_path(self) -> str:
        return str(Path(self.thumb_dir) / f"{self.base_name}_hq.jpg")


@define
class _CombinedNeed:
    want_embedded: bool = False
    want_editable: bool = False
    want_panel: bool = False
    force: bool = False
    allow_empty_editable: bool = False
    retry_count: int = 0


@define
class _HQNeed:
    force: bool = False
    retry_count: int = 0


@define
class _StableRefreshNeed:
    want_embedded: bool = False
    want_editable: bool = False
    want_panel: bool = False
    want_hq: bool = False
    force: bool = False
    allow_empty_editable: bool = False
    retry_count: int = 0
    fingerprint: FileFingerprint | None = None
    stable_since: float = 0.0


@define
class _Worker:
    process: multiprocessing.Process
    task_queue: multiprocessing.Queue
    busy: bool = False
    current_task_id: int | None = None


@define(frozen=True)
class FolderPrimingResult:
    cached_editable_metadata: dict[str, dict]
    missing_editable_paths: set[str]


@define(frozen=True)
class _FolderPrimingSnapshot:
    cached_editable_metadata: dict[str, dict]
    complete_exif_paths: set[str]
    embedded_names: set[str]
    hq_names: set[str]


class MediaManager(QObject):
    """Manages EXIF extraction, embedded preview extraction and thumbnail generation."""

    # Thumbnail signals
    # file_path, thumb_type, cache_path, replaces_cache
    thumb_ready = Signal(str, str, str, bool)
    thumb_progress_updated = Signal(int, int)  # completed, total

    # Editable metadata (EXIF_TO_DB_MAPPING) signals
    editable_ready = Signal(str, dict)  # file_path, metadata
    editable_terminal = Signal(str, bool)  # file_path, success
    exif_progress_updated = Signal(int, int)  # completed, total

    # EXIF panel fields signals
    panel_fields_ready = Signal(str, dict)  # file_path, key->value|None

    # Errors / completion
    all_completed = Signal()
    storage_full = Signal(object)  # StorageWriteFault

    # EXIF write signals (Save EXIF dialog)
    write_progress = Signal(int, int)  # completed, total
    write_file_completed = Signal(str, bool, str)  # file_path, success, error_message
    write_all_completed = Signal()

    def __init__(self, db_manager: MetadataDBManager, parent=None):
        super().__init__(parent)
        self._db_manager = db_manager

        self._ctx = multiprocessing.get_context("spawn")
        self._result_queue: multiprocessing.Queue = self._ctx.Queue()
        self._workers: list[_Worker] = []
        self._next_task_id = 1

        self._file_infos: dict[str, _FileInfo] = {}
        self._visible_paths: set[str] = set()
        self._visible_order: list[str] = []

        self._thumb_done: set[str] = set()
        self._editable_done: set[str] = set()

        self._thumb_total = 0
        self._thumb_completed = 0
        self._exif_total = 0
        self._exif_completed = 0

        self._thumb_errors: dict[str, str] = {}
        self._exif_errors: dict[str, str] = {}
        self._storage_full_reported = False
        self._processing_paused = False

        # Pending tasks
        self._pending_combined_visible: dict[str, _CombinedNeed] = {}
        self._pending_combined_other: dict[str, _CombinedNeed] = {}
        self._pending_hq_visible: dict[str, _HQNeed] = {}
        self._pending_hq_other: dict[str, _HQNeed] = {}
        self._pending_stable_refreshes: dict[str, _StableRefreshNeed] = {}

        # In-flight tasks
        self._in_flight: dict[int, _Worker] = {}
        self._in_flight_files: set[str] = set()
        self._deferred_combined: dict[str, _CombinedNeed] = {}
        self._in_flight_hq_files: set[str] = set()
        self._deferred_hq: dict[str, _HQNeed] = {}

        # EXIF panel field keys
        self._panel_field_keys: list[str] = _unique_field_keys(
            get_effective_exif_panel_field_keys()
        )

        # EXIF writing state
        self._write_total = 0
        self._write_completed = 0
        self._write_stopped = False
        self._pending_write_items: list[dict] = []

        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(50)
        self._tick_timer.timeout.connect(self._tick)
        self._tick_timer.start()

        self._ensure_min_idle_workers()

    # -------------------------------------------------------------------------
    # Public API
    # -------------------------------------------------------------------------

    def reset_for_folder(
        self, file_paths: list[str], source_folders: list[str]
    ) -> FolderPrimingResult:
        """Reset internal state for a new folder."""
        self._file_infos.clear()
        self._visible_paths.clear()
        self._visible_order.clear()

        self._thumb_done.clear()
        self._editable_done.clear()
        self._thumb_errors.clear()
        self._exif_errors.clear()
        self._storage_full_reported = False

        self._pending_combined_visible.clear()
        self._pending_combined_other.clear()
        self._pending_hq_visible.clear()
        self._pending_hq_other.clear()
        self._pending_stable_refreshes.clear()
        self._in_flight_files.clear()
        self._deferred_combined.clear()
        self._in_flight_hq_files.clear()
        self._deferred_hq.clear()

        self._thumb_total = len(file_paths)
        self._thumb_completed = 0
        self._exif_total = len(file_paths)
        self._exif_completed = 0

        self._panel_field_keys = _unique_field_keys(
            get_effective_exif_panel_field_keys()
        )

        registered_folders = list(
            dict.fromkeys([
                *source_folders,
                *(os.path.dirname(file_path) for file_path in file_paths),
            ])
        )
        thumb_dirs = {
            folder: str(ensure_thumb_dir(folder)) for folder in registered_folders
        }
        infos_by_folder: dict[str, list[_FileInfo]] = {
            folder: [] for folder in registered_folders
        }

        for file_path in file_paths:
            source_folder = os.path.dirname(file_path)
            base_name = os.path.splitext(os.path.basename(file_path))[0]
            info = _FileInfo(
                file_path=file_path,
                source_folder=source_folder,
                thumb_dir=thumb_dirs[source_folder],
                base_name=base_name,
            )
            self._file_infos[file_path] = info
            infos_by_folder[source_folder].append(info)

        snapshots = {
            folder: self._build_folder_priming_snapshot(folder, infos)
            for folder, infos in infos_by_folder.items()
            if infos
        }

        self.thumb_progress_updated.emit(self._thumb_completed, self._thumb_total)
        self.exif_progress_updated.emit(self._exif_completed, self._exif_total)

        # Prime from DB / caches and queue missing work (initially non-visible).
        return self._prime_and_queue_initial(file_paths, snapshots=snapshots)

    def add_files(self, file_paths: list[str]) -> None:
        """Register new files and enqueue processing for them."""
        added: list[str] = []

        for file_path in file_paths:
            if file_path in self._file_infos:
                continue

            source_folder = os.path.dirname(file_path)
            thumb_dir = str(ensure_thumb_dir(source_folder))
            base_name = os.path.splitext(os.path.basename(file_path))[0]
            self._file_infos[file_path] = _FileInfo(
                file_path=file_path,
                source_folder=source_folder,
                thumb_dir=thumb_dir,
                base_name=base_name,
            )
            added.append(file_path)

        if not added:
            return

        self._thumb_total += len(added)
        self._exif_total += len(added)

        self._prime_and_queue_initial(added)

    def remove_files(self, file_paths: list[str]) -> None:
        """Unregister files and drop any pending work for them."""
        removed = 0
        for file_path in file_paths:
            if file_path not in self._file_infos:
                continue

            removed += 1
            self._file_infos.pop(file_path, None)

            self._visible_paths.discard(file_path)
            if file_path in self._visible_order:
                self._visible_order = [p for p in self._visible_order if p != file_path]

            self._pending_combined_visible.pop(file_path, None)
            self._pending_combined_other.pop(file_path, None)
            self._pending_hq_visible.pop(file_path, None)
            self._pending_hq_other.pop(file_path, None)
            self._pending_stable_refreshes.pop(file_path, None)

            self._in_flight_files.discard(file_path)
            self._deferred_combined.pop(file_path, None)
            self._in_flight_hq_files.discard(file_path)
            self._deferred_hq.pop(file_path, None)

            if file_path in self._thumb_done:
                self._thumb_done.remove(file_path)
                self._thumb_completed = max(0, self._thumb_completed - 1)
            if file_path in self._editable_done:
                self._editable_done.remove(file_path)
                self._exif_completed = max(0, self._exif_completed - 1)

            self._thumb_errors.pop(file_path, None)
            self._exif_errors.pop(file_path, None)

        if removed <= 0:
            return

        self._thumb_total = max(0, self._thumb_total - removed)
        self._exif_total = max(0, self._exif_total - removed)

        self.thumb_progress_updated.emit(self._thumb_completed, self._thumb_total)
        self.exif_progress_updated.emit(self._exif_completed, self._exif_total)

    def update_visible(self, visible_paths_in_order: list[str]) -> None:
        """Update visible items so the scheduler can prioritize them."""
        new_visible = {p for p in visible_paths_in_order if p in self._file_infos}
        self._visible_paths = new_visible
        self._visible_order = [p for p in visible_paths_in_order if p in new_visible]

        self._rebalance_pending_priorities()

    def refresh_exif_field_keys(self, field_keys: list[str]) -> None:
        """Update the EXIF panel field list and backfill missing keys.

        For each photo, this will:
        - delete removed keys from the DB
        - queue extraction if any new key is missing
        """
        new_keys = _unique_field_keys(field_keys)

        old_keys = set(self._panel_field_keys)
        removed = sorted(old_keys - set(new_keys))

        self._panel_field_keys = new_keys

        for file_path, info in list(self._file_infos.items()):
            db = self._db_manager.get_db_for_folder(info.source_folder)
            if removed:
                try:
                    db.delete_exif_fields(file_path, keys=removed)
                except Exception:
                    pass

            if not db.has_exif_fields(file_path, self._panel_field_keys):
                self._queue_combined(
                    file_path,
                    want_panel=True,
                    to_visible=file_path in self._visible_paths,
                )

    def ensure_panel_fields_loaded_from_db(self, file_paths: list[str]) -> None:
        """Load EXIF panel fields from DB for the given files (no exiftool)."""
        for file_path in file_paths:
            info = self._file_infos.get(file_path)
            if info is None:
                continue

            db = self._db_manager.get_db_for_folder(info.source_folder)
            if not db.has_exif_fields(file_path, self._panel_field_keys):
                self._queue_combined(
                    file_path,
                    want_panel=True,
                    to_visible=file_path in self._visible_paths,
                )
                continue

            stored = db.get_exif_fields(file_path, self._panel_field_keys) or {}
            complete = {k: stored.get(k) for k in self._panel_field_keys}
            self.panel_fields_ready.emit(file_path, complete)

    def _is_lowres_only_mode(self) -> bool:
        return bool(get_runtime_setting(RuntimeSettingKey.GRID_LOWRES_ONLY))

    def request_thumbnail(self, file_path: str) -> None:
        """Ensure a thumbnail is available for a file, prioritizing if visible."""
        info = self._file_infos.get(file_path)
        if info is None:
            return

        self._migrate_legacy_thumbs(info)
        lowres_only = self._is_lowres_only_mode()

        # Fast-path: cache exists.
        if (not lowres_only) and os.path.exists(info.hq_cache_path):
            self.thumb_ready.emit(file_path, "hq", info.hq_cache_path, False)
            self._mark_thumb_done(file_path)
            return

        if os.path.exists(info.embedded_cache_path):
            self.thumb_ready.emit(
                file_path, "embedded", info.embedded_cache_path, False
            )
            self._mark_thumb_done(file_path)
            # Still generate HQ later if missing.
            if (not lowres_only) and (not os.path.exists(info.hq_cache_path)):
                self._queue_hq(file_path, to_visible=file_path in self._visible_paths)
            return

        self._queue_combined(
            file_path,
            want_embedded=True,
            to_visible=True,
        )

    def regenerate_thumbnails(self, file_paths: list[str]) -> None:
        """Atomically regenerate thumbnails while retaining valid cached previews."""
        for file_path in file_paths:
            info = self._file_infos.get(file_path)
            if info is None:
                continue

            self._migrate_legacy_thumbs(info)
            self._queue_stable_refresh(
                file_path,
                want_embedded=True,
                want_hq=not self._is_lowres_only_mode(),
                force=True,
            )

    def refresh_files(self, file_paths: list[str]) -> None:
        """Refresh existing files after an on-disk change.

        The last valid thumbnail remains available while the source file is
        checked for stability and replacement work is queued for:
        - editable metadata, only if no preservable DB metadata exists yet
        - EXIF panel fields
        - embedded thumbnail extraction
        - HQ thumbnail generation
        """
        for file_path in file_paths:
            info = self._file_infos.get(file_path)
            if info is None:
                continue

            self._migrate_legacy_thumbs(info)

            if file_path in self._thumb_done:
                self._thumb_done.remove(file_path)
                self._thumb_completed = max(0, self._thumb_completed - 1)
                self.thumb_progress_updated.emit(
                    self._thumb_completed, self._thumb_total
                )

            self._queue_stable_refresh(
                file_path,
                want_embedded=True,
                want_editable=self._should_refresh_editable_metadata(file_path, info),
                want_panel=True,
                want_hq=not self._is_lowres_only_mode(),
                force=True,
            )

    def _queue_stable_refresh(
        self,
        file_path: str,
        *,
        want_embedded: bool = False,
        want_editable: bool = False,
        want_panel: bool = False,
        want_hq: bool = False,
        force: bool = False,
        allow_empty_editable: bool = False,
        retry_count: int = 0,
    ) -> None:
        if file_path not in self._file_infos:
            return

        try:
            fingerprint = _file_fingerprint(file_path)
        except OSError:
            return

        now = time.monotonic()
        need = self._pending_stable_refreshes.get(file_path)
        if need is None:
            need = _StableRefreshNeed(
                fingerprint=fingerprint,
                stable_since=now,
            )
        elif need.fingerprint != fingerprint:
            need.fingerprint = fingerprint
            need.stable_since = now

        need.want_embedded = need.want_embedded or want_embedded
        need.want_editable = need.want_editable or want_editable
        need.want_panel = need.want_panel or want_panel
        need.want_hq = need.want_hq or want_hq
        need.force = need.force or force
        need.allow_empty_editable = need.allow_empty_editable or allow_empty_editable
        need.retry_count = max(need.retry_count, int(retry_count))
        self._pending_stable_refreshes[file_path] = need

        if self._media_file_stability_delay_s() <= 0:
            self._pending_stable_refreshes.pop(file_path, None)
            self._dispatch_stable_refresh(file_path, need)

    def _media_file_stability_delay_s(self) -> float:
        delay_ms = int(
            get_runtime_setting(RuntimeSettingKey.MEDIA_FILE_STABILITY_DELAY_MS)
        )
        return max(0, delay_ms) / 1000.0

    def _process_stable_refreshes(self) -> None:
        if not self._pending_stable_refreshes:
            return

        now = time.monotonic()
        delay_s = self._media_file_stability_delay_s()
        ready: list[tuple[str, _StableRefreshNeed]] = []
        for file_path, need in list(self._pending_stable_refreshes.items()):
            if file_path not in self._file_infos:
                self._pending_stable_refreshes.pop(file_path, None)
                continue
            try:
                fingerprint = _file_fingerprint(file_path)
            except OSError:
                self._pending_stable_refreshes.pop(file_path, None)
                continue

            if need.fingerprint != fingerprint:
                need.fingerprint = fingerprint
                need.stable_since = now
                continue
            if now - need.stable_since < delay_s:
                continue

            self._pending_stable_refreshes.pop(file_path, None)
            ready.append((file_path, need))

        for file_path, need in ready:
            self._dispatch_stable_refresh(file_path, need)

    def _dispatch_stable_refresh(
        self, file_path: str, need: _StableRefreshNeed
    ) -> None:
        if need.want_embedded or need.want_editable or need.want_panel:
            self._queue_combined(
                file_path,
                want_embedded=need.want_embedded,
                want_editable=need.want_editable,
                want_panel=need.want_panel,
                to_visible=file_path in self._visible_paths,
                force=need.force,
                allow_empty_editable=need.allow_empty_editable,
                retry_count=need.retry_count,
            )
        if need.want_hq:
            self._queue_hq(
                file_path,
                to_visible=file_path in self._visible_paths,
                force=need.force,
                retry_count=need.retry_count,
            )

    def _should_refresh_editable_metadata(
        self, file_path: str, info: _FileInfo
    ) -> bool:
        db = self._db_manager.get_db_for_folder(info.source_folder)
        try:
            metadata = db.get_metadata(file_path)
        except MetadataDBUnavailableError:
            return False
        return metadata is None or not _metadata_has_preservable_values(metadata)

    def reload_exif(self, file_paths: list[str]) -> None:
        """Re-read EXIF for editable + panel fields and overwrite DB values."""
        for file_path in file_paths:
            self._queue_combined(
                file_path,
                want_editable=True,
                want_panel=True,
                to_visible=file_path in self._visible_paths,
                force=True,
                allow_empty_editable=True,
            )

    def editable_metadata_is_ready(self, file_paths: list[str]) -> bool:
        """Whether editable reads finished, including photos with no stored values."""
        for path in file_paths:
            if path not in self._editable_done or path in self._exif_errors:
                return False
            if path in self._in_flight_files:
                return False
            for pending in (
                self._pending_combined_visible,
                self._pending_combined_other,
                self._deferred_combined,
                self._pending_stable_refreshes,
            ):
                need = pending.get(path)
                if need is not None and need.want_editable:
                    return False
        return True

    # --- EXIF writing (Save EXIF dialog) ---

    def write_exif(self, items: list[tuple[str, dict]]) -> None:
        self._write_total = len(items)
        self._write_completed = 0
        self._write_stopped = False

        self._pending_write_items = [
            {"file_path": file_path, "tags": tags} for file_path, tags in items
        ]

        self.write_progress.emit(self._write_completed, self._write_total)

    def stop_write(self) -> None:
        self._write_stopped = True
        self._pending_write_items.clear()

    def get_write_progress(self) -> tuple[int, int]:
        return self._write_completed, self._write_total

    # -------------------------------------------------------------------------
    # Errors / progress
    # -------------------------------------------------------------------------

    def get_thumb_errors(self) -> dict[str, str]:
        return self._thumb_errors.copy()

    def get_exif_errors(self) -> dict[str, str]:
        return self._exif_errors.copy()

    def has_errors(self) -> bool:
        return bool(self._thumb_errors or self._exif_errors)

    # -------------------------------------------------------------------------
    # Shutdown
    # -------------------------------------------------------------------------

    def stop(
        self, timeout_s: float | None = None, *, discard_results: bool = False
    ) -> None:
        """Stop workers, optionally retiring their results before cache cleanup."""
        self._tick_timer.stop()
        self._pending_stable_refreshes.clear()

        deadline = None
        if timeout_s is not None:
            deadline = time.monotonic() + max(0.0, float(timeout_s))

        for worker in list(self._workers):
            try:
                worker.task_queue.put({"kind": "stop"}, block=False)
            except Exception:
                pass

        for worker in list(self._workers):
            try:
                remaining = None
                if deadline is not None:
                    remaining = max(0.0, deadline - time.monotonic())
                worker.process.join(timeout=remaining)
            except Exception:
                pass

        for worker in list(self._workers):
            if worker.process.is_alive():
                try:
                    worker.process.terminate()
                except Exception:
                    pass
                try:
                    worker.process.join(timeout=1.0)
                except Exception:
                    pass

        self._workers.clear()
        if discard_results:
            self._in_flight.clear()
            self._result_queue.close()
            self._result_queue.cancel_join_thread()
            self._result_queue = self._ctx.Queue()

    def pause_processing(self) -> None:
        self._processing_paused = True
        if not self._tick_timer.isActive():
            self._tick_timer.start()

    def resume_processing(self) -> None:
        self._processing_paused = False
        if not self._tick_timer.isActive():
            self._tick_timer.start()

    def clear_storage_full_fault(self) -> None:
        """Allow a later storage-full incident to be reported after recovery."""
        self._storage_full_reported = False

    # -------------------------------------------------------------------------
    # Internal: priming & queueing
    # -------------------------------------------------------------------------

    def _migrate_legacy_thumbs(self, info: _FileInfo) -> None:
        """Best-effort migration from legacy thumb naming to split folders."""
        candidates = [
            (info.legacy_embedded_cache_path, info.embedded_cache_path),
            (info.legacy_hq_cache_path, info.hq_cache_path),
        ]
        for legacy_path, new_path in candidates:
            try:
                if os.path.exists(new_path) or not os.path.exists(legacy_path):
                    continue

                Path(new_path).parent.mkdir(parents=True, exist_ok=True)
                try:
                    Path(legacy_path).rename(new_path)
                except OSError:
                    shutil.copy2(legacy_path, new_path)
            except Exception:
                continue

    @staticmethod
    def _scan_jpg_names(directory: str | Path) -> set[str]:
        try:
            with os.scandir(directory) as entries:
                return {entry.name for entry in entries if entry.name.endswith(".jpg")}
        except OSError:
            return set()

    @staticmethod
    def _migrate_known_legacy_thumb(legacy_path: str, new_path: str) -> bool:
        try:
            try:
                Path(legacy_path).rename(new_path)
            except OSError:
                shutil.copy2(legacy_path, new_path)
        except Exception:
            return False
        return True

    def _build_folder_priming_snapshot(
        self,
        source_folder: str,
        infos: list[_FileInfo],
    ) -> _FolderPrimingSnapshot:
        thumb_dir = Path(infos[0].thumb_dir)
        legacy_names = self._scan_jpg_names(thumb_dir)
        embedded_names = self._scan_jpg_names(thumb_dir / "embedded")
        hq_names = self._scan_jpg_names(thumb_dir / "hq")

        for info in infos:
            cache_name = f"{info.base_name}.jpg"
            legacy_embedded_name = f"{info.base_name}_embedded.jpg"
            if (
                cache_name not in embedded_names
                and legacy_embedded_name in legacy_names
                and self._migrate_known_legacy_thumb(
                    info.legacy_embedded_cache_path,
                    info.embedded_cache_path,
                )
            ):
                embedded_names.add(cache_name)

            legacy_hq_name = f"{info.base_name}_hq.jpg"
            if (
                cache_name not in hq_names
                and legacy_hq_name in legacy_names
                and self._migrate_known_legacy_thumb(
                    info.legacy_hq_cache_path,
                    info.hq_cache_path,
                )
            ):
                hq_names.add(cache_name)

        db = self._db_manager.get_db_for_folder(source_folder)
        complete_exif_paths = (
            db.get_paths_with_exif_fields(self._panel_field_keys)
            if self._panel_field_keys
            else {info.file_path for info in infos}
        )
        return _FolderPrimingSnapshot(
            cached_editable_metadata=db.get_all_metadata(),
            complete_exif_paths=complete_exif_paths,
            embedded_names=embedded_names,
            hq_names=hq_names,
        )

    def _prime_and_queue_initial(
        self,
        file_paths: list[str],
        *,
        snapshots: dict[str, _FolderPrimingSnapshot] | None = None,
    ) -> FolderPrimingResult:
        cached_editable_metadata: dict[str, dict] = {}
        missing_editable_paths: set[str] = set()

        for file_path in file_paths:
            info = self._file_infos.get(file_path)
            if info is None:
                continue

            snapshot = (
                snapshots.get(info.source_folder) if snapshots is not None else None
            )
            if snapshot is None:
                self._migrate_legacy_thumbs(info)
                db = self._db_manager.get_db_for_folder(info.source_folder)
                meta = db.get_metadata(file_path)
                has_panel_fields = db.has_exif_fields(file_path, self._panel_field_keys)
                has_embedded = os.path.exists(info.embedded_cache_path)
                has_hq = os.path.exists(info.hq_cache_path)
            else:
                meta = snapshot.cached_editable_metadata.get(file_path)
                has_panel_fields = file_path in snapshot.complete_exif_paths
                cache_name = f"{info.base_name}.jpg"
                has_embedded = cache_name in snapshot.embedded_names
                has_hq = cache_name in snapshot.hq_names

            if meta is not None and _metadata_has_preservable_values(meta):
                self._editable_done.add(file_path)
                self._exif_completed += 1
                cached_editable_metadata[file_path] = dict(meta)
            else:
                missing_editable_paths.add(file_path)
                self._queue_combined(file_path, want_editable=True)

            # Panel fields (stored in DB as key/value)
            if not has_panel_fields:
                self._queue_combined(file_path, want_panel=True)

            # Thumbnails
            lowres_only = self._is_lowres_only_mode()
            if lowres_only:
                if has_embedded:
                    self._thumb_done.add(file_path)
                    self._thumb_completed += 1
                else:
                    self._queue_combined(file_path, want_embedded=True)
            else:
                if has_hq:
                    self._thumb_done.add(file_path)
                    self._thumb_completed += 1
                elif has_embedded:
                    self._thumb_done.add(file_path)
                    self._thumb_completed += 1
                    self._queue_hq(file_path)
                else:
                    self._queue_combined(file_path, want_embedded=True)

                # If we want HQ thumbnails for everything, queue missing HQ.
                if not has_hq:
                    self._queue_hq(file_path)

        self.thumb_progress_updated.emit(self._thumb_completed, self._thumb_total)
        self.exif_progress_updated.emit(self._exif_completed, self._exif_total)
        return FolderPrimingResult(
            cached_editable_metadata=cached_editable_metadata,
            missing_editable_paths=missing_editable_paths,
        )

    def _queue_combined(
        self,
        file_path: str,
        *,
        want_embedded: bool = False,
        want_editable: bool = False,
        want_panel: bool = False,
        to_visible: bool = False,
        force: bool = False,
        allow_empty_editable: bool = False,
        retry_count: int = 0,
    ) -> None:
        if file_path not in self._file_infos:
            return

        if file_path in self._in_flight_files:
            need = self._deferred_combined.get(file_path) or _CombinedNeed()
            need.want_embedded = need.want_embedded or want_embedded
            need.want_editable = need.want_editable or want_editable
            need.want_panel = need.want_panel or want_panel
            need.force = need.force or force
            need.allow_empty_editable = (
                need.allow_empty_editable or allow_empty_editable
            )
            need.retry_count = max(need.retry_count, int(retry_count))
            self._deferred_combined[file_path] = need
            return

        if to_visible or file_path in self._visible_paths:
            target = self._pending_combined_visible
            other = self._pending_combined_other
        else:
            target = self._pending_combined_other
            other = self._pending_combined_visible

        need = target.get(file_path) or other.pop(file_path, None) or _CombinedNeed()
        need.want_embedded = need.want_embedded or want_embedded
        need.want_editable = need.want_editable or want_editable
        need.want_panel = need.want_panel or want_panel
        need.force = need.force or force
        need.allow_empty_editable = need.allow_empty_editable or allow_empty_editable
        need.retry_count = max(need.retry_count, int(retry_count))

        target[file_path] = need

    def _queue_hq(
        self,
        file_path: str,
        *,
        to_visible: bool = False,
        force: bool = False,
        retry_count: int = 0,
    ) -> None:
        if self._is_lowres_only_mode():
            return

        if file_path not in self._file_infos:
            return

        if file_path in self._in_flight_hq_files:
            need = self._deferred_hq.get(file_path) or _HQNeed()
            need.force = need.force or force
            need.retry_count = max(need.retry_count, int(retry_count))
            self._deferred_hq[file_path] = need
            return

        if to_visible or file_path in self._visible_paths:
            target = self._pending_hq_visible
            other = self._pending_hq_other
        else:
            target = self._pending_hq_other
            other = self._pending_hq_visible

        need = target.get(file_path) or other.pop(file_path, None) or _HQNeed()
        need.force = need.force or force
        need.retry_count = max(need.retry_count, int(retry_count))
        target[file_path] = need

    def _rebalance_pending_priorities(self) -> None:
        # Combined
        for file_path in list(self._pending_combined_other.keys()):
            if file_path in self._visible_paths:
                self._pending_combined_visible[file_path] = (
                    self._pending_combined_other.pop(file_path)
                )
        for file_path in list(self._pending_combined_visible.keys()):
            if file_path not in self._visible_paths:
                self._pending_combined_other[file_path] = (
                    self._pending_combined_visible.pop(file_path)
                )

        # HQ thumbs
        for file_path in list(self._pending_hq_other):
            if file_path in self._visible_paths:
                self._pending_hq_visible[file_path] = self._pending_hq_other.pop(
                    file_path
                )
        for file_path in list(self._pending_hq_visible):
            if file_path not in self._visible_paths:
                self._pending_hq_other[file_path] = self._pending_hq_visible.pop(
                    file_path
                )

    # -------------------------------------------------------------------------
    # Internal: worker management & scheduler
    # -------------------------------------------------------------------------

    def _ensure_min_idle_workers(self) -> None:
        while len(self._workers) < max(
            1, int(get_runtime_setting(RuntimeSettingKey.MIN_IDLE_WORKERS))
        ):
            self._spawn_worker()

    def _spawn_worker(self) -> None:
        task_q: multiprocessing.Queue = self._ctx.Queue()
        proc = self._ctx.Process(
            target=media_worker.worker_main,
            args=(task_q, self._result_queue),
            daemon=True,
        )
        proc.start()
        self._workers.append(_Worker(process=proc, task_queue=task_q))

    def _stop_extra_idle_workers(self) -> None:
        min_idle = max(1, int(get_runtime_setting(RuntimeSettingKey.MIN_IDLE_WORKERS)))
        if len(self._workers) <= min_idle:
            return

        if self._has_pending_work():
            return

        idle_workers = [w for w in self._workers if not w.busy]
        while len(self._workers) > min_idle and idle_workers:
            worker = idle_workers.pop()
            try:
                worker.task_queue.put({"kind": "stop"}, block=False)
            except Exception:
                pass
            try:
                worker.process.join(timeout=0.2)
            except Exception:
                pass
            try:
                self._workers.remove(worker)
            except ValueError:
                pass

    def _has_pending_work(self) -> bool:
        return bool(
            self._pending_write_items
            or self._pending_combined_visible
            or self._pending_combined_other
            or self._pending_hq_visible
            or self._pending_hq_other
            or self._pending_stable_refreshes
        )

    def _get_idle_worker(self) -> _Worker | None:
        for worker in self._workers:
            if not worker.busy and worker.process.is_alive():
                return worker
        return None

    def _tick(self) -> None:
        self._drain_results()
        self._process_stable_refreshes()
        if not self._processing_paused:
            self._schedule_work()
            self._stop_extra_idle_workers()
            self._ensure_min_idle_workers()

    def _drain_results(self) -> None:
        while True:
            try:
                result = self._result_queue.get_nowait()
            except queue.Empty:
                break

            task_id = int(result.get("task_id", -1))
            worker = self._in_flight.pop(task_id, None)
            if worker is not None:
                worker.busy = False
                worker.current_task_id = None

            kind = result.get("kind")
            if kind == "combined":
                self._handle_combined_result(result)
            elif kind == "hq_thumb":
                self._handle_hq_result(result)
            elif kind == "write_exif":
                self._handle_write_result(result)

        if not self._has_pending_work() and not any(w.busy for w in self._workers):
            self.all_completed.emit()

    def _schedule_work(self) -> None:
        if self._processing_paused:
            return

        # Scale workers up if there's backpressure.
        if self._has_pending_work() and self._get_idle_worker() is None:
            max_workers = int(get_runtime_setting(RuntimeSettingKey.MAX_WORKERS))
            if len(self._workers) < max_workers:
                self._spawn_worker()

        while True:
            worker = self._get_idle_worker()
            if worker is None:
                break

            task = self._pop_next_task()
            if task is None:
                break

            task_id = int(task["task_id"])
            try:
                worker.task_queue.put(task, block=False)
            except Exception:
                break

            worker.busy = True
            worker.current_task_id = task_id
            self._in_flight[task_id] = worker

    def _pop_next_task(self) -> dict | None:
        # Highest priority: user-initiated EXIF writes.
        if self._pending_write_items and not self._write_stopped:
            batch_size = int(
                get_runtime_setting(RuntimeSettingKey.MAX_EXIFTOOLS_IMAGE_BATCH)
            )
            batch = self._pending_write_items[:batch_size]
            self._pending_write_items = self._pending_write_items[batch_size:]

            return {
                "task_id": self._new_task_id(),
                "kind": "write_exif",
                "exiftool_path": get_user_setting(UserSettingKey.EXIFTOOL_PATH),
                "items": batch,
            }

        combined_need = self._pop_combined_batch(visible=True)
        if combined_need is not None:
            return combined_need

        if self._pending_hq_visible:
            popped = self._pop_hq_in_visible_order(self._pending_hq_visible)
            if popped is not None:
                file_path, need = popped
                return self._make_hq_task(file_path, need)

        combined_need = self._pop_combined_batch(visible=False)
        if combined_need is not None:
            return combined_need

        if self._pending_hq_other:
            file_path, need = self._pending_hq_other.popitem()
            return self._make_hq_task(file_path, need)

        return None

    def _pop_hq_in_visible_order(
        self, items: dict[str, _HQNeed]
    ) -> tuple[str, _HQNeed] | None:
        for file_path in self._visible_order:
            if file_path in items:
                return file_path, items.pop(file_path)
        # Fallback
        if items:
            return items.popitem()
        return None

    def _pop_combined_batch(self, *, visible: bool) -> dict | None:
        pending = (
            self._pending_combined_visible if visible else self._pending_combined_other
        )
        if not pending:
            return None

        batch_size = int(
            get_runtime_setting(RuntimeSettingKey.MAX_EXIFTOOLS_IMAGE_BATCH)
        )

        # Pick a folder to batch together (thumb_dir is per folder).
        first_path = None
        if visible:
            for candidate in self._visible_order:
                if candidate in pending:
                    first_path = candidate
                    break
        if first_path is None:
            first_path = next(iter(pending.keys()))

        info = self._file_infos.get(first_path)
        if info is None:
            pending.pop(first_path, None)
            return None

        source_folder = info.source_folder
        thumb_dir = info.thumb_dir

        selected: list[str] = []

        # Prefer visible order inside the folder.
        if visible:
            for candidate in self._visible_order:
                if len(selected) >= batch_size:
                    break
                if candidate in pending:
                    c_info = self._file_infos.get(candidate)
                    if c_info and c_info.source_folder == source_folder:
                        selected.append(candidate)

        if len(selected) < batch_size:
            for candidate in list(pending.keys()):
                if len(selected) >= batch_size:
                    break
                c_info = self._file_infos.get(candidate)
                if (
                    c_info
                    and c_info.source_folder == source_folder
                    and candidate not in selected
                ):
                    selected.append(candidate)

        files_payload = []
        for file_path in selected:
            need = pending.pop(file_path, None)
            if need is None:
                continue
            self._in_flight_files.add(file_path)
            files_payload.append({
                "file_path": file_path,
                "want_embedded": bool(need.want_embedded),
                "want_editable": bool(need.want_editable),
                "want_panel": bool(need.want_panel),
                "force": bool(need.force),
                "allow_empty_editable": bool(need.allow_empty_editable),
                "retry_count": int(need.retry_count),
            })

        if not files_payload:
            return None

        return {
            "task_id": self._new_task_id(),
            "kind": "combined",
            "source_folder": source_folder,
            "thumb_dir": thumb_dir,
            "exiftool_path": get_user_setting(UserSettingKey.EXIFTOOL_PATH),
            "panel_field_keys": list(self._panel_field_keys),
            "files": files_payload,
        }

    def _make_hq_task(self, file_path: str, need: _HQNeed) -> dict:
        info = self._file_infos[file_path]
        self._in_flight_hq_files.add(file_path)
        return {
            "task_id": self._new_task_id(),
            "kind": "hq_thumb",
            "file_path": file_path,
            "thumb_dir": info.thumb_dir,
            "max_dim": int(get_runtime_setting(RuntimeSettingKey.THUMB_MAX_DIM)),
            "force": bool(need.force),
            "retry_count": int(need.retry_count),
        }

    def _new_task_id(self) -> int:
        task_id = self._next_task_id
        self._next_task_id += 1
        return task_id

    # -------------------------------------------------------------------------
    # Internal: results handling
    # -------------------------------------------------------------------------

    def _schedule_combined_retry(self, file_path: str, entry: dict) -> bool:
        retry_count = int(entry.get("retry_count") or 0)
        if retry_count >= COMBINED_MAX_RETRIES:
            return False
        if file_path not in self._file_infos or not os.path.exists(file_path):
            return False

        next_retry_count = retry_count + 1
        self._queue_stable_refresh(
            file_path,
            want_embedded=bool(entry.get("want_embedded")),
            want_editable=bool(entry.get("want_editable")),
            want_panel=bool(entry.get("want_panel")),
            force=True,
            allow_empty_editable=bool(entry.get("allow_empty_editable")),
            retry_count=next_retry_count,
        )
        return True

    def _handle_combined_result(self, result: dict) -> None:
        items = list(result.get("items") or [])
        storage_fault = storage_fault_from_payload(result.get("storage_full_fault"))
        if storage_fault is not None:
            error_message = storage_fault.error_message
            for entry in items:
                file_path = str(entry.get("file_path"))
                self._in_flight_files.discard(file_path)
                if file_path not in self._file_infos:
                    continue
                if bool(entry.get("want_embedded")):
                    self._thumb_errors[file_path] = error_message
                if bool(entry.get("want_editable")) or bool(entry.get("want_panel")):
                    self._exif_errors[file_path] = error_message
                if isinstance(entry.get("editable_metadata"), dict):
                    self.editable_terminal.emit(file_path, False)
            self._report_storage_full(storage_fault)
            return

        for entry in items:
            file_path = str(entry.get("file_path"))
            self._in_flight_files.discard(file_path)

            info = self._file_infos.get(file_path)
            if info is None:
                continue

            entry_error = entry.get("error") or result.get("error")
            if entry_error:
                if self._schedule_combined_retry(file_path, entry):
                    continue
                if bool(entry.get("want_embedded")):
                    self._thumb_errors[file_path] = str(entry_error)
                if bool(entry.get("want_editable")) or bool(entry.get("want_panel")):
                    self._exif_errors[file_path] = str(entry_error)
            else:
                self._exif_errors.pop(file_path, None)

            # Editable metadata
            editable_meta = entry.get("editable_metadata")
            editable_requested = isinstance(editable_meta, dict)
            editable_success = not bool(entry_error)
            if isinstance(editable_meta, dict):
                db = self._db_manager.get_db_for_folder(info.source_folder)
                try:
                    should_save_editable = bool(
                        entry.get("allow_empty_editable")
                    ) or _metadata_has_preservable_values(editable_meta)
                    if should_save_editable:
                        db.save_metadata(file_path, editable_meta)
                        self.editable_ready.emit(file_path, editable_meta)
                    if file_path not in self._editable_done:
                        self._editable_done.add(file_path)
                        self._exif_completed += 1
                        self.exif_progress_updated.emit(
                            self._exif_completed, self._exif_total
                        )
                except MetadataDBUnavailableError:
                    editable_success = False
                except Exception as e:
                    self._exif_errors[file_path] = str(e)
                    editable_success = False
            if editable_requested:
                self.editable_terminal.emit(file_path, editable_success)

            # Panel fields
            panel_fields = entry.get("panel_fields")
            if isinstance(panel_fields, dict):
                db = self._db_manager.get_db_for_folder(info.source_folder)
                try:
                    db.save_exif_fields(file_path, panel_fields)
                    self.panel_fields_ready.emit(file_path, panel_fields)
                except MetadataDBUnavailableError:
                    pass
                except Exception as e:
                    self._exif_errors[file_path] = str(e)

            # Embedded preview
            embedded_path = entry.get("embedded_cache_path")
            if isinstance(embedded_path, str) and embedded_path:
                self._thumb_errors.pop(file_path, None)
                self.thumb_ready.emit(
                    file_path,
                    "embedded",
                    embedded_path,
                    bool(entry.get("force")),
                )
                self._mark_thumb_done(file_path)

            # Queue HQ if missing
            if (not self._is_lowres_only_mode()) and (
                not os.path.exists(info.hq_cache_path)
            ):
                self._queue_hq(file_path, to_visible=file_path in self._visible_paths)

            deferred = self._deferred_combined.pop(file_path, None)
            if deferred is not None:
                db = self._db_manager.get_db_for_folder(info.source_folder)
                if deferred.force:
                    self._queue_combined(
                        file_path,
                        want_embedded=deferred.want_embedded,
                        want_editable=deferred.want_editable,
                        want_panel=deferred.want_panel,
                        to_visible=file_path in self._visible_paths,
                        force=True,
                        allow_empty_editable=deferred.allow_empty_editable,
                        retry_count=deferred.retry_count,
                    )
                else:
                    still_want_embedded = deferred.want_embedded and not os.path.exists(
                        info.embedded_cache_path
                    )
                    still_want_editable = deferred.want_editable and (
                        db.get_metadata(file_path) is None
                    )
                    still_want_panel = deferred.want_panel and (
                        not db.has_exif_fields(file_path, self._panel_field_keys)
                    )
                    if still_want_embedded or still_want_editable or still_want_panel:
                        self._queue_combined(
                            file_path,
                            want_embedded=still_want_embedded,
                            want_editable=still_want_editable,
                            want_panel=still_want_panel,
                            to_visible=file_path in self._visible_paths,
                            allow_empty_editable=deferred.allow_empty_editable,
                            retry_count=deferred.retry_count,
                        )

    def _schedule_hq_retry(self, file_path: str, result: dict) -> bool:
        retry_count = int(result.get("retry_count") or 0)
        if retry_count >= COMBINED_MAX_RETRIES:
            return False
        if file_path not in self._file_infos or not os.path.exists(file_path):
            return False

        self._queue_stable_refresh(
            file_path,
            want_hq=True,
            force=bool(result.get("force")),
            retry_count=retry_count + 1,
        )
        return True

    def _handle_hq_result(self, result: dict) -> None:
        file_path = str(result.get("file_path"))
        self._in_flight_hq_files.discard(file_path)
        deferred = self._deferred_hq.pop(file_path, None)

        info = self._file_infos.get(file_path)
        if info is None:
            return

        storage_fault = storage_fault_from_payload(result.get("storage_full_fault"))
        if storage_fault is not None:
            self._thumb_errors[file_path] = storage_fault.error_message
            self._report_storage_full(storage_fault)
        elif bool(result.get("ok")):
            self._thumb_errors.pop(file_path, None)
            cache_path = result.get("cache_path")
            if (
                isinstance(cache_path, str)
                and cache_path
                and (deferred is None or not deferred.force)
            ):
                self.thumb_ready.emit(
                    file_path,
                    "hq",
                    cache_path,
                    bool(result.get("force")),
                )
                self._mark_thumb_done(file_path)
        elif deferred is None:
            retry_scheduled = bool(result.get("retryable", True)) and (
                self._schedule_hq_retry(file_path, result)
            )
            if not retry_scheduled:
                self._thumb_errors[file_path] = str(result.get("error") or "HQ failed")

        if deferred is not None:
            if deferred.force or not os.path.exists(info.hq_cache_path):
                self._queue_hq(
                    file_path,
                    to_visible=file_path in self._visible_paths,
                    force=deferred.force,
                    retry_count=deferred.retry_count,
                )

    def _report_storage_full(self, fault: StorageWriteFault) -> None:
        self.pause_processing()
        if self._storage_full_reported:
            return
        self._storage_full_reported = True
        self.storage_full.emit(fault)

    def _handle_write_result(self, result: dict) -> None:
        results = list(result.get("results") or [])

        for entry in results:
            if self._write_stopped:
                return

            file_path = str(entry.get("file_path"))
            ok = bool(entry.get("ok"))
            err = str(entry.get("error") or "")

            self._write_completed += 1
            self.write_file_completed.emit(file_path, ok, err)
            self.write_progress.emit(self._write_completed, self._write_total)

        if self._write_completed >= self._write_total and not self._write_stopped:
            self.write_all_completed.emit()

    def _mark_thumb_done(self, file_path: str) -> None:
        if file_path in self._thumb_done:
            return
        self._thumb_done.add(file_path)
        self._thumb_completed += 1
        self.thumb_progress_updated.emit(self._thumb_completed, self._thumb_total)
