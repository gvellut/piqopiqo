"""Main window for the application."""

from __future__ import annotations

from datetime import datetime
import logging
import os
import subprocess
import time

from attrs import define, field
from PySide6.QtCore import QObject, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QAction, QActionGroup, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QMainWindow,
    QMessageBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from piqopiqo.dialogs.modal import managed_modal_dialog

from .background.media_man import FolderPrimingResult, MediaManager
from .cache_paths import (
    clear_metadata_cache_for_folders,
    get_cache_base_dir,
    get_folder_cache_id,
    set_cache_base_dir,
)
from .color_management import refresh_main_screen_color_space_cache_macos
from .components.column_number_selector import ColumnNumberSelector
from .components.status_bar import LoadingStatusBar
from .dialogs.about_dialog import show_about
from .dialogs.error_list_dialog import ErrorListDialog
from .dialogs.storage_full_dialog import wait_for_storage_retry
from .dialogs.workspace_properties_dialog import (
    WorkspaceFolderSummary,
    WorkspacePropertiesDialog,
)
from .folder_scan import scan_folder
from .folder_watcher import (
    WorkspaceWatcherController,
    normalize_workspace_changes,
)
from .fullscreen import FullscreenOverlay
from .grid.photo_grid import PhotoGrid
from .metadata.db_fields import DBFields
from .metadata.metadata_db import (
    MetadataDBFault,
    MetadataDBManager,
    MetadataDBUnavailableError,
)
from .metadata.save_workers import MetadataSaveWorker, drain_qthread_pool
from .model import (
    FilterCriteria,
    ImageItem,
    LabelUndoEntry,
    OnFullscreenExitMultipleSelected,
)
from .orientation import rotate_orientation_left, rotate_orientation_right
from .panels import EditPanel, ExifPanel, FilterPanel
from .photo_model import PhotoListModel, SortOrder
from .qgis_remote_control import QgisMapResult, QgisPhotoWorker
from .qt_workers import PythonOwnedRunnable
from .settings_panel import SettingsDialog
from .settings_panel.schema import get_settings_tab_title_for_key
from .shortcuts import Shortcut, lookup_shortcut, parse_shortcut
from .ssf.settings_state import (
    APP_NAME,
    RuntimeSettingKey,
    StateKey,
    UserSettingKey,
    get_effective_exif_panel_field_keys,
    get_runtime_setting,
    get_state,
    get_user_setting,
    sync_qsettings_store,
)
from .storage import (
    StorageFullError,
    StorageWriteFault,
    probe_storage_write,
    storage_full_fault_from_error,
)

logger = logging.getLogger(__name__)

LARGE_SELECTION_PANEL_DEFER_THRESHOLD = 200
SELECTION_PANEL_DEBOUNCE_MS = 120


@define
class _DeferredTimeTakenLoadResortState:
    pending_paths: set[str]
    processed_since_last_resort: int
    batch_size: int
    dirty_paths: set[str] = field(factory=set)


@define
class _PendingMetadataSaveReplay:
    file_path: str
    data: dict
    changed_fields: set[str]
    source: str


class _WorkspaceCleanupWorkerSignals(QObject):
    finished = Signal(object)  # error string or None


class _WorkspaceCleanupWorker(PythonOwnedRunnable):
    def __init__(
        self,
        source_folders: list[str],
        *,
        clear_thumb_cache: bool,
        clear_metadata: bool,
    ) -> None:
        super().__init__()
        self._source_folders = list(source_folders)
        self._clear_thumb_cache = bool(clear_thumb_cache)
        self._clear_metadata = bool(clear_metadata)
        self.signals = _WorkspaceCleanupWorkerSignals()

    def run(self) -> None:
        error_message = None
        try:
            from .cache_paths import (
                clear_metadata_cache_for_folders,
                clear_thumb_cache_for_folders,
            )

            if self._clear_metadata:
                clear_metadata_cache_for_folders(self._source_folders)
            if self._clear_thumb_cache:
                clear_thumb_cache_for_folders(self._source_folders)
        except Exception as exc:
            logger.exception("Workspace cleanup failed")
            error_message = str(exc)

        self.signals.finished.emit(error_message)


