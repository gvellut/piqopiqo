"""Folder-wide Metadata JSON save/load dialogs and background work."""

from __future__ import annotations

from pathlib import Path
import threading
from typing import TYPE_CHECKING

from attrs import define, field
from PySide6.QtCore import QCoreApplication, QEvent, QObject, QThreadPool, Signal
from PySide6.QtWidgets import QLabel, QMessageBox, QVBoxLayout, QWidget

from piqopiqo.components.summary_text_edit import SummaryTextEdit
from piqopiqo.dialogs.modal import managed_modal_dialog
from piqopiqo.metadata.metadata_json import read_metadata_json, save_metadata_json
from piqopiqo.metadata.save_workers import drain_qthread_pool
from piqopiqo.qt_workers import PythonOwnedRunnable
from piqopiqo.ssf.settings_state import RuntimeSettingKey, get_runtime_setting
from piqopiqo.tools.tool_flow import (
    ToolButton,
    ToolFlowDialog,
    ToolScreen,
    ToolTaskHandle,
    ToolWorkflow,
)

if TYPE_CHECKING:
    from piqopiqo.main_window import MainWindow
    from piqopiqo.model import ImageItem


def prepare_metadata_json(window: MainWindow, items: list[ImageItem], parent) -> bool:
    """Commit pending input and finish existing saves before taking a snapshot."""
    if window.edit_panel is not None and not window.edit_panel.commit_pending_edits():
        QMessageBox.warning(
            parent, "Metadata JSON", "Correct the invalid metadata field first."
        )
        return False
    timeout_ms = int(
        float(get_runtime_setting(RuntimeSettingKey.SHUTDOWN_TIMEOUT_S)) * 1000
    )
    saved = drain_qthread_pool(
        window._background_db_save_pool, timeout_ms, clear_queued=False
    )
    if window.edit_panel is not None:
        saved = (
            window.edit_panel.shutdown_background_saves(timeout_ms, clear_queued=False)
            and saved
        )
    # Save workers may have finished while their failure callbacks are still queued.
    QCoreApplication.sendPostedEvents(window, QEvent.Type.MetaCall)
    if not saved or window._db_recovery_pending_metadata_saves:
        QMessageBox.warning(
            parent,
            "Metadata JSON",
            "Metadata saves have not finished. Try again after they complete.",
        )
        return False
    if not window.media_manager.editable_metadata_is_ready([
        item.path for item in items
    ]):
        QMessageBox.warning(
            parent,
            "Metadata JSON",
            "Metadata is still loading. Wait for loading to finish and try again.",
        )
        return False
    # Completed empty reads legitimately have no photo_metadata row.
    window.db_manager.ensure_items_metadata_ready(items)
    return True


def snapshot_metadata_json(
    items: list[ImageItem], root_folder: str
) -> dict[str, dict[str, dict]]:
    """Group the complete loaded image list by folder, independent of filters."""
    root = Path(root_folder).absolute()
    folders = {}
    for item in items:
        path = Path(item.path).absolute()
        if path.parent.is_relative_to(root):
            folders.setdefault(str(path.parent), {})[path.name] = dict(
                item.db_metadata or {}
            )
    return dict(sorted(folders.items()))


@define
class MetadataJsonResult:
    total: int = 0
    processed: int = 0
    folders_saved: int = 0
    folders_loaded: int = 0
    missing: int = 0
    unmatched: int = 0
    cancelled: bool = False
    updates: dict[str, dict] = field(factory=dict)
    changed_fields: set[str] = field(factory=set)
    errors: list[str] = field(factory=list)


class _MetadataJsonSignals(QObject):
    progress = Signal(int, int)
    finished = Signal(object)


class MetadataJsonWorker(PythonOwnedRunnable):
    """Process each folder independently and report committed import updates."""

    def __init__(
        self, *, folders: dict[str, dict[str, dict]], load: bool, db_manager=None
    ):
        super().__init__()
        self._folders = folders
        self._load = load
        self._indent = int(get_runtime_setting(RuntimeSettingKey.METADATA_JSON_INDENT))
        self._databases = (
            {folder: db_manager.get_db_for_folder(folder) for folder in folders}
            if load
            else {}
        )
        self._cancel_requested = threading.Event()
        self.signals = _MetadataJsonSignals()

    def request_cancel(self) -> None:
        self._cancel_requested.set()

    def run(self) -> None:
        result = MetadataJsonResult(total=len(self._folders))
        for folder, images in self._folders.items():
            if self._cancel_requested.is_set():
                break
            try:
                if self._load:
                    try:
                        changes, unmatched = read_metadata_json(folder, images)
                    except FileNotFoundError:
                        result.missing += 1
                        continue
                    updates = self._databases[folder].update_metadata_fields(changes)
                    result.updates.update(updates)
                    for file_path in updates:
                        result.changed_fields.update(changes[file_path])
                    result.unmatched += unmatched
                    result.folders_loaded += 1
                else:
                    save_metadata_json(folder, images, indent=self._indent)
                    result.folders_saved += 1
            except Exception as exc:
                result.errors.append(f"{folder}: {exc}")
            finally:
                result.processed += 1
                self.signals.progress.emit(result.processed, result.total)
        result.cancelled = self._cancel_requested.is_set()
        self.signals.finished.emit(result)