class MainWindow(QMainWindow):
    """Main application window."""

    def __init__(
        self,
        images,
        source_folders,
        root_folder,
        launch_command: list[str] | None = None,
    ):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        refresh_main_screen_color_space_cache_macos()

        self._fullscreen_overlay = None
        self.root_folder = root_folder
        self.source_folders = source_folders
        self._folder_dialog_directory_hint = self._parent_directory_for_folder_dialog(
            root_folder
        )
        self._current_filter: FilterCriteria | None = None  # Current filter criteria
        self._filter_apply_scheduled = False
        self._pending_filter_criteria: FilterCriteria | None = None
        self._pending_filter_snapshot: dict | None = None
        self._next_model_change_fast_first_paint = False
        self._last_model_change_grid_ms: float | None = None

        self._items_by_path: dict[str, ImageItem] = {}
        self._last_visible_paths: list[str] = []
        self._model_refresh_scheduled = False
        self._pending_scheduled_sync_fields: set[str] = set()
        self._pending_metadata_reselection_context: dict | None = None
        self._fullscreen_started_with_multi_selection = False
        self._workspace_watcher = WorkspaceWatcherController(
            self._on_folder_changes,
            parent=self,
        )
        self._active_apply_gpx_worker = None
        self._active_flickr_upload_manager = None
        self._active_flickr_metadata_precheck_worker = None
        self._qgis_photo_worker: QgisPhotoWorker | None = None
        self._shutdown_started = False
        self._selected_paths_cache: set[str] = set()
        self._selected_count_cache = 0
        self._selection_panel_refresh_serial = 0
        self._selection_panel_refresh_scheduled_serial: int | None = None
        self._selection_panel_refresh_in_progress = False
        self._deferred_time_taken_load_resort_state: (
            _DeferredTimeTakenLoadResortState | None
        ) = None
        self._selection_panel_refresh_timer = QTimer(self)
        self._selection_panel_refresh_timer.setSingleShot(True)
        self._selection_panel_refresh_timer.timeout.connect(
            self._flush_deferred_selection_panel_refresh
        )
        self._fullscreen_menu_managed_actions: list[QAction] = []
        self._fullscreen_menu_allowed_actions: set[QAction] = set()
        self._fullscreen_menu_action_restore_state: dict[QAction, bool] = {}
        self._fullscreen_menu_policy_active = False
        self._right_sidebar_collapsed = False
        self._right_sidebar_restore_size: int | None = None
        self._workspace_cleanup_running = False
        self._workspace_cleanup_context: dict | None = None
        self._workspace_cleanup_worker: _WorkspaceCleanupWorker | None = None
        self._launch_command = list(launch_command or [])
        self._db_recovery_active = False
        self._db_recovery_affected_folders: set[str] = set()
        self._db_recovery_pending_metadata_saves: dict[
            str, _PendingMetadataSaveReplay
        ] = {}
        self._db_recovery_pending_redo_messages: list[str] = []
        self._db_recovery_rebuild_attempted = False
        self._db_recovery_probe_timer = QTimer(self)
        self._db_recovery_probe_timer.setSingleShot(True)
        self._db_recovery_probe_timer.timeout.connect(self._probe_db_recovery)
        self._storage_full_active = False
        self._storage_full_dialog_scheduled = False
        self._storage_full_fault: StorageWriteFault | None = None

        # Create metadata database manager
        self.db_manager = MetadataDBManager()
        self.db_manager.signals.fault_reported.connect(self._on_db_fault_reported)
        self._workspace_cleanup_pool = QThreadPool(self)
        self._workspace_cleanup_pool.setMaxThreadCount(1)

        self._create_menu_bar()
        self._remember_recent_folder_in_history(self.root_folder)

        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        self._grid_view_shortcut_scope = central_widget
        main_layout = QVBoxLayout(central_widget)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # Folder filter panel (at top)
        self.filter_panel = FilterPanel()
        self.filter_panel.filter_changed.connect(self._on_filter_changed)
        self.filter_panel.interaction_finished.connect(
            self._schedule_grid_focus_restore
        )
        main_layout.addWidget(self.filter_panel, 0)

        # Main horizontal splitter: grid | right panel(s)
        self._main_splitter = QSplitter(Qt.Horizontal)
        main_layout.addWidget(self._main_splitter)

        self.grid = PhotoGrid()
        self.grid.set_grid_view_shortcut_scope(self._grid_view_shortcut_scope)
        self._main_splitter.addWidget(self.grid)

        # Right side: panels + fixed-height column selector footer.
        self._right_sidebar_container = QWidget()
        self._right_sidebar_container.setMinimumWidth(0)
        right_sidebar_layout = QVBoxLayout(self._right_sidebar_container)
        right_sidebar_layout.setContentsMargins(0, 0, 0, 0)
        right_sidebar_layout.setSpacing(0)

        # Right side panels: vertical splitter with edit panel and EXIF panel
        self._right_splitter = None
        if get_runtime_setting(RuntimeSettingKey.SHOW_EDIT_PANEL):
            self._right_splitter = QSplitter(Qt.Vertical)

            self.edit_panel = EditPanel(self.db_manager)
            self.edit_panel.edit_finished.connect(self._on_edit_finished)
            self.edit_panel.interaction_finished.connect(
                self._schedule_grid_focus_restore
            )
            self.edit_panel.metadata_saved.connect(self._on_edit_panel_metadata_saved)
            self.edit_panel.qgis_map_requested.connect(self._on_qgis_map_requested)
            self._right_splitter.addWidget(self.edit_panel)

            self.exif_panel = ExifPanel()
            self.exif_panel.interaction_finished.connect(
                self._schedule_grid_focus_restore
            )
            self._right_splitter.addWidget(self.exif_panel)

            # Split evenly between edit and exif panels
            self._right_splitter.setSizes([200, 200])
            right_panels_widget = self._right_splitter
        else:
            self.edit_panel = None
            self.exif_panel = ExifPanel()
            self.exif_panel.interaction_finished.connect(
                self._schedule_grid_focus_restore
            )
            right_panels_widget = self.exif_panel

        right_sidebar_layout.addWidget(right_panels_widget, 1)

        self.column_selector_row = QWidget(self._right_sidebar_container)
        self.column_selector_row.setObjectName("column_selector_row")
        self.column_selector_row.setFixedHeight(30)
        self.column_selector_row.setMinimumWidth(0)
        selector_row_layout = QHBoxLayout(self.column_selector_row)
        selector_row_layout.setContentsMargins(
            max(0, int(get_runtime_setting(RuntimeSettingKey.STATUS_BAR_SIDE_PADDING))),
            4,
            0,
            4,
        )
        selector_row_layout.setSpacing(0)
        self.column_selector = ColumnNumberSelector(self.column_selector_row)
        self.column_selector.decrement_requested.connect(
            self._on_column_selector_decrement
        )
        self.column_selector.increment_requested.connect(
            self._on_column_selector_increment
        )
        selector_row_layout.addWidget(
            self.column_selector,
            0,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
        )
        selector_row_layout.addStretch(1)
        right_sidebar_layout.addWidget(self.column_selector_row, 0)

        self._main_splitter.addWidget(self._right_sidebar_container)
        self._main_splitter.setCollapsible(1, True)
        self._main_splitter.splitterMoved.connect(self._on_main_splitter_moved)

        self._main_splitter.setSizes([int(self.width() * 0.8), int(self.width() * 0.2)])

        # Restore splitter state from saved settings
        state = get_state()
        splitter_state = state.get(StateKey.MAIN_SPLITTER)
        if splitter_state:
            self._main_splitter.restoreState(splitter_state)
        if self._right_splitter:
            right_state = state.get(StateKey.RIGHT_SPLITTER)
            if right_state:
                self._right_splitter.restoreState(right_state)

        # Status bar (standard QMainWindow status bar)
        self.status_bar = LoadingStatusBar()
        self.status_bar.error_btn.clicked.connect(self._show_error_dialog)
        self.setStatusBar(self.status_bar)
        self._update_status_bar_folder_label()

        # Unified background manager (multiprocessing)
        self.media_manager = MediaManager(self.db_manager, parent=self)
        self.media_manager.thumb_ready.connect(self.on_thumb_ready)
        self.media_manager.thumb_progress_updated.connect(self._on_thumb_progress)
        self.media_manager.editable_ready.connect(self._on_editable_ready)
        self.media_manager.editable_terminal.connect(self._on_editable_terminal)
        self.media_manager.exif_progress_updated.connect(self._on_exif_progress)
        self.media_manager.panel_fields_ready.connect(self._on_panel_fields_ready)
        self.media_manager.all_completed.connect(self._on_loading_complete)
        storage_full_signal = getattr(self.media_manager, "storage_full", None)
        if storage_full_signal is not None:
            storage_full_signal.connect(self._on_storage_full_reported)

        self.grid.request_thumb.connect(self.request_thumb_handler)
        self.grid.visible_paths_changed.connect(self._on_visible_paths_changed)
        self.grid.request_fullscreen.connect(self._handle_fullscreen_overlay)
        self.grid.selection_changed.connect(self.on_selection_changed)
        self.grid.context_menu_requested.connect(self._show_context_menu)
        self.grid.label_shortcut_requested.connect(self._apply_label_to_grid_selection)
        self.grid.filter_label_shortcut_requested.connect(
            self._on_filter_label_shortcut_requested
        )
        self.grid.base_labels_shortcut_requested.connect(
            self._on_base_labels_shortcut_requested
        )
        self.grid.folder_filter_cycle_requested.connect(
            self._on_folder_filter_cycle_shortcut_requested
        )
        self.grid.folder_filter_all_requested.connect(
            self._on_folder_filter_all_shortcut_requested
        )
        self.grid.clear_filter_shortcut_requested.connect(
            self._on_clear_filter_shortcut_requested
        )
        self.grid.focus_filter_search_shortcut_requested.connect(
            self._on_focus_filter_search_shortcut_requested
        )
        self.grid.toggle_sidebar_shortcut_requested.connect(
            self._toggle_right_sidebar_collapsed
        )
        self.grid.focus_metadata_shortcut_requested.connect(
            self._on_focus_metadata_shortcut_requested
        )

        # Create photo list model
        self.photo_model = PhotoListModel(
            self.db_manager,
            parent=self,
        )
        photos = self._prepare_photos_for_folder_load(images, source_folders)
        self.photo_model.set_photos(photos, source_folders)
        self._items_by_path = {item.path: item for item in self.photo_model.all_photos}
        self._configure_workspace_watcher()

        # Connect model signals
        self.photo_model.photos_changed.connect(self._on_model_changed)
        self.photo_model.photo_added.connect(self._on_photo_added)
        self.photo_model.photo_removed.connect(self._on_photo_removed)

        # Set up filter panel with folders
        self.filter_panel.set_folders(source_folders)

        self._apply_grid_num_columns(
            state.get(StateKey.NUM_COLUMNS),
            persist=False,
        )
        self.grid.set_data(self.photo_model.photos)

        # Update status bar
        self._update_status_bar_count()

        # Start background loading (EXIF + thumbs)
        self.media_manager.resume_processing()
        if self._last_visible_paths:
            self.media_manager.update_visible(self._last_visible_paths)

        self._background_db_save_pool = QThreadPool()

        # Set up keyboard shortcuts
        self._setup_shortcuts()

        # Undo state for label changes
        self._label_undo_entry: LabelUndoEntry | None = None
        self._label_undo_is_redo: bool = False  # False = Undo mode, True = Redo mode
        # Start as True so first edit creates a new undo entry
        self._selection_changed_since_edit: bool = True

        self._start_folder_watcher()
        self.grid.setFocus(Qt.FocusReason.OtherFocusReason)

    @property
    def images_data(self) -> list[ImageItem]:
        """Filtered photo list (from model)."""
        return self.photo_model.photos

    @property
    def _all_images_data(self) -> list[ImageItem]:
        """All photos (from model)."""
        return self.photo_model.all_photos

    def _setup_shortcuts(self):
        """Refresh view-owned shortcuts from user settings."""
        self.grid.refresh_shortcuts()
        if self._fullscreen_overlay is not None:
            self._fullscreen_overlay.refresh_shortcuts()

    def _apply_label_to_grid_selection(self, label_name: str | None):
        """Apply a label to the current grid selection."""
        selected_items = self._get_selected_items()
        self._apply_label_to_items(
            selected_items,
            label_name,
            record_undo=True,
            sync_source="apply_label_shortcut_grid",
            label_undo_origin="grid",
            label_undo_anchor_path=self._get_grid_label_undo_anchor_path(),
        )

    def _on_filter_label_shortcut_requested(self, label_name: str | None) -> None:
        if self._fullscreen_overlay is not None:
            return
        self.filter_panel.toggle_label_filter(label_name)

    def _on_folder_filter_cycle_shortcut_requested(self, step: int) -> None:
        if self._fullscreen_overlay is not None:
            return
        self.filter_panel.cycle_folder_filter(step)

    def _on_base_labels_shortcut_requested(self) -> None:
        if self._fullscreen_overlay is not None:
            return
        self.filter_panel.apply_base_labels()

    def _on_folder_filter_all_shortcut_requested(self) -> None:
        if self._fullscreen_overlay is not None:
            return
        self.filter_panel.set_all_folders()

    def _on_clear_filter_shortcut_requested(self) -> None:
        if self._fullscreen_overlay is not None:
            return
        self.filter_panel.clear_filter()

    def _on_focus_filter_search_shortcut_requested(self) -> None:
        if self._fullscreen_overlay is not None:
            return
        self.filter_panel.focus_search_field(select_all=True)

    def _on_focus_metadata_shortcut_requested(self, field_name: str) -> None:
        if self._fullscreen_overlay is not None or self.edit_panel is None:
            return
        self._flush_deferred_selection_panel_refresh()
        if self._right_sidebar_collapsed or self._main_splitter.sizes()[1] == 0:
            self._toggle_right_sidebar_collapsed()
        if self._right_splitter is not None:
            sizes = self._right_splitter.sizes()
            if sizes[0] == 0:
                self._right_splitter.setSizes([1, 1])
        self.edit_panel.focus_metadata_field(field_name)

    def _apply_label_to_fullscreen_current(self, label_name: str | None):
        """Apply a label to only the currently visible fullscreen image."""
        if self._fullscreen_overlay is None:
            return

        current_path = self._fullscreen_overlay.get_current_path()
        if current_path is None:
            return

        item = self._items_by_path.get(current_path)
        if item is None:
            return

        self._apply_label_to_items(
            [item],
            label_name,
            record_undo=True,
            sync_source="apply_label_shortcut_fullscreen",
            label_undo_origin="fullscreen",
            label_undo_anchor_path=current_path,
        )

    def _get_grid_label_undo_anchor_path(self) -> str | None:
        anchor_index = self.grid._choose_anchor_from_current_selection()
        if 0 <= anchor_index < len(self.images_data):
            anchor_item = self.images_data[anchor_index]
            if anchor_item.is_selected:
                return anchor_item.path

        selected_items = self._get_selected_items()
        if not selected_items:
            return None
        return selected_items[-1].path

    def _should_create_new_label_undo_entry(
        self,
        items: list[ImageItem],
        *,
        origin: str,
    ) -> bool:
        if self._selection_changed_since_edit:
            return True

        entry = self._label_undo_entry
        if entry is None:
            return True
        if entry.origin != origin:
            return True

        current_paths = {item.path for item in items}
        entry_paths = {item.path for item in entry.items}
        return current_paths != entry_paths

    def _record_label_undo_entry(
        self,
        items: list[ImageItem],
        previous_labels: dict[str, str | None],
        label_name: str | None,
        *,
        origin: str,
        anchor_path: str | None,
    ) -> None:
        if self._should_create_new_label_undo_entry(items, origin=origin):
            self._label_undo_entry = LabelUndoEntry(
                items=list(items),
                previous_labels=dict(previous_labels),
                new_labels={item.path: label_name for item in items},
                anchor_path=anchor_path,
                origin=origin,
            )
            self._selection_changed_since_edit = False
            return

        if self._label_undo_entry is None:
            return
        self._label_undo_entry.new_labels = {item.path: label_name for item in items}

    def _refresh_grid_item_if_visible(self, file_path: str) -> None:
        index = self.grid.get_index_for_path(file_path)
        if index is None:
            return
        self.grid.refresh_item(index)

    def _apply_label_to_items(
        self,
        selected_items: list[ImageItem],
        label_name: str | None,
        *,
        record_undo: bool,
        sync_source: str,
        label_undo_origin: str | None = None,
        label_undo_anchor_path: str | None = None,
    ) -> None:
        """Apply a label to the given items and sync model/grid/fullscreen state."""
        if not selected_items:
            return

        if not self._ensure_db_metadata_ready(selected_items):
            QApplication.beep()
            self.status_bar.showMessage("Reading...", 2000)
            return

        # Capture previous labels before making changes
        previous_labels: dict[str, str | None] = {}
        for item in selected_items:
            # Capture the current label before changing
            previous_labels[item.path] = item.db_metadata.get(DBFields.LABEL)

        if record_undo and any(
            (previous_label or "") != (label_name or "")
            for previous_label in previous_labels.values()
        ):
            self._record_label_undo_entry(
                selected_items,
                previous_labels,
                label_name,
                origin=label_undo_origin or "grid",
                anchor_path=label_undo_anchor_path,
            )
            self._label_undo_is_redo = False
            self._undo_label_action.setText("Undo label")
            self._refresh_undo_label_action_enabled_for_context()

        # Apply the label changes
        for item in selected_items:
            # Update label
            item.db_metadata[DBFields.LABEL] = label_name

            # Save to DB in background
            submit_background_save = getattr(
                self,
                "_submit_background_metadata_save",
                None,
            )
            if callable(submit_background_save):
                submit_background_save(
                    file_path=item.path,
                    data=item.db_metadata.copy(),
                    changed_fields={DBFields.LABEL},
                    source=sync_source,
                )
            else:
                db = self.db_manager.get_db_for_image(item.path)
                self._background_db_save_pool.start(
                    MetadataSaveWorker(db, item.path, item.db_metadata.copy())
                )

            # Refresh grid cell immediately
            self._refresh_grid_item_if_visible(item.path)

        # Update fullscreen overlay swatch if open
        if self._fullscreen_overlay is not None:
            self._fullscreen_overlay._update_color_swatch()
            self._fullscreen_overlay.update()

        # Update edit panel if visible
        if self.edit_panel:
            self.edit_panel.update_for_selection(selected_items)

        self.sync_model_after_metadata_update(
            {DBFields.LABEL},
            source=sync_source,
            allow_fullscreen_filter=True,
        )

    def _on_rotate_left(self):
        """Rotate selected photos 90° counter-clockwise."""
        self._apply_rotation(rotate_orientation_left)

    def _on_rotate_right(self):
        """Rotate selected photos 90° clockwise."""
        self._apply_rotation(rotate_orientation_right)

    def _apply_rotation(self, rotate_func):
        """Apply rotation to selected photos.

        Args:
            rotate_func: Function that takes current orientation and returns new.
        """
        selected_items = self._get_selected_items()
        if not selected_items:
            return

        if not self._ensure_db_metadata_ready(selected_items):
            QApplication.beep()
            self.status_bar.showMessage("Reading...", 2000)
            return

        for item in selected_items:
            # Get current orientation and rotate
            current_orientation = item.db_metadata.get(DBFields.ORIENTATION)
            new_orientation = rotate_func(current_orientation)
            item.db_metadata[DBFields.ORIENTATION] = new_orientation

            # Invalidate cached oriented display pixmap so it gets rebuilt
            item.pixmap = None
            item._pixmap_source = None

            # Save to DB in background
            submit_background_save = getattr(
                self,
                "_submit_background_metadata_save",
                None,
            )
            if callable(submit_background_save):
                submit_background_save(
                    file_path=item.path,
                    data=item.db_metadata.copy(),
                    changed_fields={DBFields.ORIENTATION},
                    source="rotate_image",
                )
            else:
                db = self.db_manager.get_db_for_image(item.path)
                self._background_db_save_pool.start(
                    MetadataSaveWorker(db, item.path, item.db_metadata.copy())
                )

            # Refresh grid cell immediately
            self.grid.refresh_item(item._global_index)

        # If fullscreen is open and showing one of these photos, reload image
        if self._fullscreen_overlay is not None:
            self._fullscreen_overlay._load_pixmap_at_current_index()
            self._fullscreen_overlay.update()

    def _on_undo_redo_label(self):
        """Handle undo/redo label action."""
        if self._fullscreen_overlay is not None:
            return
        if self._label_undo_entry is None:
            return

        entry = self._label_undo_entry
        is_redo = self._label_undo_is_redo

        if is_redo:
            # Redo: apply the new labels
            labels_to_apply = entry.new_labels
            self._undo_label_action.setText("Undo label")
            self._label_undo_is_redo = False
        else:
            # Undo: apply the previous labels
            labels_to_apply = entry.previous_labels
            self._undo_label_action.setText("Redo label")
            self._label_undo_is_redo = True

        # Apply the labels to the items
        for item in entry.items:
            if item.path in labels_to_apply:
                label_value = labels_to_apply[item.path]

                if item.db_metadata is None:
                    db = self.db_manager.get_db_for_image(item.path)
                    meta = db.get_metadata(item.path)
                    if meta is None:
                        continue
                    item.db_metadata = meta.copy()

                item.db_metadata[DBFields.LABEL] = label_value

                # Save to DB in background
                submit_background_save = getattr(
                    self,
                    "_submit_background_metadata_save",
                    None,
                )
                if callable(submit_background_save):
                    submit_background_save(
                        file_path=item.path,
                        data=item.db_metadata.copy(),
                        changed_fields={DBFields.LABEL},
                        source="undo_redo_label",
                    )
                else:
                    db = self.db_manager.get_db_for_image(item.path)
                    self._background_db_save_pool.start(
                        MetadataSaveWorker(db, item.path, item.db_metadata.copy())
                    )

                # Refresh grid cell immediately
                self._refresh_grid_item_if_visible(item.path)

        # Update fullscreen overlay swatch if open
        if self._fullscreen_overlay is not None:
            self._fullscreen_overlay._update_color_swatch()
            self._fullscreen_overlay.update()

        # Update edit panel for current selection
        selected_items = self._get_selected_items()
        if self.edit_panel and selected_items:
            self.edit_panel.update_for_selection(selected_items)

        self.sync_model_after_metadata_update(
            {DBFields.LABEL},
            source="undo_redo_label",
            allow_fullscreen_filter=True,
        )
        self._select_visible_items_from_label_entry(entry)

    def _select_visible_items_from_label_entry(
        self,
        entry: LabelUndoEntry,
    ) -> None:
        visible_paths = []
        current_paths = {item.path for item in self.images_data}
        for item in entry.items:
            if item.path in current_paths:
                visible_paths.append(item.path)

        if not visible_paths:
            return

        self.select_paths_in_grid(
            visible_paths,
            anchor_path=entry.anchor_path,
            reveal_path=entry.anchor_path,
        )

    def _on_edit_finished(self):
        """Edit panel completion hook (focus restore handled by interaction signals)."""

    def _schedule_grid_focus_restore(self) -> None:
        QTimer.singleShot(0, self._restore_grid_focus_after_panel_interaction)

    def _restore_grid_focus_after_panel_interaction(self) -> None:
        if self._fullscreen_overlay is not None:
            return
        if not self.isVisible():
            return
        self.grid.setFocus()

    def _on_edit_panel_metadata_saved(self, field_name: str):
        self.sync_model_after_metadata_update(
            {field_name},
            source="edit_panel",
        )

    def _on_thumb_progress(self, completed: int, total: int):
        """Handle thumbnail progress update."""
        self.status_bar.set_thumb_progress(completed, total)

    def _on_exif_progress(self, completed: int, total: int):
        """Handle EXIF loading progress update."""
        self.status_bar.set_exif_progress(completed, total)

    def _on_loading_complete(self):
        """Handle completion of loading (thumbnails or EXIF)."""
        if self._deferred_time_taken_load_resort_state is not None:
            self._deferred_time_taken_load_resort_state = None
            self._run_deferred_time_taken_load_resort(source="folder_load_complete")
        self.status_bar.set_has_errors(self.media_manager.has_errors())

    def _on_visible_paths_changed(self, visible_paths: list[str]):
        self._last_visible_paths = list(visible_paths)
        self.media_manager.update_visible(self._last_visible_paths)
        self._maybe_flush_deferred_time_taken_visible_resort(
            source="folder_load_visible"
        )

    @staticmethod
    def _normalize_time_taken_load_resort_batch_size(value: object) -> int:
        try:
            batch_size = int(value)
        except (TypeError, ValueError):
            return 0
        return max(0, batch_size)

    def _get_time_taken_load_resort_batch_size(self) -> int:
        return self._normalize_time_taken_load_resort_batch_size(
            get_runtime_setting(RuntimeSettingKey.TIME_TAKEN_LOAD_RESORT_BATCH_SIZE)
        )

    def _apply_cached_editable_metadata_for_items(
        self,
        items_by_path: dict[str, ImageItem],
        priming: FolderPrimingResult,
    ) -> None:
        for file_path, metadata in priming.cached_editable_metadata.items():
            item = items_by_path.get(file_path)
            if item is None:
                continue
            item.db_metadata = dict(metadata)

    def _initialize_deferred_time_taken_load_resort_state(
        self,
        sort_order: SortOrder,
        priming: FolderPrimingResult,
    ) -> None:
        self._deferred_time_taken_load_resort_state = None
        if sort_order != SortOrder.TIME_TAKEN:
            return

        missing_paths = set(priming.missing_editable_paths)
        if not missing_paths:
            return

        self._deferred_time_taken_load_resort_state = _DeferredTimeTakenLoadResortState(
            pending_paths=missing_paths,
            processed_since_last_resort=0,
            batch_size=self._get_time_taken_load_resort_batch_size(),
        )

    def _prepare_photos_for_folder_load(
        self,
        images: list[dict],
        source_folders: list[str],
    ) -> list[ImageItem]:
        sort_order = self._apply_saved_sort_order_for_load()
        self.media_manager.pause_processing()
        priming = self.media_manager.reset_for_folder(
            [str(data["path"]) for data in images],
            source_folders,
        )
        photos = [ImageItem(**data) for data in images]
        self._apply_cached_editable_metadata_for_items(
            {item.path: item for item in photos},
            priming,
        )
        self._initialize_deferred_time_taken_load_resort_state(sort_order, priming)
        return photos

    def _should_defer_time_taken_load_resort_for(self, file_path: str) -> bool:
        state = self._deferred_time_taken_load_resort_state
        return state is not None and file_path in state.pending_paths

    def _mark_deferred_time_taken_loaded(self, file_path: str) -> None:
        state = self._deferred_time_taken_load_resort_state
        if state is None or file_path not in state.pending_paths:
            return
        state.dirty_paths.add(file_path)

    def _maybe_flush_deferred_time_taken_visible_resort(self, *, source: str) -> bool:
        state = self._deferred_time_taken_load_resort_state
        if state is None:
            return False
        if self.photo_model.sort_order != SortOrder.TIME_TAKEN:
            self._deferred_time_taken_load_resort_state = None
            return False
        if not state.dirty_paths or not self._last_visible_paths:
            return False

        visible_paths = set(self._last_visible_paths)
        if not (state.dirty_paths & visible_paths):
            return False
        if state.pending_paths & visible_paths:
            return False

        state.dirty_paths.clear()
        state.processed_since_last_resort = 0
        self._run_deferred_time_taken_load_resort(source=source)
        return True

    def _run_deferred_time_taken_load_resort(self, *, source: str) -> None:
        if self.photo_model.sort_order != SortOrder.TIME_TAKEN:
            self._deferred_time_taken_load_resort_state = None
            return

        snapshot = self._capture_grid_viewport_snapshot()
        self._execute_metadata_model_sync(
            {DBFields.TIME_TAKEN},
            source=source,
            rebind_fullscreen_loop=False,
        )
        self._restore_grid_viewport_after_sort_change(snapshot)

    def _set_selected_cache_from_items(self, items: list[ImageItem]) -> None:
        self._selected_paths_cache = {item.path for item in items}
        self._selected_count_cache = len(items)

    def _set_selected_cache_from_indices(self, selected_indices) -> int:
        selected_paths: set[str] = set()
        for index in selected_indices:
            if 0 <= index < len(self.images_data):
                selected_paths.add(self.images_data[index].path)
        self._selected_paths_cache = selected_paths
        self._selected_count_cache = len(selected_paths)
        return self._selected_count_cache

    def _cancel_deferred_selection_panel_refresh(self) -> None:
        self._selection_panel_refresh_scheduled_serial = None
        if self._selection_panel_refresh_timer.isActive():
            self._selection_panel_refresh_timer.stop()
        self._set_selection_refresh_progress_active(False)

    def _set_selection_refresh_progress_active(self, active: bool) -> None:
        set_active = getattr(
            self.status_bar,
            "set_selection_progress_active",
            None,
        )
        if callable(set_active):
            set_active(bool(active))

    def _show_selection_panels_pending(self, count: int) -> None:
        if self.edit_panel:
            self.edit_panel.show_selection_pending(count)
        self.exif_panel.show_selection_pending(count)
        self._set_selection_refresh_progress_active(True)

    def _clear_selection_panels_pending(self) -> None:
        if self.edit_panel:
            self.edit_panel.clear_selection_pending()
        self.exif_panel.clear_selection_pending()

    def _schedule_deferred_selection_panel_refresh(self) -> None:
        self._selection_panel_refresh_serial += 1
        self._selection_panel_refresh_scheduled_serial = (
            self._selection_panel_refresh_serial
        )
        self._selection_panel_refresh_timer.start(SELECTION_PANEL_DEBOUNCE_MS)

    def _flush_deferred_selection_panel_refresh(self) -> None:
        if self._selection_panel_refresh_scheduled_serial is None:
            return
        self._selection_panel_refresh_scheduled_serial = None
        selected_items = self.photo_model.get_selected_photos()
        self._set_selected_cache_from_items(selected_items)
        try:
            self._update_panels_for_selection(selected_items)
        finally:
            self._set_selection_refresh_progress_active(False)

    def _should_defer_selection_panel_refresh(
        self,
        selected_count: int | None = None,
        *,
        include_active_timer: bool = True,
    ) -> bool:
        count = (
            self._selected_count_cache
            if selected_count is None
            else int(selected_count)
        )
        if count > LARGE_SELECTION_PANEL_DEFER_THRESHOLD:
            return True
        return include_active_timer and self._selection_panel_refresh_timer.isActive()

    def _apply_or_defer_panel_refresh(
        self,
        *,
        selected_items: list[ImageItem] | None = None,
        selected_count: int | None = None,
        coalesce_with_active_timer: bool = False,
    ) -> None:
        count = len(selected_items) if selected_items is not None else selected_count
        if count is None:
            count = self._selected_count_cache

        if count <= 0:
            self._cancel_deferred_selection_panel_refresh()
            self._update_panels_for_selection([])
            return

        if self._should_defer_selection_panel_refresh(
            count,
            include_active_timer=coalesce_with_active_timer,
        ):
            self._show_selection_panels_pending(int(count))
            self._schedule_deferred_selection_panel_refresh()
            return

        self._cancel_deferred_selection_panel_refresh()
        if selected_items is None:
            selected_items = self._get_selected_items()
        self._update_panels_for_selection(selected_items)

    def _on_editable_ready(self, file_path: str, metadata: dict):
        item = self._items_by_path.get(file_path)
        if item is None:
            return

        item.db_metadata = metadata
        self.grid.refresh_item(item._global_index)

        if self.edit_panel and file_path in self._selected_paths_cache:
            if self._should_defer_selection_panel_refresh():
                self._show_selection_panels_pending(self._selected_count_cache)
                self._schedule_deferred_selection_panel_refresh()
            else:
                selected_items = self._get_selected_items()
                if selected_items:
                    self.edit_panel.update_for_selection(selected_items)

        if self._should_defer_time_taken_load_resort_for(file_path):
            self._mark_deferred_time_taken_loaded(file_path)
            return

        needs_resort = self.photo_model.sort_order == SortOrder.TIME_TAKEN
        if self._current_filter is not None:
            needs_resort = needs_resort or bool(
                self._current_filter.search_text
                or self._current_filter.labels
                or self._current_filter.include_no_label
            )
        if needs_resort:
            self._pending_scheduled_sync_fields.update({
                DBFields.TIME_TAKEN,
                DBFields.TITLE,
                DBFields.KEYWORDS,
                DBFields.LABEL,
            })
            if not self._model_refresh_scheduled:
                self._model_refresh_scheduled = True
                QTimer.singleShot(50, self._flush_scheduled_model_sync)

    def _on_editable_terminal(self, file_path: str, _success: bool) -> None:
        state = self._deferred_time_taken_load_resort_state
        if state is None or file_path not in state.pending_paths:
            return

        state.pending_paths.remove(file_path)
        state.processed_since_last_resort += 1

        if self._maybe_flush_deferred_time_taken_visible_resort(
            source="folder_load_visible"
        ):
            return

        if state.batch_size <= 0:
            return
        if state.processed_since_last_resort < state.batch_size:
            return

        state.dirty_paths.clear()
        state.processed_since_last_resort = 0
        self._run_deferred_time_taken_load_resort(source="folder_load_chunk")

    def _flush_scheduled_model_sync(self):
        self._model_refresh_scheduled = False
        changed_fields = set(self._pending_scheduled_sync_fields)
        self._pending_scheduled_sync_fields.clear()
        if not changed_fields:
            return
        self.sync_model_after_metadata_update(
            changed_fields,
            source="editable_ready",
        )

    def sync_model_after_metadata_update(
        self,
        changed_fields: set[str],
        source: str,
        allow_fullscreen_filter: bool = False,
    ) -> None:
        fields = {str(field) for field in changed_fields if field}
        if not fields:
            return

        label_only = fields == {DBFields.LABEL}
        should_sync_label_in_fullscreen = allow_fullscreen_filter and label_only
        rebind_fullscreen_loop = should_sync_label_in_fullscreen and bool(
            get_user_setting(UserSettingKey.FILTER_IN_FULLSCREEN)
        )

        self._execute_metadata_model_sync(
            fields,
            source=source,
            rebind_fullscreen_loop=rebind_fullscreen_loop,
        )

    def _execute_metadata_model_sync(
        self,
        changed_fields: set[str],
        *,
        source: str,
        rebind_fullscreen_loop: bool,
        suppress_metadata_reselection: bool = False,
    ) -> None:
        old_loop_paths: list[str] = []
        old_current_path: str | None = None
        if rebind_fullscreen_loop and self._fullscreen_overlay is not None:
            old_loop_paths = self._fullscreen_overlay.get_visible_paths()
            old_current_path = self._fullscreen_overlay.get_current_path()

        should_capture_metadata_reselection = (
            not suppress_metadata_reselection and self._fullscreen_overlay is None
        )

        self._pending_metadata_reselection_context = (
            self._capture_metadata_reselection_context()
            if should_capture_metadata_reselection
            else None
        )

        logger.debug(
            "Refreshing model after metadata update from %s: %s",
            source,
            sorted(changed_fields),
        )
        self.photo_model.refresh_after_metadata_update()

        if rebind_fullscreen_loop:
            self._rebind_fullscreen_loop_after_model_sync(
                old_loop_paths,
                old_current_path,
            )

    def _capture_metadata_reselection_context(self) -> dict | None:
        old_photo_list_paths = [item.path for item in self.images_data]
        if not old_photo_list_paths:
            return None

        selected_paths = [item.path for item in self.images_data if item.is_selected]
        if not selected_paths:
            return None

        anchor_index = self.grid._choose_anchor_from_current_selection()
        base_path = None
        if 0 <= anchor_index < len(old_photo_list_paths):
            candidate = old_photo_list_paths[anchor_index]
            if candidate in selected_paths:
                base_path = candidate
        if base_path is None:
            base_path = selected_paths[-1]

        return {
            "old_photo_list_paths": old_photo_list_paths,
            "selected_paths": selected_paths,
            "base_path": base_path,
        }

    @staticmethod
    def _pick_replacement_path_in_order(
        ordered_paths: list[str],
        valid_paths: set[str],
        base_path: str | None,
    ) -> str | None:
        if not ordered_paths or not valid_paths:
            return None

        if base_path not in ordered_paths:
            for path in ordered_paths:
                if path in valid_paths:
                    return path
            return None

        base_index = ordered_paths.index(base_path)

        for i in range(base_index + 1, len(ordered_paths)):
            path = ordered_paths[i]
            if path in valid_paths:
                return path

        for i in range(base_index - 1, -1, -1):
            path = ordered_paths[i]
            if path in valid_paths:
                return path

        return None

    @staticmethod
    def _pick_metadata_reselection_path(
        old_photo_list_paths: list[str],
        new_photo_list_paths: list[str],
        base_path: str | None,
    ) -> str | None:
        if not old_photo_list_paths or not new_photo_list_paths:
            return None
        if base_path not in old_photo_list_paths:
            return None

        return MainWindow._pick_replacement_path_in_order(
            old_photo_list_paths,
            set(new_photo_list_paths),
            base_path,
        )

    def _apply_pending_metadata_reselection(self, context: dict) -> None:
        selected_before = context.get("selected_paths")
        if not isinstance(selected_before, list) or not selected_before:
            return

        current_selected_paths = [
            item.path for item in self.images_data if item.is_selected
        ]
        if current_selected_paths:
            return

        old_photo_list_paths = context.get("old_photo_list_paths")
        base_path = context.get("base_path")
        if not isinstance(old_photo_list_paths, list):
            return
        if not isinstance(base_path, str) or not base_path:
            return

        replacement_path = self._pick_metadata_reselection_path(
            old_photo_list_paths,
            [item.path for item in self.images_data],
            base_path,
        )
        if replacement_path is None:
            return

        self.grid.select_paths([replacement_path], anchor_path=replacement_path)
        self._ensure_grid_path_visible(replacement_path)

    def _pick_next_path_in_loop(
        self,
        loop_paths: list[str],
        valid_paths: set[str],
        current_path: str | None,
    ) -> str | None:
        if not loop_paths:
            return None
        if current_path not in loop_paths:
            for path in loop_paths:
                if path in valid_paths:
                    return path
            return None

        start = loop_paths.index(current_path)
        for offset in range(1, len(loop_paths) + 1):
            path = loop_paths[(start + offset) % len(loop_paths)]
            if path in valid_paths:
                return path
        return None

    def _pick_previous_path_in_list(
        self,
        ordered_paths: list[str],
        valid_paths: set[str],
        current_path: str | None,
    ) -> str | None:
        if not ordered_paths or current_path not in ordered_paths:
            return None

        start = ordered_paths.index(current_path)
        for index in range(start - 1, -1, -1):
            path = ordered_paths[index]
            if path in valid_paths:
                return path
        return None

    def _rebind_fullscreen_loop_after_model_sync(
        self,
        old_loop_paths: list[str],
        old_current_path: str | None,
    ) -> None:
        overlay = self._fullscreen_overlay
        if overlay is None:
            return

        valid_paths = {item.path for item in self.images_data}
        surviving_paths = [path for path in old_loop_paths if path in valid_paths]
        if not surviving_paths:
            overlay.close()
            return

        preferred_path = old_current_path
        if preferred_path not in valid_paths:
            preferred_path = self._pick_next_path_in_loop(
                old_loop_paths,
                set(surviving_paths),
                old_current_path,
            )

        overlay.all_items = self.images_data
        if not overlay.rebind_to_paths(surviving_paths, preferred_path=preferred_path):
            overlay.close()
            return
        if overlay is self._fullscreen_overlay:
            self._apply_live_grid_selection_from_fullscreen()

    def _on_panel_fields_ready(self, file_path: str, fields: dict):
        item = self._items_by_path.get(file_path)
        if item is None:
            return

        item.exif_data = fields

        if file_path not in self._selected_paths_cache:
            return
        if self._selection_panel_refresh_in_progress:
            return

        if self._should_defer_selection_panel_refresh():
            self._show_selection_panels_pending(self._selected_count_cache)
            self._schedule_deferred_selection_panel_refresh()
            return

        selected_items = self._get_selected_items()
        if selected_items:
            self.exif_panel.update_exif(selected_items)

    def _show_error_dialog(self):
        """Show dialog with loading errors."""
        dialog = ErrorListDialog(
            self.media_manager.get_thumb_errors(),
            self.media_manager.get_exif_errors(),
            self,
        )
        with managed_modal_dialog(dialog):
            dialog.exec()

    def _get_selected_items(self) -> list[ImageItem]:
        """Get list of currently selected items."""
        if not self._selected_paths_cache:
            return []

        selected_items = [
            item
            for item in self.images_data
            if item.is_selected and item.path in self._selected_paths_cache
        ]
        if len(selected_items) == self._selected_count_cache:
            return selected_items

        rebuilt = [item for item in self.images_data if item.is_selected]
        self._set_selected_cache_from_items(rebuilt)
        return rebuilt

    def _ensure_db_metadata_ready(self, items: list[ImageItem]) -> bool:
        return self.db_manager.ensure_items_metadata_ready(items)

    @staticmethod
    def _metadata_recovery_refresh_fields() -> set[str]:
        return {
            DBFields.TITLE,
            DBFields.DESCRIPTION,
            DBFields.KEYWORDS,
            DBFields.TIME_TAKEN,
            DBFields.LABEL,
            DBFields.LATITUDE,
            DBFields.LONGITUDE,
            DBFields.ORIENTATION,
            *DBFields.MANUAL_LENS_FIELDS,
        }

    def _persist_window_state(self) -> None:
        state = get_state()
        state.set(StateKey.WINDOW_GEOMETRY, self.saveGeometry())
        state.set(StateKey.WINDOW_STATE, self.saveState())
        state.set(StateKey.MAIN_SPLITTER, self._main_splitter.saveState())
        if self._right_splitter:
            state.set(StateKey.RIGHT_SPLITTER, self._right_splitter.saveState())

    def _submit_background_metadata_save(
        self,
        *,
        file_path: str,
        data: dict,
        changed_fields: set[str],
        source: str,
        safe_to_replay: bool = True,
    ) -> None:
        worker = MetadataSaveWorker(
            self.db_manager,
            file_path,
            data.copy(),
            changed_fields=changed_fields,
            source=source,
            safe_to_replay=safe_to_replay,
        )
        worker.signals.failed.connect(self._on_metadata_save_worker_failure)
        self._background_db_save_pool.start(worker)

    def _queue_replayable_metadata_save(
        self,
        *,
        file_path: str,
        data: dict,
        changed_fields: set[str],
        source: str,
    ) -> None:
        existing = self._db_recovery_pending_metadata_saves.get(file_path)
        merged_changed_fields = {str(field) for field in changed_fields if field}
        if existing is not None:
            merged_changed_fields.update(existing.changed_fields)
        self._db_recovery_pending_metadata_saves[file_path] = (
            _PendingMetadataSaveReplay(
                file_path=file_path,
                data=data.copy(),
                changed_fields=merged_changed_fields,
                source=str(source),
            )
        )

    def _record_db_redo_warning(self, message: str) -> None:
        text = str(message).strip()
        if not text:
            return
        if text in self._db_recovery_pending_redo_messages:
            return
        self._db_recovery_pending_redo_messages.append(text)

    def _on_metadata_save_worker_failure(self, payload: object) -> None:
        if not isinstance(payload, dict):
            return

        fault = payload.get("fault")
        file_path = str(payload.get("file_path") or "")
        data = payload.get("data")
        changed_fields = {
            str(field) for field in (payload.get("changed_fields") or set()) if field
        }
        source = str(payload.get("source") or "metadata_save")
        safe_to_replay = bool(payload.get("safe_to_replay"))
        error_message = str(payload.get("error_message") or "").strip()
        if (
            safe_to_replay
            and isinstance(fault, MetadataDBFault)
            and (fault.is_transient or fault.is_storage_full)
            and file_path
            and isinstance(data, dict)
        ):
            self._queue_replayable_metadata_save(
                file_path=file_path,
                data=data,
                changed_fields=changed_fields or set(data.keys()),
                source=source,
            )
            return

        if error_message:
            self._record_db_redo_warning(
                f"An in-progress metadata save could not be finished ({source}). "
                "Please redo that action after recovery."
            )

    def _on_db_fault_reported(self, fault: object) -> None:
        if self._shutdown_started or not isinstance(fault, MetadataDBFault):
            return

        self._db_recovery_affected_folders.add(fault.folder_path)
        if fault.is_storage_full:
            self._on_storage_full_reported(
                StorageWriteFault(
                    target_path=fault.db_path,
                    operation=fault.operation,
                    error_message=fault.error_message,
                )
            )
            return

        if not self._db_recovery_active:
            self._db_recovery_active = True
            self._db_recovery_rebuild_attempted = False
            self.media_manager.pause_processing()
            self.status_bar.showMessage("Reconnecting metadata cache...", 0)
        self._schedule_db_recovery_probe(immediate=fault.path_available)

    def _schedule_db_recovery_probe(self, *, immediate: bool = False) -> None:
        if not self._db_recovery_active:
            return
        interval_ms = 0 if immediate else 1000
        if self._db_recovery_probe_timer.isActive():
            self._db_recovery_probe_timer.stop()
        self._db_recovery_probe_timer.start(interval_ms)

    def _replay_pending_metadata_saves(self) -> tuple[bool, set[str]]:
        changed_fields: set[str] = set()
        for file_path, pending in list(
            self._db_recovery_pending_metadata_saves.items()
        ):
            try:
                db = self.db_manager.get_db_for_image(file_path)
                db.save_metadata(file_path, pending.data)
            except MetadataDBUnavailableError as exc:
                if exc.fault.is_transient or exc.fault.is_storage_full:
                    return False, changed_fields
                self._record_db_redo_warning(
                    "Some metadata changes could not be replayed automatically. "
                    "Please redo those actions after recovery."
                )
                return False, changed_fields
            except Exception:
                logger.exception(
                    "Unexpected failure while replaying metadata save for %s",
                    file_path,
                )
                self._record_db_redo_warning(
                    "Some metadata changes could not be replayed automatically. "
                    "Please redo those actions after recovery."
                )
                return False, changed_fields

            changed_fields.update(pending.changed_fields)
            self._db_recovery_pending_metadata_saves.pop(file_path, None)
        return True, changed_fields

    def _refresh_workspace_after_db_recovery(
        self,
        *,
        clear_metadata_folders: list[str] | None = None,
        changed_fields: set[str] | None = None,
    ) -> None:
        if clear_metadata_folders:
            clear_metadata_cache_for_folders(list(clear_metadata_folders))

        self.db_manager.close_all()
        self.status_bar.reset()
        self._invalidate_workspace_items_for_reload()
        self.media_manager.pause_processing()
        priming = self.media_manager.reset_for_folder(
            [item.path for item in self.photo_model.all_photos],
            list(self.photo_model.source_folders),
        )
        self._apply_cached_editable_metadata_for_items(self._items_by_path, priming)
        if self._last_visible_paths:
            self.media_manager.update_visible(self._last_visible_paths)
        self.media_manager.resume_processing()
        self.grid.on_scroll(self.grid.scrollbar.value())

        fields = (
            {str(field) for field in changed_fields if field}
            if changed_fields
            else self._metadata_recovery_refresh_fields()
        )
        self.sync_model_after_metadata_update(
            fields,
            source="db_recovery",
        )

    def _show_pending_db_redo_warning(self) -> None:
        if not self._db_recovery_pending_redo_messages:
            return

        text = "\n\n".join(self._db_recovery_pending_redo_messages)
        self._db_recovery_pending_redo_messages.clear()
        QMessageBox.warning(
            self,
            "Metadata Cache Recovery",
            text,
        )

    def _finish_db_recovery(
        self,
        *,
        rebuilt_folders: list[str] | None = None,
    ) -> None:
        self._db_recovery_active = False
        self._db_recovery_affected_folders.clear()
        if self._db_recovery_probe_timer.isActive():
            self._db_recovery_probe_timer.stop()
        self.status_bar.clearMessage()
        self.status_bar.set_has_errors(self.media_manager.has_errors())

        if rebuilt_folders:
            self._record_db_redo_warning(
                "The metadata cache had to be rebuilt for one or more folders. "
                "Cache-only metadata changes may need to be redone."
            )
        self._show_pending_db_redo_warning()

    def _relaunch_after_db_recovery_failure(self, message: str) -> None:
        QMessageBox.critical(
            self,
            "Metadata Cache Recovery",
            message,
        )
        self._persist_window_state()
        sync_qsettings_store()
        self.shutdown_for_quit()

        if self._launch_command:
            try:
                subprocess.Popen(self._launch_command, close_fds=True)
            except Exception:
                logger.exception("Failed to relaunch application")

        app = QApplication.instance()
        if app is not None:
            app.quit()

    def _probe_db_recovery(self) -> None:
        if not self._db_recovery_active:
            return

        rebuild_folders: set[str] = set()
        for folder_path in sorted(self._db_recovery_affected_folders):
            allow_create = any(
                os.path.dirname(file_path) == folder_path
                for file_path in self._db_recovery_pending_metadata_saves
            )
            healthy, fault = self.db_manager.probe_folder_health(
                folder_path,
                allow_create=allow_create,
            )
            if healthy:
                continue
            if fault is not None and fault.is_storage_full:
                self._db_recovery_active = False
                self._on_db_fault_reported(fault)
                return
            if fault is None or fault.is_transient:
                self._schedule_db_recovery_probe(immediate=False)
                return
            rebuild_folders.add(folder_path)

        if rebuild_folders:
            try:
                self._db_recovery_pending_metadata_saves.clear()
                self._refresh_workspace_after_db_recovery(
                    clear_metadata_folders=sorted(rebuild_folders),
                    changed_fields=self._metadata_recovery_refresh_fields(),
                )
            except Exception as exc:
                logger.exception("Failed to rebuild metadata cache after DB fault")
                self._relaunch_after_db_recovery_failure(
                    "The metadata cache could not be recovered automatically.\n\n"
                    f"{exc}\n\nThe application will relaunch."
                )
                return
            self._finish_db_recovery(rebuilt_folders=sorted(rebuild_folders))
            return

        replay_completed, changed_fields = self._replay_pending_metadata_saves()
        if not replay_completed:
            self._schedule_db_recovery_probe(immediate=False)
            return

        try:
            self._refresh_workspace_after_db_recovery(changed_fields=changed_fields)
        except Exception as exc:
            logger.exception("Failed to refresh workspace after DB recovery")
            self._relaunch_after_db_recovery_failure(
                "The metadata cache recovered, but the workspace could not be "
                f"reloaded safely.\n\n{exc}\n\nThe application will relaunch."
            )
            return

        self._finish_db_recovery()

    def _on_storage_full_reported(self, fault: object) -> None:
        if self._shutdown_started or not isinstance(fault, StorageWriteFault):
            return

        self._storage_full_fault = fault
        if self._storage_full_active:
            return

        self._storage_full_active = True
        self.media_manager.pause_processing()
        self.status_bar.showMessage(
            "Cache storage is full. Free space, then choose Retry.",
            0,
        )
        if self._db_recovery_probe_timer.isActive():
            self._db_recovery_probe_timer.stop()

        if self._storage_full_dialog_scheduled:
            return
        self._storage_full_dialog_scheduled = True
        QTimer.singleShot(0, self._show_storage_full_recovery_dialog)

    def _probe_cache_storage_full(self) -> StorageWriteFault | None:
        try:
            probe_storage_write(
                get_cache_base_dir(),
                operation="probe_cache_storage",
            )
        except StorageFullError as exc:
            return exc.fault
        return None

    def _retry_after_storage_full(self) -> StorageWriteFault | None:
        probe_fault = self._probe_cache_storage_full()
        if probe_fault is not None:
            self._storage_full_fault = probe_fault
            return probe_fault

        try:
            self.db_manager.close_all()
            for folder_path in sorted(self._db_recovery_affected_folders):
                healthy, db_fault = self.db_manager.probe_folder_health(
                    folder_path,
                    allow_create=True,
                    require_write=True,
                )
                if healthy:
                    continue
                if db_fault is None:
                    fault = StorageWriteFault(
                        target_path=str(get_cache_base_dir()),
                        operation="probe_metadata_write",
                        error_message="The metadata cache is still unavailable.",
                    )
                else:
                    fault = StorageWriteFault(
                        target_path=db_fault.db_path,
                        operation=db_fault.operation,
                        error_message=db_fault.error_message,
                    )
                self._storage_full_fault = fault
                return fault

            replay_completed, changed_fields = self._replay_pending_metadata_saves()
            if not replay_completed:
                return self._storage_full_fault or StorageWriteFault(
                    target_path=str(get_cache_base_dir()),
                    operation="replay_metadata",
                    error_message="The metadata cache is still unavailable.",
                )

            self._refresh_workspace_after_db_recovery(
                changed_fields=changed_fields,
            )
        except StorageFullError as exc:
            self._storage_full_fault = exc.fault
            return exc.fault
        except MetadataDBUnavailableError as exc:
            if exc.fault.is_storage_full:
                fault = StorageWriteFault(
                    target_path=exc.fault.db_path,
                    operation=exc.fault.operation,
                    error_message=exc.fault.error_message,
                )
                self._storage_full_fault = fault
                return fault
            logger.warning(
                "Cache retry failed because metadata remains unavailable: %s",
                exc,
            )
            return StorageWriteFault(
                target_path=exc.fault.db_path,
                operation=exc.fault.operation,
                error_message=exc.fault.error_message,
            )
        except OSError as exc:
            fault = storage_full_fault_from_error(
                exc,
                target_path=get_cache_base_dir(),
                operation="recover_cache_storage",
            )
            if fault is None:
                fault = StorageWriteFault(
                    target_path=str(get_cache_base_dir()),
                    operation="recover_cache_storage",
                    error_message=str(exc) or exc.__class__.__name__,
                )
            self._storage_full_fault = fault
            return fault
        except Exception as exc:
            logger.exception("Failed to recover after cache storage became full")
            fault = StorageWriteFault(
                target_path=str(get_cache_base_dir()),
                operation="recover_cache_storage",
                error_message=str(exc) or exc.__class__.__name__,
            )
            self._storage_full_fault = fault
            return fault

        self.media_manager.clear_storage_full_fault()
        self._finish_db_recovery()
        return None

    def _show_storage_full_recovery_dialog(self) -> None:
        self._storage_full_dialog_scheduled = False
        if self._shutdown_started or not self._storage_full_active:
            return

        fault = self._storage_full_fault
        if fault is None:
            self._storage_full_active = False
            return

        recovered = wait_for_storage_retry(
            parent=self,
            fault=fault,
            retry=self._retry_after_storage_full,
            title="Cache Storage Full",
            headline=(
                "PiqoPiqo cannot write metadata or thumbnails because the "
                "configured cache storage is full."
            ),
            retry_description=(
                "Free space on the storage volume, then choose Retry. "
                "Exit PiqoPiqo closes the application safely."
            ),
        )
        self._storage_full_active = False
        self._storage_full_fault = None
        if recovered:
            return
        self._quit_after_storage_full()

    def _quit_after_storage_full(self) -> None:
        self.media_manager.pause_processing()
        self.close()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def _wait_for_cache_storage_before_action(self) -> bool:
        fault = self._probe_cache_storage_full()
        if fault is None:
            return True

        recovered = wait_for_storage_retry(
            parent=self,
            fault=fault,
            retry=self._probe_cache_storage_full,
            title="Cache Storage Full",
            headline=(
                "PiqoPiqo cannot continue because the configured cache storage is full."
            ),
            retry_description=(
                "Free space on the storage volume, then choose Retry. "
                "Exit PiqoPiqo closes the application safely."
            ),
        )
        if recovered:
            return True
        self._quit_after_storage_full()
        return False

    def _handle_interrupted_db_action(self, *, action_name: str) -> None:
        self._record_db_redo_warning(
            f"{action_name} was interrupted while the metadata cache was unavailable. "
            "Please reconnect the cache disk and redo that action after recovery."
        )

    def _capture_grid_viewport_snapshot(self) -> dict:
        visible_paths = self.grid.get_viewport_visible_paths()
        visible_indices = self.grid.get_viewport_visible_indices()
        top_row = int(self.grid.scrollbar.value())
        visible_rows_by_path: dict[str, int] = {}
        if self.grid.n_cols > 0:
            for index in visible_indices:
                if 0 <= index < len(self.grid.items_data):
                    path = self.grid.items_data[index].path
                    visible_rows_by_path[path] = (index // self.grid.n_cols) - top_row

        visible_anchor_path = None
        anchor_index = self.grid._choose_anchor_from_current_selection()
        if 0 <= anchor_index < len(self.grid.items_data):
            candidate = self.grid.items_data[anchor_index].path
            if self.grid.items_data[anchor_index].is_selected:
                if candidate in visible_rows_by_path:
                    visible_anchor_path = candidate

        return {
            "photo_list_paths": [item.path for item in self.images_data],
            "visible_paths": visible_paths,
            "selected_visible_paths": self.grid.get_viewport_selected_paths(),
            "visible_rows_by_path": visible_rows_by_path,
            "visible_anchor_path": visible_anchor_path,
        }

    def _ensure_grid_path_visible(self, path: str | None) -> bool:
        if not path:
            return False
        index = self.grid.get_index_for_path(path)
        if index is None:
            return False
        self.grid._ensure_visible(index, navigation_activity=False)
        return True

    def _pick_grid_viewport_fallback_target(
        self,
        previous_visible_paths: list[str],
        old_photo_list_paths: list[str],
        new_photo_list_paths: list[str],
        visible_rows_by_path: dict[str, int],
    ) -> tuple[str | None, int | None]:
        """Pick a fallback target near the previous viewport when filter removes it."""
        if not previous_visible_paths or not new_photo_list_paths:
            return (None, None)

        old_index_by_path = {path: i for i, path in enumerate(old_photo_list_paths)}
        previous_indices = [
            old_index_by_path[path]
            for path in previous_visible_paths
            if path in old_index_by_path
        ]
        if not previous_indices:
            return (None, None)

        best_path = None
        best_row = None
        best_score = None
        for path in new_photo_list_paths:
            old_index = old_index_by_path.get(path)
            if old_index is None:
                continue
            nearest_old_visible_index = min(
                previous_indices,
                key=lambda prev_idx: (abs(old_index - prev_idx), prev_idx),
            )
            score = (
                abs(old_index - nearest_old_visible_index),
                old_index,
                nearest_old_visible_index,
            )
            if best_score is None or score < best_score:
                best_path = path
                best_row = visible_rows_by_path.get(
                    old_photo_list_paths[nearest_old_visible_index]
                )
                best_score = score
        return (best_path, best_row)

    def _pick_filter_fallback_target(
        self,
        previous_visible_paths: list[str],
        old_photo_list_paths: list[str],
        new_photo_list_paths: list[str],
        visible_rows_by_path: dict[str, int],
    ) -> tuple[str | None, int | None]:
        return self._pick_grid_viewport_fallback_target(
            previous_visible_paths,
            old_photo_list_paths,
            new_photo_list_paths,
            visible_rows_by_path,
        )

    def _pick_grid_viewport_restore_target(
        self,
        snapshot: dict,
        new_photo_list_paths: list[str],
    ) -> tuple[str | None, int | None]:
        new_path_set = set(new_photo_list_paths)
        visible_rows_by_path = snapshot.get("visible_rows_by_path") or {}

        visible_anchor_path = snapshot.get("visible_anchor_path")
        if visible_anchor_path in new_path_set:
            return (visible_anchor_path, visible_rows_by_path.get(visible_anchor_path))

        for key in ("selected_visible_paths", "visible_paths"):
            for path in snapshot.get(key, []):
                if path in new_path_set:
                    return (path, visible_rows_by_path.get(path))

        return self._pick_grid_viewport_fallback_target(
            snapshot.get("visible_paths", []),
            snapshot.get("photo_list_paths", []),
            new_photo_list_paths,
            visible_rows_by_path,
        )

    def _pick_filter_restore_target(
        self,
        snapshot: dict,
        new_photo_list_paths: list[str],
    ) -> tuple[str | None, int | None]:
        return self._pick_grid_viewport_restore_target(
            snapshot,
            new_photo_list_paths,
        )

    def _restore_grid_viewport_after_sort_change(self, snapshot: dict) -> None:
        new_photo_list_paths = [item.path for item in self.images_data]
        target_path, preferred_row = self._pick_grid_viewport_restore_target(
            snapshot,
            new_photo_list_paths,
        )
        if target_path is None:
            return

        selected_visible_paths = set(snapshot.get("selected_visible_paths", []))
        if (
            target_path in selected_visible_paths
            and preferred_row is not None
            and self.grid._ensure_path_at_viewport_row(
                target_path,
                preferred_row,
                navigation_activity=False,
            )
        ):
            return
        self._ensure_grid_path_visible(target_path)

    def _restore_grid_viewport_from_snapshot(self, snapshot: dict) -> None:
        new_photo_list_paths = [item.path for item in self.images_data]
        target_path, preferred_row = self._pick_grid_viewport_restore_target(
            snapshot,
            new_photo_list_paths,
        )
        if target_path is None:
            return
        if preferred_row is not None and self.grid._ensure_path_at_viewport_row(
            target_path,
            preferred_row,
            navigation_activity=False,
        ):
            return
        self._ensure_grid_path_visible(target_path)

    def _restore_grid_viewport_after_filter_change(self, snapshot: dict) -> None:
        self._restore_grid_viewport_from_snapshot(snapshot)

    def _selection_paths_include_hidden_loaded_items(self, paths: list[str]) -> bool:
        if not paths:
            return False

        visible_paths = {item.path for item in self.images_data}
        loaded_paths = {item.path for item in self.photo_model.all_photos}
        return any(path in loaded_paths and path not in visible_paths for path in paths)

    def select_paths_in_grid(
        self,
        paths: list[str],
        *,
        anchor_path: str | None = None,
        reveal_path: str | None = None,
        clear_filter_for_hidden: bool = False,
        label_filter_after_clear: str | None = None,
    ) -> None:
        if clear_filter_for_hidden:
            has_hidden_loaded_items = self._selection_paths_include_hidden_loaded_items(
                paths
            )
            if has_hidden_loaded_items:
                self.filter_panel.clear_filter(label_name=label_filter_after_clear)
                deferred_paths = list(paths)
                deferred_anchor_path = anchor_path
                deferred_reveal_path = reveal_path

                def _select_after_filter_clear() -> None:
                    self.select_paths_in_grid(
                        deferred_paths,
                        anchor_path=deferred_anchor_path,
                        reveal_path=deferred_reveal_path,
                    )

                QTimer.singleShot(0, _select_after_filter_clear)
                return

        if not self.images_data:
            self.grid.select_paths([], anchor_path=None)
            return

        current_paths = {item.path for item in self.images_data}
        visible_paths = [path for path in paths if path in current_paths]
        self.grid.select_paths(visible_paths, anchor_path=anchor_path)
        target_reveal = reveal_path or anchor_path
        if target_reveal is None and visible_paths:
            target_reveal = visible_paths[0]
        self._ensure_grid_path_visible(target_reveal)

    def _on_filter_changed(self, criteria: FilterCriteria):
        """Handle filter change.

        Args:
            criteria: Filter criteria to apply.
        """
        normalized = self.photo_model.normalize_filter_criteria(criteria)
        if normalized == self._current_filter:
            return

        snapshot = self._capture_grid_viewport_snapshot()
        self._current_filter = normalized
        self._pending_filter_criteria = normalized
        self._pending_filter_snapshot = snapshot
        if self._filter_apply_scheduled:
            return
        self._filter_apply_scheduled = True
        QTimer.singleShot(0, self._apply_pending_filter_change)

    def _apply_pending_filter_change(self) -> None:
        self._filter_apply_scheduled = False
        criteria = self._pending_filter_criteria
        snapshot = self._pending_filter_snapshot
        self._pending_filter_criteria = None
        self._pending_filter_snapshot = None
        if snapshot is None:
            return
        started = time.perf_counter()
        total_before = len(self.photo_model.all_photos)

        self._next_model_change_fast_first_paint = True
        changed = self.photo_model.set_filter(criteria)
        after_filter = time.perf_counter()
        if not changed:
            self._next_model_change_fast_first_paint = False

        if changed:
            self._restore_grid_viewport_after_filter_change(snapshot)
        after_restore = time.perf_counter()

        criteria_folder = criteria.folder if criteria is not None else None
        criteria_labels = sorted(criteria.labels) if criteria is not None else []
        criteria_no_label = criteria.include_no_label if criteria is not None else False
        criteria_search = criteria.search_text if criteria is not None else ""
        grid_ms = self._last_model_change_grid_ms if changed else 0.0

        logger.debug(
            "Deferred filter apply completed: "
            "folder=%r labels=%s include_no_label=%s search=%r "
            "result=%d/%d changed=%s model=%.1fms grid=%.1fms "
            "restore=%.1fms total=%.1fms",
            criteria_folder,
            criteria_labels,
            criteria_no_label,
            criteria_search,
            len(self.photo_model.photos),
            total_before,
            changed,
            (after_filter - started) * 1000.0,
            grid_ms,
            (after_restore - after_filter) * 1000.0,
            (after_restore - started) * 1000.0,
        )

    def _create_menu_bar(self):
        menubar = self.menuBar()
        file_menu = menubar.addMenu("File")

        favorite_open_action = QAction("Open Favorite Folder...", self)
        favorite_open_action.triggered.connect(self._on_open_from_favorite_folder)
        file_menu.addAction(favorite_open_action)
        self._open_from_favorite_action = favorite_open_action
        self._refresh_open_from_favorite_action_visibility()

        open_action = QAction("Open Folder...", self)
        open_action.setShortcut("Ctrl+O")
        open_action.triggered.connect(self.on_open)
        file_menu.addAction(open_action)

        open_recent_menu = file_menu.addMenu("Open Recent")
        open_recent_menu.setToolTipsVisible(True)
        self._open_recent_menu = open_recent_menu
        self._refresh_open_recent_menu()

        file_menu.addSeparator()

        workspace_property_action = QAction("Property...", self)
        workspace_property_action.triggered.connect(self._on_open_workspace_properties)
        file_menu.addAction(workspace_property_action)

        file_menu.addSeparator()

        settings_label = "Preferences..."
        settings_action = QAction(settings_label, self)
        settings_action.triggered.connect(self.on_settings)
        # On macOS, Qt relocates this from File to the standard app menu.
        settings_action.setMenuRole(QAction.MenuRole.PreferencesRole)
        settings_action.setShortcut(QKeySequence.Preferences)
        file_menu.addAction(settings_action)

        quit_action = QAction(f"Quit {APP_NAME}", self)
        quit_action.setMenuRole(QAction.MenuRole.QuitRole)
        quit_action.setShortcut("Ctrl+Q")
        quit_action.triggered.connect(self.close)
        file_menu.addAction(quit_action)
        self._quit_action = quit_action

        # Edit menu
        edit_menu = menubar.addMenu("Edit")

        self._undo_label_action = QAction("Undo label", self)
        self._undo_label_action.setEnabled(False)
        self._undo_label_action.triggered.connect(self._on_undo_redo_label)
        edit_menu.addAction(self._undo_label_action)

        edit_menu.addSeparator()

        regenerate_exif_action = QAction("Reload EXIF", self)
        regenerate_exif_action.triggered.connect(self.on_reload_exif)
        edit_menu.addAction(regenerate_exif_action)

        edit_menu.addSeparator()

        find_replace_action = QAction("Find && Replace...", self)
        find_replace_action.triggered.connect(self._on_local_find_replace)
        edit_menu.addAction(find_replace_action)

        # Image menu
        image_menu = menubar.addMenu("Image")

        rotate_left_action = QAction("Rotate Left", self)
        rotate_left_action.triggered.connect(self._on_rotate_left)
        image_menu.addAction(rotate_left_action)

        rotate_right_action = QAction("Rotate Right", self)
        rotate_right_action.triggered.connect(self._on_rotate_right)
        image_menu.addAction(rotate_right_action)

        # View menu
        view_menu = menubar.addMenu("View")

        # Sort submenu
        sort_menu = view_menu.addMenu("Sort By")
        sort_group = QActionGroup(self)
        sort_group.setExclusive(True)

        sort_time = QAction("Time Taken", self, checkable=True)
        sort_time.triggered.connect(lambda: self._set_sort_order(SortOrder.TIME_TAKEN))
        sort_group.addAction(sort_time)
        sort_menu.addAction(sort_time)

        sort_name = QAction("File Name", self, checkable=True, checked=True)
        sort_name.triggered.connect(lambda: self._set_sort_order(SortOrder.FILE_NAME))
        sort_group.addAction(sort_name)
        sort_menu.addAction(sort_name)

        sort_folder = QAction("File Name by Folder", self, checkable=True)
        sort_folder.triggered.connect(
            lambda: self._set_sort_order(SortOrder.FILE_NAME_BY_FOLDER)
        )
        sort_group.addAction(sort_folder)
        sort_menu.addAction(sort_folder)

        self._sort_actions = {
            SortOrder.TIME_TAKEN: sort_time,
            SortOrder.FILE_NAME: sort_name,
            SortOrder.FILE_NAME_BY_FOLDER: sort_folder,
        }

        # Tools menu
        tools_menu = menubar.addMenu("Tools")

        copy_sd_action = QAction("Copy from SD...", self)
        copy_sd_action.triggered.connect(self._on_copy_from_sd)
        tools_menu.addAction(copy_sd_action)

        tools_menu.addSeparator()

        apply_gpx_action = QAction("Apply GPX...", self)
        apply_gpx_action.triggered.connect(self._on_apply_gpx)
        tools_menu.addAction(apply_gpx_action)

        clear_gpx_action = QAction("Clear GPS...", self)
        clear_gpx_action.triggered.connect(self._on_clear_gps)
        tools_menu.addAction(clear_gpx_action)

        tools_menu.addSeparator()

        manual_lens_action = QAction("Set Lens Info ...", self)
        manual_lens_action.triggered.connect(self._on_set_lens_info)
        tools_menu.addAction(manual_lens_action)

        tools_menu.addSeparator()

        archive_action = QAction("Archive...", self)
        archive_action.triggered.connect(self._on_archive)
        tools_menu.addAction(archive_action)

        clean_cache_action = QAction("Clean cache...", self)
        clean_cache_action.triggered.connect(self._on_clean_cache)
        tools_menu.addAction(clean_cache_action)

        tools_menu.addSeparator()

        save_exif_action = QAction("Save EXIF...", self)
        save_exif_action.triggered.connect(self._on_save_exif)
        tools_menu.addAction(save_exif_action)

        save_metadata_json_action = QAction("Save Metadata JSON...", self)
        save_metadata_json_action.triggered.connect(self._on_save_metadata_json)
        tools_menu.addAction(save_metadata_json_action)

        load_metadata_json_action = QAction("Load Metadata JSON...", self)
        load_metadata_json_action.triggered.connect(self._on_load_metadata_json)
        tools_menu.addAction(load_metadata_json_action)

        flickr_menu = menubar.addMenu("Flickr")

        upload_flickr_action = QAction("Upload to Flickr...", self)
        upload_flickr_action.triggered.connect(self._on_upload_to_flickr)
        flickr_menu.addAction(upload_flickr_action)

        flickr_menu.addSeparator()

        reorder_flickr_action = QAction("Reorder Albums...", self)
        reorder_flickr_action.triggered.connect(self._on_reorder_flickr_albums)
        flickr_menu.addAction(reorder_flickr_action)

        flickr_find_replace_action = QAction("Find && Replace...", self)
        flickr_find_replace_action.triggered.connect(self._on_flickr_find_replace)
        flickr_menu.addAction(flickr_find_replace_action)

        help_menu = menubar.addMenu("Help")
        about_action = QAction(f"About {APP_NAME}", self)
        about_action.setMenuRole(QAction.MenuRole.AboutRole)
        about_action.triggered.connect(self.on_about)
        help_menu.addAction(about_action)

        self._tool_shortcut_actions = {
            Shortcut.UNDO_REDO_LABEL: self._undo_label_action,
            Shortcut.COPY_FROM_SD: copy_sd_action,
            Shortcut.APPLY_GPX: apply_gpx_action,
            Shortcut.UPLOAD_TO_FLICKR: upload_flickr_action,
        }
        self._refresh_tool_shortcuts()
        self._initialize_fullscreen_menu_action_policy()

    def _refresh_tool_shortcuts(self) -> None:
        shortcuts = get_user_setting(UserSettingKey.SHORTCUTS)
        for key, action in self._tool_shortcut_actions.items():
            action.setShortcut(parse_shortcut(lookup_shortcut(shortcuts, key) or ""))

    def _initialize_fullscreen_menu_action_policy(self) -> None:
        self._fullscreen_menu_managed_actions = self._collect_menu_actions_for_policy()
        self._fullscreen_menu_allowed_actions = {self._quit_action}
        self._fullscreen_menu_action_restore_state.clear()
        self._fullscreen_menu_policy_active = False

    def _collect_menu_actions_for_policy(self) -> list[QAction]:
        managed_actions: list[QAction] = []
        seen_action_ids: set[int] = set()

        def _add_action(action: QAction) -> None:
            action_id = id(action)
            if action_id in seen_action_ids:
                return
            seen_action_ids.add(action_id)
            managed_actions.append(action)

            submenu = action.menu()
            if submenu is None:
                return
            for submenu_action in submenu.actions():
                _add_action(submenu_action)

        for top_level_action in self.menuBar().actions():
            _add_action(top_level_action)

        return managed_actions

    def _set_fullscreen_menu_action_policy(self, enabled: bool) -> None:
        if enabled:
            if self._fullscreen_menu_policy_active:
                return
            self._fullscreen_menu_action_restore_state.clear()
            for action in self._fullscreen_menu_managed_actions:
                if action in self._fullscreen_menu_allowed_actions:
                    continue
                self._fullscreen_menu_action_restore_state[action] = action.isEnabled()
                action.setEnabled(False)
            self._fullscreen_menu_policy_active = True
            return

        if not self._fullscreen_menu_policy_active:
            return
        for action, was_enabled in self._fullscreen_menu_action_restore_state.items():
            try:
                action.setEnabled(was_enabled)
            except RuntimeError:
                continue
        self._fullscreen_menu_action_restore_state.clear()
        self._fullscreen_menu_policy_active = False

    def on_about(self):
        show_about(self)

    def on_settings(self):
        self.open_settings()

    def open_settings(self, tab_title: str | None = None) -> None:
        dialog = SettingsDialog(self, initial_tab_title=tab_title)
        with managed_modal_dialog(dialog):
            dialog.setting_saved.connect(self._on_setting_saved)
            dialog.exec()
            changed_keys = set(dialog.changed_keys)
        self._apply_settings_changes(changed_keys)

    def open_settings_for_key(self, key: UserSettingKey) -> None:
        self.open_settings(tab_title=get_settings_tab_title_for_key(key))

    def _on_setting_saved(self, key: object) -> None:
        resolved_key = (
            key if isinstance(key, UserSettingKey) else UserSettingKey(str(key))
        )
        self._apply_settings_changes({resolved_key})

    def _on_qgis_map_requested(self, photo_path: str, lat: float, lon: float) -> None:
        if (
            self._shutdown_started
            or self.edit_panel is None
            or self._qgis_photo_worker is not None
            or not self.root_folder
        ):
            return

        settings = get_user_setting(UserSettingKey.QGIS_REMOTE_CONTROL)
        if not settings.enabled:
            return
        timeout_ms = get_runtime_setting(
            RuntimeSettingKey.QGIS_REMOTE_CONTROL_TIMEOUT_MS
        )
        worker = QgisPhotoWorker(
            photo_path,
            self.root_folder,
            settings,
            timeout_ms,
            coordinates=(lat, lon),
            zoom=get_user_setting(UserSettingKey.QGIS_REMOTE_CONTROL_ZOOM),
        )
        worker.signals.finished.connect(
            self._on_qgis_map_finished, Qt.ConnectionType.QueuedConnection
        )
        self.edit_panel.start_qgis_map_request()
        self._qgis_photo_worker = worker
        QThreadPool.globalInstance().start(worker)

    def _on_qgis_map_finished(self, result: QgisMapResult | None) -> None:
        self._qgis_photo_worker = None
        if not self._shutdown_started and self.edit_panel is not None:
            self.edit_panel.finish_qgis_map_request(result)

    def _get_grid_num_column_bounds(self) -> tuple[int, int]:
        min_cols = max(
            1,
            int(get_runtime_setting(RuntimeSettingKey.GRID_NUM_COLUMNS_MIN)),
        )
        max_cols = max(
            1,
            int(get_runtime_setting(RuntimeSettingKey.GRID_NUM_COLUMNS_MAX)),
        )
        if max_cols < min_cols:
            max_cols = min_cols
        return min_cols, max_cols

    def _clamp_grid_num_columns(self, value: object) -> int:
        min_cols, max_cols = self._get_grid_num_column_bounds()
        try:
            requested = int(value)
        except (TypeError, ValueError):
            requested = min_cols
        return max(min_cols, min(requested, max_cols))

    def _apply_grid_num_columns(self, value: object, *, persist: bool) -> None:
        min_cols, max_cols = self._get_grid_num_column_bounds()
        columns = self._clamp_grid_num_columns(value)
        restore_snapshot = None
        if columns != self.grid.n_cols:
            restore_snapshot = self._capture_grid_viewport_snapshot()
        self.grid.set_num_columns(columns)
        self.column_selector.set_value(columns, min_cols, max_cols)
        if persist:
            get_state().set(StateKey.NUM_COLUMNS, columns)
        if restore_snapshot is not None:
            self._restore_grid_viewport_from_snapshot(restore_snapshot)

    def _on_column_selector_decrement(self) -> None:
        self._apply_grid_num_columns(self.grid.n_cols - 1, persist=True)

    def _on_column_selector_increment(self) -> None:
        self._apply_grid_num_columns(self.grid.n_cols + 1, persist=True)

    def _on_main_splitter_moved(self, _pos: int, _index: int) -> None:
        if self._main_splitter.count() < 2:
            return
        sizes = self._main_splitter.sizes()
        if len(sizes) < 2:
            return
        right_size = int(sizes[1])
        if right_size > 0:
            self._right_sidebar_restore_size = right_size
            self._right_sidebar_collapsed = False

    def _capture_sidebar_toggle_viewport_restore_context(
        self,
    ) -> tuple[int, str | None, int | None]:
        grid = getattr(self, "grid", None)
        if grid is None:
            return (0, None, None)

        previous_rows = int(getattr(grid, "n_rows", 0))
        visible_paths = list(grid.get_viewport_visible_paths())
        if visible_paths:
            return (previous_rows, visible_paths[0], 0)

        return (previous_rows, None, None)

    def _restore_grid_viewport_after_sidebar_toggle(
        self,
        previous_rows: int,
        target_path: str | None,
        preferred_row: int | None,
    ) -> None:
        grid = getattr(self, "grid", None)
        if grid is None or not target_path:
            return
        if preferred_row is not None and grid._ensure_path_at_viewport_row(
            target_path,
            preferred_row,
            navigation_activity=False,
        ):
            return
        self._ensure_grid_path_visible(target_path)

    def _toggle_right_sidebar_collapsed(self) -> None:
        if self._main_splitter.count() < 2:
            return

        grid = getattr(self, "grid", None)
        previous_rows, target_path, preferred_row = (
            MainWindow._capture_sidebar_toggle_viewport_restore_context(self)
        )
        sizes = self._main_splitter.sizes()
        if len(sizes) < 2:
            return

        app = QApplication.instance()
        focus_widget = app.focusWidget() if app is not None else None
        restore_grid_focus = (
            grid is not None
            and focus_widget is not None
            and (focus_widget is grid or grid.isAncestorOf(focus_widget))
        )

        grid_size = max(0, int(sizes[0]))
        right_size = max(0, int(sizes[1]))
        total = grid_size + right_size
        if total <= 0:
            return

        if right_size > 0:
            self._right_sidebar_restore_size = right_size

        if right_size > 0 and not self._right_sidebar_collapsed:
            if grid is not None:
                grid.set_sidebar_collapsed_layout(True, fixed_rows=previous_rows)
            self._right_sidebar_collapsed = True
            self._main_splitter.setSizes([total, 0])
            MainWindow._restore_grid_viewport_after_sidebar_toggle(
                self, previous_rows, target_path, preferred_row
            )
            if restore_grid_focus:
                grid.setFocus(Qt.FocusReason.OtherFocusReason)
            return

        restore_size = self._right_sidebar_restore_size
        if restore_size is None:
            restore_size = max(120, int(total * 0.2))
        restore_size = max(1, min(int(restore_size), total))

        self._right_sidebar_collapsed = False
        self._main_splitter.setSizes([max(0, total - restore_size), restore_size])
        if grid is not None:
            grid.set_sidebar_collapsed_layout(False)
        MainWindow._restore_grid_viewport_after_sidebar_toggle(
            self, previous_rows, target_path, preferred_row
        )
        if restore_grid_focus and grid is not None:
            grid.setFocus(Qt.FocusReason.OtherFocusReason)

    def _apply_settings_changes(self, changed_keys: set[UserSettingKey]) -> None:
        if not changed_keys:
            return

        if UserSettingKey.FAVORITE_FOLDER in changed_keys:
            self._refresh_open_from_favorite_action_visibility()
            self._refresh_open_recent_menu()
            self._update_status_bar_folder_label()

        if UserSettingKey.CUSTOM_EXIF_FIELDS in changed_keys:
            self.media_manager.refresh_exif_field_keys(
                get_effective_exif_panel_field_keys()
            )
            self.exif_panel.refresh_fields()
            for item in self._items_by_path.values():
                item.exif_data = None
            self._reconcile_selection_and_panels()

        if UserSettingKey.STATUS_LABELS in changed_keys:
            self.filter_panel.reload_status_labels()
            self.grid.on_scroll(self.grid.scrollbar.value())
            if self._fullscreen_overlay is not None:
                self._fullscreen_overlay._update_color_swatch()
                self._fullscreen_overlay.update()

        if (
            UserSettingKey.SHOW_DESCRIPTION_FIELD in changed_keys
            and self.edit_panel is not None
        ):
            self.edit_panel.set_description_field_visible(
                bool(get_user_setting(UserSettingKey.SHOW_DESCRIPTION_FIELD))
            )

        if (
            UserSettingKey.SHOW_HIDDEN_METADATA_FIELDS_IF_NOT_EMPTY in changed_keys
            and self.edit_panel is not None
        ):
            self.edit_panel.set_show_hidden_metadata_fields_if_not_empty(
                bool(
                    get_user_setting(
                        UserSettingKey.SHOW_HIDDEN_METADATA_FIELDS_IF_NOT_EMPTY
                    )
                )
            )

        if (
            UserSettingKey.PROTECT_NON_TEXT_METADATA in changed_keys
            and self.edit_panel is not None
        ):
            self.edit_panel.set_non_text_metadata_protection(
                bool(get_user_setting(UserSettingKey.PROTECT_NON_TEXT_METADATA))
            )

        if self.edit_panel is not None and changed_keys & {
            UserSettingKey.MAP_LINKS,
            UserSettingKey.QGIS_REMOTE_CONTROL,
            UserSettingKey.QGIS_REMOTE_CONTROL_ZOOM,
        }:
            self.edit_panel.reload_map_links()

        if (
            UserSettingKey.FORCE_SRGB in changed_keys
            or UserSettingKey.SCREEN_COLOR_PROFILE in changed_keys
        ):
            refresh_main_screen_color_space_cache_macos()
            self.grid.invalidate_all_pixmap_caches()
            self.grid.on_scroll(self.grid.scrollbar.value())
            if self._fullscreen_overlay is not None:
                self._fullscreen_overlay._load_pixmap_at_current_index()
                self._fullscreen_overlay.update()

        if UserSettingKey.SHORTCUTS in changed_keys:
            self._refresh_tool_shortcuts()

        if changed_keys & {UserSettingKey.SHORTCUTS, UserSettingKey.STATUS_LABELS}:
            self._setup_shortcuts()

        if UserSettingKey.CACHE_BASE_DIR in changed_keys:
            try:
                set_cache_base_dir(get_user_setting(UserSettingKey.CACHE_BASE_DIR))
            except OSError as exc:
                logger.error("Failed to apply cache base dir setting: %s", exc)

    def _on_copy_from_sd(self):
        from .tools.copy_sd import launch_copy_sd

        launch_copy_sd(
            self,
            watcher_control=self._workspace_watcher,
        )

    def _on_archive(self):
        from .tools.archive import launch_archive

        launch_archive(self)

    def _on_clean_cache(self):
        from .tools.clean_cache import launch_clean_cache

        launch_clean_cache(self)

    def _on_apply_gpx(self):
        from .tools.gpx2exif.actions import launch_apply_gpx

        launch_apply_gpx(self)

    def _on_clear_gps(self):
        from .tools.gpx2exif.actions import launch_clear_gps

        launch_clear_gps(self)

    def _on_set_lens_info(self):
        from .tools.manual_lens import launch_manual_lens

        launch_manual_lens(self)

    def _on_local_find_replace(self):
        from .tools.edit_tools import launch_local_find_replace

        launch_local_find_replace(self)

    def _on_upload_to_flickr(self):
        manager = self._active_flickr_upload_manager
        if manager is not None and manager.is_running():
            QMessageBox.information(
                self,
                "Upload to Flickr",
                "A Flickr upload operation is already running.",
            )
            return
        if self._active_flickr_metadata_precheck_worker is not None:
            QMessageBox.information(
                self,
                "Upload to Flickr",
                "A Flickr upload metadata check is already running.",
            )
            return

        from .tools.flickr_tools import launch_flickr_upload

        launch_flickr_upload(self)

    def _on_reorder_flickr_albums(self):
        from .tools.flickr_tools import launch_flickr_reorder

        launch_flickr_reorder(self)

    def _on_flickr_find_replace(self):
        from .tools.flickr_tools import launch_flickr_find_replace

        launch_flickr_find_replace(self)

    @staticmethod
    def _canonicalize_recent_folder_path(folder_path: str | None) -> str:
        folder_text = str(folder_path or "").strip()
        if not folder_text:
            return ""
        return os.path.realpath(os.path.abspath(os.path.expanduser(folder_text)))

    @staticmethod
    def _normalize_recent_folder_entries(entries: object) -> list[str]:
        if isinstance(entries, tuple):
            entries = list(entries)
        if not isinstance(entries, list):
            return []

        normalized: list[str] = []
        seen: set[str] = set()
        for entry in entries:
            path = MainWindow._canonicalize_recent_folder_path(str(entry or ""))
            if not path or path in seen:
                continue
            seen.add(path)
            normalized.append(path)
        return normalized

    @staticmethod
    def _is_strict_descendant_path(path: str, ancestor: str) -> bool:
        candidate = MainWindow._canonicalize_recent_folder_path(path)
        parent = MainWindow._canonicalize_recent_folder_path(ancestor)
        if not candidate or not parent or candidate == parent:
            return False
        try:
            return os.path.commonpath([candidate, parent]) == parent
        except ValueError:
            return False

    @staticmethod
    def _format_folder_label_for_display(
        folder_path: str | None,
        favorite_folder_path: str | None,
    ) -> str:
        canonical = MainWindow._canonicalize_recent_folder_path(folder_path)
        if not canonical:
            return ""

        favorite_folder = MainWindow._canonicalize_recent_folder_path(
            favorite_folder_path
        )
        if favorite_folder and MainWindow._is_strict_descendant_path(
            canonical,
            favorite_folder,
        ):
            return os.path.relpath(canonical, favorite_folder)

        home_folder = MainWindow._canonicalize_recent_folder_path(
            os.path.expanduser("~")
        )
        if home_folder and MainWindow._is_strict_descendant_path(
            canonical,
            home_folder,
        ):
            return f"~/{os.path.relpath(canonical, home_folder)}"

        if canonical == os.sep:
            return canonical
        return canonical.rstrip(os.sep)

    def _get_recent_folder_menu_limit(self) -> int:
        try:
            limit = int(
                get_runtime_setting(RuntimeSettingKey.RECENT_FOLDERS_MENU_LIMIT)
            )
        except (TypeError, ValueError):
            return 10
        return max(0, limit)

    def _get_recent_folder_history(self) -> list[str]:
        return MainWindow._normalize_recent_folder_entries(
            get_state().get(StateKey.RECENT_FOLDERS)
        )

    def _set_recent_folder_history(self, entries: list[str]) -> None:
        normalized = MainWindow._normalize_recent_folder_entries(entries)
        normalized = normalized[: self._get_recent_folder_menu_limit() + 1]
        get_state().set(StateKey.RECENT_FOLDERS, normalized)
        self._refresh_open_recent_menu()

    def _remember_recent_folder_in_history(self, folder_path: str | None) -> None:
        canonical = MainWindow._canonicalize_recent_folder_path(folder_path)
        if not canonical:
            return

        entries = [canonical]
        entries.extend(
            entry for entry in self._get_recent_folder_history() if entry != canonical
        )
        self._set_recent_folder_history(entries)

    def _remove_recent_folder_from_history(self, folder_path: str | None) -> None:
        canonical = MainWindow._canonicalize_recent_folder_path(folder_path)
        if not canonical:
            return

        entries = [
            entry for entry in self._get_recent_folder_history() if entry != canonical
        ]
        self._set_recent_folder_history(entries)

    def _get_visible_recent_folder_history(self) -> list[str]:
        current_folder = MainWindow._canonicalize_recent_folder_path(self.root_folder)
        visible_entries: list[str] = []
        for entry in self._get_recent_folder_history():
            if current_folder and entry == current_folder:
                continue
            visible_entries.append(entry)
            if len(visible_entries) >= self._get_recent_folder_menu_limit():
                break
        return visible_entries

    def _format_recent_folder_label(self, folder_path: str) -> str:
        return MainWindow._format_folder_label_for_display(
            folder_path,
            self._get_configured_favorite_folder(),
        )

    def _refresh_open_recent_menu(self) -> None:
        menu = getattr(self, "_open_recent_menu", None)
        if menu is None:
            return

        menu.clear()
        recent_folders = self._get_visible_recent_folder_history()
        for folder_path in recent_folders:
            label = self._format_recent_folder_label(folder_path)
            action = QAction(label, self)
            action.setToolTip(folder_path)
            action.setStatusTip(folder_path)
            action.triggered.connect(
                lambda _checked=False, path=folder_path: self._on_open_recent_folder(
                    path
                )
            )
            menu.addAction(action)

        enabled = bool(recent_folders)
        menu.setEnabled(enabled)
        menu.menuAction().setEnabled(enabled)

    def _on_open_recent_folder(self, folder_path: str) -> None:
        canonical = MainWindow._canonicalize_recent_folder_path(folder_path)
        if not canonical or not os.path.isdir(canonical):
            missing_path = canonical or str(folder_path or "").strip()
            self._remove_recent_folder_from_history(folder_path)
            QMessageBox.warning(
                self,
                "Open Recent",
                f"The selected recent folder could not be found.\n\n{missing_path}",
            )
            return

        self._clear_filters_before_folder_load()
        self._load_folder(canonical, reset_grid_to_top=True)

    @staticmethod
    def _parent_directory_for_folder_dialog(folder_path: str | None) -> str:
        folder_text = str(folder_path or "").strip()
        if not folder_text:
            return ""

        normalized = os.path.realpath(os.path.abspath(os.path.expanduser(folder_text)))
        parent = os.path.dirname(normalized) or normalized
        if os.path.isdir(parent):
            return parent
        return ""

    def _set_folder_dialog_directory_hint_from_folder(
        self,
        folder_path: str | None,
    ) -> None:
        hint = self._parent_directory_for_folder_dialog(folder_path)
        if hint:
            self._folder_dialog_directory_hint = hint

    def _get_folder_dialog_start_directory(self) -> str:
        if self.root_folder:
            current_parent = self._parent_directory_for_folder_dialog(self.root_folder)
            if current_parent:
                self._folder_dialog_directory_hint = current_parent
                return current_parent

        hint = str(self._folder_dialog_directory_hint or "").strip()
        if hint and os.path.isdir(hint):
            return hint
        return ""

    def _refresh_open_from_favorite_action_visibility(self) -> None:
        action = getattr(self, "_open_from_favorite_action", None)
        if action is None:
            return
        action.setVisible(bool(self._get_configured_favorite_folder()))

    def _get_configured_favorite_folder(self) -> str:
        return str(get_user_setting(UserSettingKey.FAVORITE_FOLDER) or "").strip()

    def _update_status_bar_folder_label(self) -> None:
        status_bar = getattr(self, "status_bar", None)
        if status_bar is None:
            return
        status_bar.set_folder_label(
            MainWindow._format_folder_label_for_display(
                self.root_folder,
                self._get_configured_favorite_folder(),
            )
        )

    def _get_favorite_folder_dialog_start_directory(self) -> str:
        favorite_folder = MainWindow._get_configured_favorite_folder(self)
        if favorite_folder and os.path.isdir(favorite_folder):
            return favorite_folder
        return MainWindow._get_folder_dialog_start_directory(self)

    def _open_folder_dialog_from_start_directory(self, start_directory: str) -> None:
        folder = QFileDialog.getExistingDirectory(
            self,
            "Open Folder",
            start_directory,
            QFileDialog.Option.ShowDirsOnly | QFileDialog.Option.ReadOnly,
        )
        if folder:
            self._clear_filters_before_folder_load()
            self._load_folder(folder, reset_grid_to_top=True)

    def on_open(self):
        """Open a folder using a file dialog."""
        MainWindow._open_folder_dialog_from_start_directory(
            self,
            MainWindow._get_folder_dialog_start_directory(self),
        )

    def _on_open_from_favorite_folder(self) -> None:
        MainWindow._open_folder_dialog_from_start_directory(
            self,
            MainWindow._get_favorite_folder_dialog_start_directory(self),
        )

    def _to_relative_folder_label(self, folder_path: str) -> str:
        if not self.root_folder:
            return folder_path
        try:
            relative = os.path.relpath(folder_path, self.root_folder)
        except ValueError:
            return folder_path
        if relative in ("", "."):
            return "."
        return relative

    def _build_workspace_folder_summaries(self) -> list[WorkspaceFolderSummary]:
        photo_count_by_folder: dict[str, int] = {}
        for item in self.photo_model.all_photos:
            folder = item.source_folder
            photo_count_by_folder[folder] = photo_count_by_folder.get(folder, 0) + 1

        summaries: list[WorkspaceFolderSummary] = []
        for folder_path in self.photo_model.source_folders:
            summaries.append(
                WorkspaceFolderSummary(
                    folder_path=folder_path,
                    relative_path=self._to_relative_folder_label(folder_path),
                    cache_folder_name=get_folder_cache_id(folder_path),
                    photo_count=int(photo_count_by_folder.get(folder_path, 0)),
                )
            )
        return summaries

    def _on_open_workspace_properties(self) -> None:
        if not self.root_folder:
            QMessageBox.information(
                self,
                "Workspace Property",
                "No folder is currently loaded.",
            )
            return

        dialog = WorkspacePropertiesDialog(
            root_folder=self.root_folder,
            total_photo_count=len(self.photo_model.all_photos),
            folder_summaries=self._build_workspace_folder_summaries(),
            parent=self,
        )

        with managed_modal_dialog(dialog):
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            clear_thumb_cache = dialog.clear_thumb_cache_requested
            clear_metadata = dialog.clear_metadata_requested

        if not clear_thumb_cache and not clear_metadata:
            return

        self._start_workspace_cleanup(
            clear_thumb_cache=clear_thumb_cache,
            clear_metadata=clear_metadata,
        )

    def _start_workspace_cleanup(
        self,
        *,
        clear_thumb_cache: bool,
        clear_metadata: bool,
    ) -> None:
        if not clear_thumb_cache and not clear_metadata:
            return
        if self._workspace_cleanup_running:
            QMessageBox.information(
                self,
                "Workspace Property",
                "A workspace cleanup is already running.",
            )
            return

        source_folders = list(self.photo_model.source_folders)
        file_paths = [item.path for item in self.photo_model.all_photos]
        self._workspace_cleanup_context = {
            "source_folders": source_folders,
            "file_paths": file_paths,
            "clear_thumb_cache": bool(clear_thumb_cache),
            "clear_metadata": bool(clear_metadata),
        }
        self._workspace_cleanup_running = True

        # Ensure DB files can be cleaned and stale media results are ignored.
        self.db_manager.close_all()
        self._deferred_time_taken_load_resort_state = None
        self.media_manager.pause_processing()
        self.media_manager.reset_for_folder([], [])
        self.status_bar.reset()

        worker = _WorkspaceCleanupWorker(
            source_folders,
            clear_thumb_cache=clear_thumb_cache,
            clear_metadata=clear_metadata,
        )
        worker.signals.finished.connect(self._on_workspace_cleanup_finished)
        self._workspace_cleanup_worker = worker
        self._workspace_cleanup_pool.start(worker)

    def _invalidate_workspace_items_for_reload(
        self,
        *,
        clear_thumb_cache: bool = True,
        clear_metadata: bool = True,
    ) -> None:
        for item in self.photo_model.all_photos:
            if clear_thumb_cache:
                item.state = 0
                item._cache_state_dirty = True
                item.embedded_pixmap = None
                item.hq_pixmap = None
                item.pixmap = None
            if clear_metadata:
                item.exif_data = None
                item.db_metadata = None

    def _on_workspace_cleanup_finished(self, error_message: object) -> None:
        context = self._workspace_cleanup_context or {}
        source_folders = list(context.get("source_folders") or [])
        file_paths = list(context.get("file_paths") or [])
        clear_thumb_cache = bool(context.get("clear_thumb_cache", True))
        clear_metadata = bool(context.get("clear_metadata", True))

        self._workspace_cleanup_running = False
        self._workspace_cleanup_context = None
        self._workspace_cleanup_worker = None

        self._invalidate_workspace_items_for_reload(
            clear_thumb_cache=clear_thumb_cache,
            clear_metadata=clear_metadata,
        )
        self.media_manager.pause_processing()
        priming = self.media_manager.reset_for_folder(file_paths, source_folders)
        self._apply_cached_editable_metadata_for_items(self._items_by_path, priming)
        if clear_metadata:
            self._initialize_deferred_time_taken_load_resort_state(
                self.photo_model.sort_order,
                priming,
            )
        if self._last_visible_paths:
            self.media_manager.update_visible(self._last_visible_paths)
        self.media_manager.resume_processing()
        self.grid.on_scroll(self.grid.scrollbar.value())
        self._reconcile_selection_and_panels()

        if isinstance(error_message, str) and error_message:
            QMessageBox.warning(
                self,
                "Workspace Property",
                f"Cleanup completed with an error:\n\n{error_message}",
            )

    def _prepare_workspace_for_archive_move(self) -> None:
        self._stop_folder_watcher()
        self._workspace_watcher.clear_suppressed()
        self._background_db_save_pool.clear()
        if self.edit_panel is not None:
            self.edit_panel.shutdown_background_saves(0, clear_queued=True)
        self.db_manager.close_all()
        self.media_manager.pause_processing()
        self.media_manager.reset_for_folder([], [])
        self.status_bar.clearMessage()
        self.status_bar.reset()

    def _prepare_workspace_for_cache_cleanup(self) -> None:
        """Stop cache writers and unload a workspace whose cache will be deleted."""
        timeout_s = float(get_runtime_setting(RuntimeSettingKey.SHUTDOWN_TIMEOUT_S))
        timeout_ms = int(max(0.0, timeout_s) * 1000)
        if not drain_qthread_pool(self._background_db_save_pool, timeout_ms):
            raise RuntimeError("Metadata saves are still running. Try again shortly.")
        if (
            self.edit_panel is not None
            and not self.edit_panel.shutdown_background_saves(
                timeout_ms, clear_queued=True
            )
        ):
            raise RuntimeError("Metadata saves are still running. Try again shortly.")
        self._stop_folder_watcher()
        self.media_manager.stop(timeout_s=timeout_s, discard_results=True)
        self._unload_workspace()

    def _resume_workspace_after_archive_failure(self) -> None:
        file_paths = [item.path for item in self.photo_model.all_photos]
        source_folders = list(self.photo_model.source_folders)

        self._workspace_watcher.clear_suppressed()
        self.db_manager.close_all()
        self.status_bar.clearMessage()
        self.status_bar.reset()
        self._invalidate_workspace_items_for_reload()
        self.media_manager.pause_processing()
        priming = self.media_manager.reset_for_folder(file_paths, source_folders)
        self._apply_cached_editable_metadata_for_items(self._items_by_path, priming)
        if self._last_visible_paths:
            self.media_manager.update_visible(self._last_visible_paths)
        self.media_manager.resume_processing()
        self.grid.on_scroll(self.grid.scrollbar.value())
        self._reconcile_selection_and_panels()
        self._configure_workspace_watcher()
        self._start_folder_watcher()

    def _unload_workspace(self, *, clear_last_folder: bool = False) -> None:
        self._workspace_watcher.clear_workspace()
        self._cancel_deferred_selection_panel_refresh()
        self.media_manager.pause_processing()
        self.media_manager.reset_for_folder([], [])
        self.db_manager.close_all()
        self.status_bar.clearMessage()
        self.status_bar.reset()

        self.root_folder = None
        self.source_folders = []
        self._current_filter = None
        self._pending_filter_criteria = None
        self._pending_filter_snapshot = None
        self._filter_apply_scheduled = False
        self._model_refresh_scheduled = False
        self._pending_scheduled_sync_fields.clear()
        self._pending_metadata_reselection_context = None
        self._deferred_time_taken_load_resort_state = None
        self._last_visible_paths = []
        self._items_by_path = {}
        self._selected_paths_cache = set()
        self._selected_count_cache = 0
        self._selection_changed_since_edit = True
        self._label_undo_entry = None
        self._label_undo_is_redo = False
        self._refresh_undo_label_action_enabled_for_context()
        self._update_status_bar_folder_label()

        self.filter_panel.set_no_folders()
        self.photo_model.set_filter(None, emit_signals=False)
        self.photo_model.set_photos([], [])

        if clear_last_folder:
            get_state().set(StateKey.LAST_FOLDER, "")
        self._refresh_open_recent_menu()

    def _clear_filters_before_folder_load(self) -> None:
        """Clear active filters before loading a new folder via Open Folder."""
        self.filter_panel.clear_filter()
        if self._filter_apply_scheduled:
            # Ensure the filter reset is applied before the new folder scan starts.
            self._apply_pending_filter_change()

    def _load_folder(self, folder: str, *, reset_grid_to_top: bool = False):
        """Load images from a folder and update the UI."""
        logger.info(f"Loading folder: {folder}")
        if not self._wait_for_cache_storage_before_action():
            return
        self._stop_folder_watcher()

        # Scan the folder
        images, source_folders = scan_folder(folder)
        logger.info(f"Found {len(images)} images in {len(source_folders)} folder(s)")

        # Save as last folder
        get_state().set(StateKey.LAST_FOLDER, folder)
        self._set_folder_dialog_directory_hint_from_folder(folder)

        # Update state
        self.root_folder = folder
        self.source_folders = source_folders
        self._remember_recent_folder_in_history(folder)

        # Close old database connections and create new manager
        self.db_manager.close_all()

        # Reset progress tracking
        self.status_bar.reset()
        self._update_status_bar_folder_label()

        # Update photo model (replaces old _all_images_data and images_data)
        photos = self._prepare_photos_for_folder_load(images, source_folders)
        self.photo_model.set_photos(photos, source_folders)
        self._items_by_path = {item.path: item for item in self.photo_model.all_photos}
        self._configure_workspace_watcher()

        # Update filter panel
        self.filter_panel.set_folders(source_folders)

        self.grid.set_data(self.photo_model.photos)
        if reset_grid_to_top:
            self.grid._set_scrollbar_value(0, navigation_activity=False)

        # Update status bar
        self._update_status_bar_count()

        # Start background loading (EXIF + thumbs)
        self.media_manager.resume_processing()
        if self._last_visible_paths:
            self.media_manager.update_visible(self._last_visible_paths)

        # Clear panels
        self.exif_panel.update_exif([])
        if self.edit_panel:
            self.edit_panel.update_for_selection([])

        self._start_folder_watcher()

    # --- Folder watching ---

    @property
    def workspace_watcher_control(self) -> WorkspaceWatcherController:
        return self._workspace_watcher

    def _configure_workspace_watcher(self) -> None:
        if not self.root_folder:
            self._workspace_watcher.clear_workspace()
            return

        self._workspace_watcher.set_workspace(
            self.root_folder,
            [item.path for item in self.photo_model.all_photos],
        )

    def _start_folder_watcher(self) -> None:
        self._workspace_watcher.start()

    def _stop_folder_watcher(self) -> None:
        self._workspace_watcher.stop()

    def _suppress_watcher_paths(
        self, paths: list[str], duration_s: float = 2.0
    ) -> None:
        self._workspace_watcher.suppress_paths(paths, duration_s=duration_s)

    def _on_folder_changes(self, changes: list[tuple[str, ...]]) -> None:
        if not changes:
            return

        normalized_changes = normalize_workspace_changes(changes)
        fullscreen_state = self._capture_fullscreen_filesystem_reconcile_state()

        moves = [
            (change[1], change[2])
            for change in normalized_changes
            if len(change) >= 3 and change[0] == "moved"
        ]
        applied_moves = self._apply_photo_path_moves(moves)
        applied_move_map = dict(applied_moves)
        applied_move_set = set(applied_moves)

        deleted = [
            change[1]
            for change in normalized_changes
            if len(change) >= 2
            and change[0] == "deleted"
            and change[1] not in applied_move_map
        ]
        added = [
            change[1]
            for change in normalized_changes
            if len(change) >= 2
            and change[0] == "added"
            and change[1] not in set(applied_move_map.values())
        ]
        modified = [
            change[1]
            for change in normalized_changes
            if len(change) >= 2 and change[0] == "modified"
        ]

        for old_path, new_path in moves:
            if (old_path, new_path) in applied_move_set:
                continue
            deleted.append(old_path)
            added.append(new_path)

        replacement_candidates = (set(deleted) & set(added)) | {
            path for path in added if path in self._items_by_path
        }
        replacement_paths = sorted(
            path
            for path in replacement_candidates
            if path in self._items_by_path and os.path.isfile(path)
        )
        if replacement_paths:
            replacement_set = set(replacement_paths)
            modified_set = set(modified)
            deleted = [path for path in deleted if path not in replacement_set]
            added = [path for path in added if path not in replacement_set]
            modified.extend(
                path for path in replacement_paths if path not in modified_set
            )

        # Deletions first to handle renames (delete+add)
        for path in deleted:
            self.photo_model.remove_photo(path)

        added_items: list[ImageItem] = []
        added_paths: list[str] = []
        for path in added:
            if path in self._items_by_path:
                continue
            item = self._make_image_item_for_path(path)
            if item is None:
                continue
            added_items.append(item)
            added_paths.append(path)

        if added_items:
            snapshot = self._capture_grid_viewport_snapshot()
            for item in added_items:
                self._items_by_path[item.path] = item
            self.media_manager.add_files(added_paths)
            self.photo_model.add_photos(added_items)
            self.filter_panel.set_folders(self.photo_model.source_folders)
            self._restore_grid_viewport_from_snapshot(snapshot)

        modified_paths: list[str] = []
        for path in modified:
            item = self._items_by_path.get(path)
            if item is None:
                continue

            item.exif_data = None
            modified_paths.append(path)

        if modified_paths:
            self.media_manager.refresh_files(modified_paths)

        if applied_moves or deleted or added_items:
            self.source_folders = list(self.photo_model.source_folders)
            self.filter_panel.set_folders(self.photo_model.source_folders)
            self._rebind_fullscreen_after_filesystem_reconcile(
                fullscreen_state,
                applied_move_map,
            )

    def _make_image_item_for_path(self, path: str) -> ImageItem | None:
        if not os.path.isfile(path):
            return None

        try:
            created = datetime.fromtimestamp(os.path.getctime(path)).strftime(
                "%Y-%m-%d %H:%M:%S"
            )
        except OSError:
            created = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        return ImageItem(
            path=path,
            name=os.path.basename(path),
            created=created,
            source_folder=os.path.dirname(path),
            state=0,
        )

    def _apply_photo_path_moves(
        self,
        moves: list[tuple[str, str]],
    ) -> list[tuple[str, str]]:
        valid_moves: list[tuple[str, str]] = []
        old_source_folders: dict[str, str] = {}
        cleanup_old_paths: set[str] = set()

        for old_path, new_path in moves:
            item = self._items_by_path.get(old_path)
            if item is None:
                continue
            if new_path in self._items_by_path and new_path != old_path:
                continue
            if not os.path.isfile(new_path):
                continue

            old_source_folders[old_path] = item.source_folder
            if self._copy_metadata_for_moved_photo(old_path, new_path, item):
                cleanup_old_paths.add(old_path)
            valid_moves.append((old_path, new_path))

        if not valid_moves:
            return []

        applied_moves = self.photo_model.update_photo_paths(
            valid_moves,
            emit_signals=False,
        )
        if not applied_moves:
            return []

        old_paths = [old_path for old_path, _new_path in applied_moves]
        new_paths = [new_path for _old_path, new_path in applied_moves]

        for old_path, new_path in applied_moves:
            item = self._items_by_path.pop(old_path, None)
            if item is not None:
                self._items_by_path[new_path] = item

            if old_path in cleanup_old_paths:
                self.photo_model._cleanup_photo_data(
                    old_path,
                    old_source_folders.get(old_path, os.path.dirname(old_path)),
                )

        self.media_manager.remove_files(old_paths)
        self.media_manager.add_files(new_paths)
        self.photo_model.photos_changed.emit()
        return applied_moves

    def _copy_metadata_for_moved_photo(
        self,
        old_path: str,
        new_path: str,
        item: ImageItem,
    ) -> bool:
        metadata = item.db_metadata
        if metadata is None:
            try:
                old_db = self.db_manager.get_db_for_image(old_path)
                metadata = old_db.get_metadata(old_path)
            except Exception as exc:
                logger.warning(
                    "Failed to read metadata before move %s: %s",
                    old_path,
                    exc,
                )

        if metadata is None:
            item.db_metadata = None
            return True

        metadata_copy = dict(metadata)
        try:
            new_db = self.db_manager.get_db_for_image(new_path)
            new_db.save_metadata(new_path, metadata_copy)
        except MetadataDBUnavailableError:
            queue_replay = getattr(self, "_queue_replayable_metadata_save", None)
            if not callable(queue_replay):
                return False
            queue_replay(
                file_path=new_path,
                data=metadata_copy,
                changed_fields=set(metadata_copy.keys()),
                source="filesystem_move",
            )
        except Exception as exc:
            logger.warning(
                "Failed to save moved metadata %s -> %s: %s",
                old_path,
                new_path,
                exc,
            )
            return False

        item.db_metadata = metadata_copy
        return True

    def _capture_fullscreen_filesystem_reconcile_state(self) -> dict | None:
        overlay = getattr(self, "_fullscreen_overlay", None)
        if overlay is None:
            return None
        return {
            "current_path": overlay.get_current_path(),
            "loop_paths": overlay.get_visible_paths(),
            "all_paths": overlay.get_all_paths(),
        }

    def _rebind_fullscreen_after_filesystem_reconcile(
        self,
        state: dict | None,
        path_moves: dict[str, str],
    ) -> None:
        overlay = getattr(self, "_fullscreen_overlay", None)
        if overlay is None or state is None:
            return

        current_path_set = {item.path for item in self.images_data}
        if not current_path_set:
            overlay.close()
            return

        def rewrite(path: object) -> str | None:
            if not isinstance(path, str) or not path:
                return None
            return path_moves.get(path, path)

        loop_paths: list[str] = []
        seen_loop_paths: set[str] = set()
        for path in state.get("loop_paths", []):
            rewritten = rewrite(path)
            if rewritten in current_path_set and rewritten not in seen_loop_paths:
                loop_paths.append(rewritten)
                seen_loop_paths.add(rewritten)

        if not loop_paths:
            overlay.close()
            return

        current_path = rewrite(state.get("current_path"))
        preferred_path = current_path if current_path in seen_loop_paths else None
        if preferred_path is None:
            ordered_paths = [
                rewritten
                for path in state.get("all_paths", [])
                if (rewritten := rewrite(path)) is not None
            ]
            preferred_path = MainWindow._pick_replacement_path_in_order(
                ordered_paths,
                set(loop_paths),
                current_path,
            )

        if not overlay.rebind_to_items_and_paths(
            self.images_data,
            loop_paths,
            preferred_path,
        ):
            overlay.close()
            return

        self._apply_live_grid_selection_from_fullscreen()

    def on_reload_exif(self):
        """Reload EXIF (editable + panel fields) for selected or all filtered."""
        selected = self.photo_model.get_selected_photos()
        items = selected if selected else list(self.images_data)
        if not items:
            return

        self.media_manager.reload_exif([p.path for p in items])

    def _on_save_exif(self):
        from .tools.save_exif import launch_save_exif

        launch_save_exif(self)

    def _on_save_metadata_json(self):
        from .tools.metadata_json import launch_metadata_json

        launch_metadata_json(self, load=False)

    def _on_load_metadata_json(self):
        from .tools.metadata_json import launch_metadata_json

        launch_metadata_json(self, load=True)

    def on_thumb_ready(self, file_path, thumb_type, cache_path, replaces_cache=False):
        item = self._items_by_path.get(file_path)
        if item is None:
            return
        if (
            get_runtime_setting(RuntimeSettingKey.GRID_LOWRES_ONLY)
            and thumb_type != "embedded"
        ):
            return

        state = 1 if thumb_type == "embedded" else 2

        item.state = max(int(getattr(item, "state", 0)), state)
        item._cache_state_dirty = False
        has_hq_pixmap = getattr(item, "hq_pixmap", None) is not None

        if thumb_type == "embedded":
            item.embedded_pixmap = None
            # Keep current HQ display to avoid HQ->embedded flicker while delayed-HQ
            # mode is active during filter/sort viewport restore or navigation.
            if has_hq_pixmap:
                return
        else:
            if has_hq_pixmap and not replaces_cache:
                return
            item.hq_pixmap = None
        item.pixmap = None
        item._pixmap_source = None
        self.grid.refresh_item(item._global_index)

    def on_selection_changed(self, selected_indices):
        # Mark selection as changed for undo tracking
        self._selection_changed_since_edit = True

        selected_count = self._set_selected_cache_from_indices(selected_indices)
        self._update_status_bar_count()
        if selected_count > LARGE_SELECTION_PANEL_DEFER_THRESHOLD:
            self._apply_or_defer_panel_refresh(selected_count=selected_count)
            return

        selected_items = [
            self.images_data[i]
            for i in sorted(selected_indices)
            if 0 <= i < len(self.images_data)
        ]
        self._set_selected_cache_from_items(selected_items)
        self._apply_or_defer_panel_refresh(selected_items=selected_items)

    def _update_panels_for_selection(self, items: list[ImageItem]) -> None:
        self._clear_selection_panels_pending()

        # Load db_metadata for selected items if not already loaded.
        for item in items:
            if item.db_metadata is None:
                db = self.db_manager.get_db_for_image(item.path)
                item.db_metadata = db.get_metadata(item.path)

        self._selection_panel_refresh_in_progress = True
        try:
            if self.edit_panel:
                self.edit_panel.update_for_selection(items)

            self.media_manager.ensure_panel_fields_loaded_from_db([
                item.path for item in items
            ])
            self.exif_panel.update_exif(items)
        finally:
            self._selection_panel_refresh_in_progress = False

    def _reconcile_selection_and_panels(self) -> None:
        selected_items = self.photo_model.get_selected_photos()
        selected_paths = {item.path for item in selected_items}
        if (
            not hasattr(self, "_selection_changed_since_edit")
            or len(selected_items) != self._selected_count_cache
            or selected_paths != self._selected_paths_cache
        ):
            self._selection_changed_since_edit = True
        self._set_selected_cache_from_items(selected_items)
        self._update_status_bar_count()
        self._apply_or_defer_panel_refresh(selected_items=selected_items)

    def request_thumb_handler(self, index):
        if 0 <= index < len(self.images_data):
            file_path = self.images_data[index].path
            self.media_manager.request_thumbnail(file_path)

    def _refresh_undo_label_action_enabled_for_context(self) -> None:
        if not hasattr(self, "_undo_label_action"):
            return
        self._undo_label_action.setEnabled(
            self._fullscreen_overlay is None and self._label_undo_entry is not None
        )

    def _capture_fullscreen_selection_state(
        self,
        overlay: FullscreenOverlay,
        *,
        current_path_override: str | None = None,
    ) -> dict:
        return {
            "current_path": (
                current_path_override
                if current_path_override is not None
                else overlay.get_current_path()
            ),
            "loop_paths": overlay.get_visible_paths(),
            "all_paths": overlay.get_all_paths(),
            "ejected_paths": overlay.get_ejected_paths(),
            "started_with_multi_selection": (
                self._fullscreen_started_with_multi_selection
            ),
        }

    def _clear_grid_selection(self) -> None:
        self.grid.select_paths([], anchor_path=None)

    def _get_on_fullscreen_exit_selection_mode(
        self,
    ) -> OnFullscreenExitMultipleSelected:
        try:
            mode = get_user_setting(UserSettingKey.ON_FULLSCREEN_EXIT_SELECTION_MODE)
        except RuntimeError:
            return OnFullscreenExitMultipleSelected.KEEP_SELECTION

        if isinstance(mode, OnFullscreenExitMultipleSelected):
            return mode

        try:
            return OnFullscreenExitMultipleSelected(mode)
        except Exception:
            return OnFullscreenExitMultipleSelected.KEEP_SELECTION

    def _apply_live_grid_selection_from_fullscreen(
        self,
        state: dict | None = None,
    ) -> None:
        overlay = getattr(self, "_fullscreen_overlay", None)
        if state is None:
            if overlay is None:
                return
            state = self._capture_fullscreen_selection_state(overlay)

        keep_multi_selection = bool(
            state is not None
            and state.get("started_with_multi_selection")
            and (
                MainWindow._get_on_fullscreen_exit_selection_mode(self)
                == OnFullscreenExitMultipleSelected.KEEP_SELECTION
            )
        )
        selection_paths, target_path = (
            self._resolve_grid_selection_for_fullscreen_state(
                state,
                keep_multi_selection=keep_multi_selection,
            )
        )
        if not selection_paths:
            self._clear_grid_selection()
            return

        self.select_paths_in_grid(
            selection_paths,
            anchor_path=target_path,
            reveal_path=target_path,
        )

    def _resolve_grid_selection_for_fullscreen_state(
        self,
        state: dict | None,
        *,
        keep_multi_selection: bool,
    ) -> tuple[list[str], str | None]:
        if state is None:
            return ([], None)

        current_photo_list_paths = [item.path for item in self.images_data]
        current_path_set = set(current_photo_list_paths)
        if not current_photo_list_paths:
            return ([], None)

        current_path = state.get("current_path")
        loop_paths = [
            path
            for path in state.get("loop_paths", [])
            if isinstance(path, str) and path
        ]
        all_paths = [
            path
            for path in state.get("all_paths", [])
            if isinstance(path, str) and path
        ]
        ejected_paths = {
            path
            for path in state.get("ejected_paths", [])
            if isinstance(path, str) and path
        }
        started_with_multi = bool(state.get("started_with_multi_selection"))
        selectable_path_set = current_path_set.difference(ejected_paths)
        visible_path_set = {path for path in loop_paths if path in selectable_path_set}
        if not started_with_multi:
            if current_path in visible_path_set:
                return ([current_path], current_path)

            target_path = MainWindow._pick_replacement_path_in_order(
                all_paths,
                selectable_path_set,
                current_path,
            )
            if target_path is None:
                return ([], None)
            return ([target_path], target_path)

        surviving_loop_paths = [
            path for path in loop_paths if path in selectable_path_set
        ]
        if current_path in visible_path_set:
            target_path = current_path
        else:
            target_path = MainWindow._pick_replacement_path_in_order(
                loop_paths,
                set(surviving_loop_paths),
                current_path,
            )

        if target_path is None:
            target_path = MainWindow._pick_replacement_path_in_order(
                all_paths,
                selectable_path_set,
                current_path,
            )
            if target_path is None:
                return ([], None)
            return ([target_path], target_path)

        selection_paths = (
            surviving_loop_paths if keep_multi_selection else [target_path]
        )
        return (selection_paths, target_path)

    def _on_fullscreen_overlay_about_to_close(
        self,
        overlay: FullscreenOverlay,
    ) -> None:
        if self._fullscreen_overlay is not overlay:
            return

        self._fullscreen_overlay = None
        self._fullscreen_started_with_multi_selection = False
        self._setup_shortcuts()
        self._set_fullscreen_menu_action_policy(False)
        self._refresh_undo_label_action_enabled_for_context()
        self.grid.setFocus()

    def _on_fullscreen_eject_from_loop_requested(self) -> None:
        overlay = getattr(self, "_fullscreen_overlay", None)
        if overlay is None:
            return

        result = overlay.eject_current_from_loop()
        if not result:
            return

        if not result.get("auto_close"):
            if overlay is self._fullscreen_overlay:
                self._apply_live_grid_selection_from_fullscreen()
            return

        ejected_path = result.get("ejected_path")
        current_path_override = ejected_path if isinstance(ejected_path, str) else None
        state = self._capture_fullscreen_selection_state(
            overlay,
            current_path_override=current_path_override,
        )
        self._apply_live_grid_selection_from_fullscreen(state)
        overlay.close()

    def _on_fullscreen_flush_loop_requested(self) -> None:
        overlay = getattr(self, "_fullscreen_overlay", None)
        if overlay is None:
            return

        loop_paths = overlay.get_visible_paths()
        current_path = overlay.get_current_path()
        valid_paths = {item.path for item in self.images_data}
        removed_paths = set(loop_paths).difference(valid_paths)
        if not removed_paths:
            return

        preferred_path = current_path
        if current_path in removed_paths:
            preferred_path = MainWindow._pick_replacement_path_in_order(
                loop_paths, valid_paths, current_path
            )

        if overlay.remove_paths_from_loop(removed_paths, preferred_path=preferred_path):
            if overlay is self._fullscreen_overlay:
                self._apply_live_grid_selection_from_fullscreen()
            return

        state = self._capture_fullscreen_selection_state(
            overlay, current_path_override=current_path
        )
        self._apply_live_grid_selection_from_fullscreen(state)
        overlay.close()

    def _handle_fullscreen_overlay(self, selected_indices: list):
        """Display the selected image in a fullscreen overlay."""
        if not selected_indices:
            return

        # Close any existing overlay first
        if self._fullscreen_overlay is not None:
            existing_overlay = self._fullscreen_overlay
            existing_overlay.close()

        start_index = selected_indices[0]

        # Identify the screen the window is currently on
        current_screen = self.screen()
        if not current_screen:
            logger.debug("Could not determine screen")
            return

        # Log resolution info
        log_geo = current_screen.geometry()
        dpr = current_screen.devicePixelRatio()
        buffer_w = int(log_geo.width() * dpr)
        buffer_h = int(log_geo.height() * dpr)

        logger.debug(f"Screen Name:    {current_screen.name()}")
        logger.debug(f"Logical Size:   {log_geo.width()} x {log_geo.height()}")
        logger.debug(f"DPR:            {dpr}")
        logger.debug(f"Render Buffer:  {buffer_w} x {buffer_h}")

        self._fullscreen_started_with_multi_selection = len(selected_indices) > 1
        if self._fullscreen_started_with_multi_selection:
            visible_indices = selected_indices
        else:
            visible_indices = list(range(len(self.images_data)))

        self._fullscreen_overlay = FullscreenOverlay(
            self.images_data, visible_indices, start_index
        )
        overlay_ref = self._fullscreen_overlay
        overlay_ref.label_shortcut_requested.connect(
            self._apply_label_to_fullscreen_current
        )
        overlay_ref.eject_from_loop_requested.connect(
            self._on_fullscreen_eject_from_loop_requested
        )
        overlay_ref.flush_loop_requested.connect(
            self._on_fullscreen_flush_loop_requested
        )
        self._setup_shortcuts()
        self._set_fullscreen_menu_action_policy(True)
        self._refresh_undo_label_action_enabled_for_context()

        overlay_ref.index_changed.connect(self._on_fullscreen_index_changed)
        self._apply_live_grid_selection_from_fullscreen()

        overlay_ref.about_to_close.connect(
            lambda overlay=overlay_ref: self._on_fullscreen_overlay_about_to_close(
                overlay
            )
        )

        def on_fullscreen_destroyed():
            if self._fullscreen_overlay is overlay_ref:
                self._fullscreen_overlay = None
                self._fullscreen_started_with_multi_selection = False
                self._setup_shortcuts()
                self._set_fullscreen_menu_action_policy(False)
                self._refresh_undo_label_action_enabled_for_context()

        overlay_ref.destroyed.connect(on_fullscreen_destroyed)
        overlay_ref.show_on_screen(current_screen)

    def _on_fullscreen_index_changed(self, _new_index: int):
        """Keep the hidden grid aligned with the current fullscreen state."""
        if getattr(self, "_fullscreen_overlay", None) is None:
            return
        self._apply_live_grid_selection_from_fullscreen()

    # --- Model signal handlers ---

    def _on_model_changed(self):
        """Handle model data change - refresh grid."""
        started = time.perf_counter()
        self.grid.set_data(
            self.photo_model.photos,
            fast_first_paint=self._next_model_change_fast_first_paint,
        )
        reselection_context = self._pending_metadata_reselection_context
        self._pending_metadata_reselection_context = None
        if reselection_context is not None:
            self._apply_pending_metadata_reselection(reselection_context)
        if getattr(self, "_fullscreen_overlay", None) is not None:
            self._apply_live_grid_selection_from_fullscreen()
        self._next_model_change_fast_first_paint = False
        after_grid = time.perf_counter()

        self._update_status_bar_count()
        after_status = time.perf_counter()

        self._reconcile_selection_and_panels()
        after_panels = time.perf_counter()

        self._last_model_change_grid_ms = (after_grid - started) * 1000.0
        logger.debug(
            "Model changed refresh timings: grid=%.1fms status=%.1fms "
            "panels=%.1fms total=%.1fms",
            (after_grid - started) * 1000.0,
            (after_status - after_grid) * 1000.0,
            (after_panels - after_status) * 1000.0,
            (after_panels - started) * 1000.0,
        )

    def _on_photo_added(self, file_path: str, index: int):
        """Handle photo added to model."""
        item = next(
            (p for p in self.photo_model.all_photos if p.path == file_path),
            None,
        )
        if item is not None:
            self._items_by_path[file_path] = item
            self.media_manager.add_files([file_path])

        self.source_folders = list(self.photo_model.source_folders)
        self.filter_panel.set_folders(self.photo_model.source_folders)
        self.grid.set_data(self.photo_model.photos)
        if index >= 0:
            self.grid._ensure_visible(index)
        self._reconcile_selection_and_panels()

    def _on_photo_removed(self, file_path: str, _former_index: int):
        """Handle photo removed from model."""
        self._items_by_path.pop(file_path, None)
        self.media_manager.remove_files([file_path])
        self.source_folders = list(self.photo_model.source_folders)
        self.filter_panel.set_folders(self.photo_model.source_folders)

        self.grid.set_data(self.photo_model.photos)
        self._reconcile_selection_and_panels()

    def _update_status_bar_count(self):
        """Update status bar photo count."""
        total = len(self.photo_model.all_photos)
        filtered = len(self.photo_model.photos)
        selected = len(self.photo_model.get_selected_photos())
        if total == filtered:
            self.status_bar.set_photo_count(total, selected=selected)
        else:
            self.status_bar.set_photo_count(total, filtered, selected=selected)

    # --- Sort order ---

    def _read_saved_sort_order(self) -> SortOrder:
        raw = get_state().get(StateKey.SORT_ORDER)
        if isinstance(raw, str):
            try:
                return SortOrder[raw]
            except KeyError:
                logger.warning(
                    "Invalid persisted sort order %r; fallback to FILE_NAME",
                    raw,
                )
        return SortOrder.FILE_NAME

    def _set_sort_menu_checked(self, order: SortOrder) -> None:
        action = self._sort_actions.get(order)
        if action is not None and not action.isChecked():
            action.setChecked(True)

    def _apply_saved_sort_order_for_load(self) -> SortOrder:
        order = self._read_saved_sort_order()
        self.photo_model.set_sort_order(order, emit_signals=False)
        self._set_sort_menu_checked(order)
        return order

    def _set_sort_order(self, order: SortOrder):
        """Set the sort order via menu."""
        if self.photo_model.sort_order == order:
            return
        if order != SortOrder.TIME_TAKEN:
            self._deferred_time_taken_load_resort_state = None
        snapshot = self._capture_grid_viewport_snapshot()
        self.photo_model.set_sort_order(order)
        self._restore_grid_viewport_after_sort_change(snapshot)
        self._set_sort_menu_checked(order)
        get_state().set(StateKey.SORT_ORDER, order.name)

    # --- Context menu ---

    def _show_context_menu(self, global_index: int, pos):
        from .grid.context_menu import show_context_menu

        show_context_menu(self, global_index, pos)

    def _on_clear_all_data(self):
        """Clear all cached data (thumbnails + DB) and reload the folder."""
        if not self.root_folder:
            return

        reply = QMessageBox.warning(
            self,
            "Clear All Data",
            "This will delete all cached thumbnails and metadata databases, "
            "then reload the current folder from scratch.\n\n"
            "This cannot be undone. Continue?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )

        if reply != QMessageBox.StandardButton.Yes:
            return

        logger.info("Clearing all data and reloading folder")

        # Delete all metadata from registered databases
        self.db_manager.delete_all_metadata()

        # Close all DB connections (files will be recreated on reload)
        self.db_manager.close_all()

        # Clear all thumbnail caches
        from .cache_paths import clear_thumb_cache_for_folders

        clear_thumb_cache_for_folders(self.photo_model.source_folders)

        # Reload the folder from scratch
        self._load_folder(self.root_folder)

    def closeEvent(self, event):
        self._persist_window_state()
        super().closeEvent(event)

    def shutdown_for_quit(self) -> None:
        """Run app teardown after the window closes, before process exit."""
        if self._shutdown_started:
            return
        self._shutdown_started = True
        self._persist_window_state()

        timeout_s = float(get_runtime_setting(RuntimeSettingKey.SHUTDOWN_TIMEOUT_S))
        timeout_ms = int(max(0.0, timeout_s) * 1000)

        label_pool_completed = drain_qthread_pool(
            self._background_db_save_pool,
            timeout_ms,
            clear_queued=True,
        )
        if not label_pool_completed:
            logger.warning(
                "Timed out waiting for label metadata saves to finish on shutdown"
            )

        cleanup_pool_completed = drain_qthread_pool(
            self._workspace_cleanup_pool,
            timeout_ms,
            clear_queued=True,
        )
        if not cleanup_pool_completed:
            logger.warning(
                "Timed out waiting for workspace cleanup to finish on shutdown"
            )

        if self.edit_panel is not None:
            self.edit_panel.shutdown_background_saves(
                timeout_ms,
                clear_queued=True,
            )

        self._stop_folder_watcher()
        if self._active_apply_gpx_worker is not None:
            self._active_apply_gpx_worker.request_cancel()
        if self._active_flickr_metadata_precheck_worker is not None:
            self._active_flickr_metadata_precheck_worker.request_cancel()
            self._active_flickr_metadata_precheck_worker = None
        if self._active_flickr_upload_manager is not None:
            self._active_flickr_upload_manager.stop(timeout_s=timeout_s)
            self._active_flickr_upload_manager = None
        if hasattr(self, "media_manager"):
            self.media_manager.stop(timeout_s=timeout_s)
        if hasattr(self, "db_manager"):
            self.db_manager.close_all()
        sync_qsettings_store()