def launch_metadata_json(window: MainWindow, *, load: bool) -> None:
    if not window.root_folder:
        QMessageBox.information(
            window, "Metadata JSON", "No folder is currently loaded."
        )
        return
    dialog = MetadataJsonDialog(window, load=load, parent=window)
    with managed_modal_dialog(dialog):
        try:
            dialog.exec()
        finally:
            dialog.stop_all_tasks(cancel=True)


class MetadataJsonDialog(ToolFlowDialog):
    def __init__(self, window: MainWindow, *, load: bool, parent=None):
        self._window = window
        self._load = load
        self._items = list(window.photo_model.all_photos)
        self._worker = None
        self._cancel_requested = False
        self._result = MetadataJsonResult()
        title = "Load Metadata JSON" if load else "Save Metadata JSON"
        width = int(get_runtime_setting(RuntimeSettingKey.METADATA_JSON_DIALOG_WIDTH))
        workflow = ToolWorkflow(
            initial_screen="confirm",
            screens={
                "confirm": ToolScreen(
                    id="confirm",
                    title=title,
                    build=lambda dialog: dialog._build_confirm(),
                    buttons=(
                        ToolButton("cancel", "Cancel"),
                        ToolButton("start", "Load" if load else "Save", default=True),
                    ),
                    min_width=width,
                ),
                "progress": ToolScreen(
                    id="progress",
                    title=title,
                    build=lambda dialog: QWidget(dialog),
                    buttons=(ToolButton("stop", "Cancel"),),
                    show_progress=True,
                    min_width=width,
                    close_policy="ignore",
                ),
                "result": ToolScreen(
                    id="result",
                    title=title,
                    build=lambda dialog: dialog._build_result(),
                    buttons=(ToolButton("ok", "OK", default=True),),
                    min_width=width,
                ),
            },
            transitions={
                ("confirm", "cancel"): lambda dialog, event: dialog.reject(),
                ("confirm", "start"): lambda dialog, event: dialog._start(),
                ("progress", "stop"): lambda dialog, event: dialog._cancel(),
                ("progress", "progress"): lambda dialog, event: dialog.set_progress(
                    *event.args
                ),
                ("progress", "finished"): lambda dialog, event: dialog._finish(
                    *event.args
                ),
                ("result", "ok"): lambda dialog, event: dialog.accept(),
            },
        )
        super().__init__(workflow, parent=parent)

    def _build_confirm(self) -> QWidget:
        widget = QWidget(self)
        layout = QVBoxLayout(widget)
        if self._load:
            text = (
                "Load Metadata JSON for the current folder and its subfolders?\n\n"
                "Values present in JSON will overwrite conflicting editable metadata. "
                "Fields omitted from JSON will keep their current values."
            )
        else:
            text = (
                "Save Metadata JSON for all photos in the current folder "
                "and its subfolders?\n\n"
                "Each image folder's pq2meta.json will be replaced with its "
                "current metadata. "
                "Image files will remain unchanged."
            )
        self.confirm_label = QLabel(text, widget)
        self.confirm_label.setWordWrap(True)
        layout.addWidget(self.confirm_label)
        return widget

    def _start(self) -> None:
        if not prepare_metadata_json(self._window, self._items, self):
            return
        folders = snapshot_metadata_json(self._items, self._window.root_folder)
        self._worker = MetadataJsonWorker(
            folders=folders, load=self._load, db_manager=self._window.db_manager
        )
        self.transition_to("progress")
        self.set_status(
            "Loading Metadata JSON..." if self._load else "Saving Metadata JSON..."
        )
        self.set_progress(0, len(folders))
        self.start_task(
            "metadata_json",
            ToolTaskHandle.from_qrunnable(
                worker=self._worker,
                pool=QThreadPool.globalInstance(),
                signal_map={
                    self._worker.signals.progress: "progress",
                    self._worker.signals.finished: "finished",
                },
            ),
        )

    def _cancel(self) -> None:
        self._cancel_requested = True
        self._worker.request_cancel()
        self.button("stop").setEnabled(False)
        self.set_status("Canceling after the current folder...")

    def _finish(self, result: MetadataJsonResult) -> None:
        self.stop_task("metadata_json", cancel=False)
        result.cancelled = result.cancelled or self._cancel_requested
        self._result = result
        for item in self._items:
            if item.path in result.updates:
                item.db_metadata = result.updates[item.path].copy()
        if result.changed_fields:
            self._window.sync_model_after_metadata_update(
                result.changed_fields, source="metadata_json"
            )
        self.transition_to("result")

    def _build_result(self) -> QWidget:
        widget = QWidget(self)
        layout = QVBoxLayout(widget)
        result = self._result
        lines = ["Canceled." if result.cancelled else "Finished."]
        if self._load:
            lines.extend([
                f"Folders loaded: {result.folders_loaded}",
                f"Photos updated: {len(result.updates)}",
                f"Folders without Metadata JSON: {result.missing}",
                f"Unmatched filenames: {result.unmatched}",
            ])
        else:
            lines.append(f"Folders saved: {result.folders_saved}")
        lines.append(f"Folders with errors: {len(result.errors)}")
        self.summary_text = SummaryTextEdit("\n".join(lines), widget)
        layout.addWidget(self.summary_text)
        self.error_text = SummaryTextEdit("\n".join(result.errors), widget)
        self.error_text.setVisible(bool(result.errors))
        layout.addWidget(self.error_text)
        return widget
