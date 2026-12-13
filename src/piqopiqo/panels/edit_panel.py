"""Editable metadata panel for photo metadata."""

import logging
import webbrowser

from PySide6.QtCore import Qt, QThreadPool, Signal
from PySide6.QtGui import QColor, QTextCursor
from PySide6.QtWidgets import (
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from piqopiqo.components.ellided_label import EllidedLabel
from piqopiqo.dialogs.modal import managed_modal_dialog
from piqopiqo.keyword_utils import (
    format_keywords,
    normalize_keyword_list,
    normalize_keywords,
    parse_keywords,
)
from piqopiqo.metadata.db_fields import (
    EDITABLE_FIELDS,
    FIELD_DISPLAY_LABELS,
    DBFields,
)
from piqopiqo.metadata.metadata_db import MetadataDBManager
from piqopiqo.metadata.save_workers import MetadataSaveWorker, drain_qthread_pool
from piqopiqo.model import ImageItem, MapLinkOption
from piqopiqo.qgis_remote_control import QgisMapResult, QgisMapStatus
from piqopiqo.ssf.settings_state import UserSettingKey, get_user_setting

from .edit_widgets import (
    MULTIPLE_VALUES,
    CoordinateEdit,
    DescriptionEdit,
    KeywordsEdit,
    TimeEdit,
    TitleEdit,
)
from .keyword.keyword_tree import KeywordTreeManager

logger = logging.getLogger(__name__)

# Keep this list centralized so GUI editability policy is easy to update.
GUI_EDITABLE_METADATA_FIELDS_WHEN_PROTECTED = (
    DBFields.TITLE,
    DBFields.DESCRIPTION,
    DBFields.KEYWORDS,
)
PROTECTED_FIELD_TOOLTIP = "Protected field. Change in Settings Panel"


class EditPanel(QWidget):
    """Panel for editing photo metadata."""

    edit_finished = Signal()  # Emitted when editing is complete (for focus return)
    interaction_finished = Signal()  # Explicit user completion/cancel for focus restore
    metadata_saved = Signal(str)  # DBFields name for synchronization
    qgis_map_requested = Signal(str, float, float)  # photo path, latitude, longitude

    def __init__(self, db_manager: MetadataDBManager, parent=None):
        super().__init__(parent)
        self.db_manager = db_manager
        self._current_items: list[ImageItem] = []
        self._is_multi_select = False
        self._has_missing_data = False
        self._db_writer_pool = QThreadPool()
        self._keyword_tree_manager = KeywordTreeManager()
        self._protect_non_text_metadata = True
        self._show_description_field = True
        self._show_hidden_metadata_fields_if_not_empty = False
        self._map_links: list[MapLinkOption] = []
        self._qgis_map_enabled = False
        self._qgis_map_pending = False
        self._map_menu: QMenu | None = None

        self._setup_ui()
        self.set_show_hidden_metadata_fields_if_not_empty(
            bool(
                get_user_setting(
                    UserSettingKey.SHOW_HIDDEN_METADATA_FIELDS_IF_NOT_EMPTY
                )
            )
        )
        self.set_description_field_visible(
            bool(get_user_setting(UserSettingKey.SHOW_DESCRIPTION_FIELD))
        )
        self.set_non_text_metadata_protection(
            bool(get_user_setting(UserSettingKey.PROTECT_NON_TEXT_METADATA))
        )
        self.reload_map_links()

    def _setup_ui(self):
        """Create the panel UI."""
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # Header
        header_widget = QWidget()
        header_layout = QHBoxLayout(header_widget)
        header_layout.setContentsMargins(10, 5, 10, 5)

        header_label = QLabel("Metadata")
        header_label.setStyleSheet("font-weight: bold;")
        header_layout.addWidget(header_label)

        header_layout.addStretch()

        main_layout.addWidget(header_widget)

        # Create scroll area
        scroll_area = QScrollArea()
        scroll_area.setWidgetResizable(True)
        scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)

        # Container widget
        container = QWidget()
        # Use a non-fixed vertical policy so keyword auto-height changes don't
        # cause transient compressed relayout passes before the container catches up.
        container.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        self.layout = QGridLayout(container)
        self.layout.setContentsMargins(10, 10, 10, 10)
        self.layout.setSpacing(5)
        self.layout.setColumnStretch(0, 30)
        self.layout.setColumnStretch(1, 70)
        self.layout.setAlignment(Qt.AlignTop)

        row = 0

        # Time taken
        self.layout.addWidget(QLabel(FIELD_DISPLAY_LABELS[DBFields.TIME_TAKEN]), row, 0)
        self.time_edit = TimeEdit()
        self.time_edit.edit_finished.connect(
            lambda: self._on_field_saved(DBFields.TIME_TAKEN)
        )
        self.time_edit.edit_finished_explicit.connect(self.interaction_finished.emit)
        self.time_edit.edit_cancelled.connect(self._on_edit_cancelled)
        self.time_edit.edit_cancelled.connect(self.interaction_finished.emit)
        self.layout.addWidget(self.time_edit, row, 1)
        row += 1

        # Title
        self.layout.addWidget(QLabel(FIELD_DISPLAY_LABELS[DBFields.TITLE]), row, 0)
        self.title_edit = TitleEdit()
        self.title_edit.edit_finished.connect(
            lambda: self._on_field_saved(DBFields.TITLE)
        )
        self.title_edit.edit_finished_explicit.connect(self.interaction_finished.emit)
        self.title_edit.edit_cancelled.connect(self._on_edit_cancelled)
        self.title_edit.edit_cancelled.connect(self.interaction_finished.emit)
        self.layout.addWidget(self.title_edit, row, 1)
        row += 1

        # Description
        self.description_label = QLabel(FIELD_DISPLAY_LABELS[DBFields.DESCRIPTION])
        self.layout.addWidget(self.description_label, row, 0, Qt.AlignTop)
        self.description_edit = DescriptionEdit()
        self.description_edit.edit_finished.connect(
            lambda: self._on_field_saved(DBFields.DESCRIPTION)
        )
        self.description_edit.edit_finished_explicit.connect(
            self.interaction_finished.emit
        )
        self.description_edit.edit_cancelled.connect(self._on_edit_cancelled)
        self.description_edit.edit_cancelled.connect(self.interaction_finished.emit)
        self.layout.addWidget(self.description_edit, row, 1)
        row += 1

        # Keywords
        self.layout.addWidget(
            QLabel(f"{FIELD_DISPLAY_LABELS[DBFields.KEYWORDS]}:"), row, 0, Qt.AlignTop
        )
        self.keywords_edit = KeywordsEdit()
        self.keywords_edit.edit_finished.connect(
            lambda: self._on_field_saved(DBFields.KEYWORDS)
        )
        self.keywords_edit.edit_finished_explicit.connect(
            self.interaction_finished.emit
        )
        self.keywords_edit.edit_cancelled.connect(self._on_edit_cancelled)
        self.keywords_edit.edit_cancelled.connect(self.interaction_finished.emit)
        self.layout.addWidget(self.keywords_edit, row, 1)
        row += 1

        # Keyword tree button
        self._keyword_tree_row_widget = QWidget(container)
        self._keyword_tree_row_widget.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Fixed,
        )
        self._keyword_tree_row_layout = QHBoxLayout(self._keyword_tree_row_widget)
        self._keyword_tree_row_layout.setContentsMargins(0, 0, 0, 0)
        self._keyword_tree_row_layout.setSpacing(0)

        self.keyword_tree_btn = QPushButton("Open Keyword Tree")
        self.keyword_tree_btn.setEnabled(False)
        self.keyword_tree_btn.clicked.connect(self._on_open_keyword_tree)
        self.keyword_tree_btn.setSizePolicy(
            QSizePolicy.Policy.Fixed,
            QSizePolicy.Policy.Fixed,
        )
        self._keyword_tree_row_layout.addWidget(self.keyword_tree_btn, 0)
        self._keyword_tree_row_layout.addStretch(1)
        self.layout.addWidget(self._keyword_tree_row_widget, row, 1)
        row += 1

        # Latitude
        self.layout.addWidget(QLabel(FIELD_DISPLAY_LABELS[DBFields.LATITUDE]), row, 0)
        self.lat_edit = CoordinateEdit(is_latitude=True)
        self.lat_edit.edit_finished.connect(
            lambda: self._on_field_saved(DBFields.LATITUDE)
        )
        self.lat_edit.edit_finished_explicit.connect(self.interaction_finished.emit)
        self.lat_edit.edit_cancelled.connect(self._on_edit_cancelled)
        self.lat_edit.edit_cancelled.connect(self.interaction_finished.emit)
        self.lat_edit.textChanged.connect(self._update_map_button_state)
        self.layout.addWidget(self.lat_edit, row, 1)
        row += 1

        # Longitude
        self.layout.addWidget(QLabel(FIELD_DISPLAY_LABELS[DBFields.LONGITUDE]), row, 0)
        self.lon_edit = CoordinateEdit(is_latitude=False)
        self.lon_edit.edit_finished.connect(
            lambda: self._on_field_saved(DBFields.LONGITUDE)
        )
        self.lon_edit.edit_finished_explicit.connect(self.interaction_finished.emit)
        self.lon_edit.edit_cancelled.connect(self._on_edit_cancelled)
        self.lon_edit.edit_cancelled.connect(self.interaction_finished.emit)
        self.lon_edit.textChanged.connect(self._update_map_button_state)
        self.layout.addWidget(self.lon_edit, row, 1)
        row += 1

        self._map_row_widget = QWidget(container)
        self._map_row_widget.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Fixed,
        )
        self._map_row_layout = QHBoxLayout(self._map_row_widget)
        self._map_row_layout.setContentsMargins(0, 0, 0, 0)
        self._map_row_layout.setSpacing(self.layout.horizontalSpacing())

        self.map_btn = QPushButton("Open map", self._map_row_widget)
        self.map_btn.setObjectName("metadata_map_button")
        self.map_btn.clicked.connect(self._on_open_map)
        self.map_btn.setSizePolicy(
            QSizePolicy.Policy.Fixed,
            QSizePolicy.Policy.Fixed,
        )
        self.map_btn.hide()
        self._map_row_layout.addWidget(self.map_btn, 0)
        self.qgis_map_status_label = EllidedLabel(parent=self._map_row_widget)
        self.qgis_map_status_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.NoTextInteraction
        )
        self.qgis_map_status_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.qgis_map_status_label.hide()
        self._map_row_layout.addWidget(self.qgis_map_status_label, 1)
        self._map_row_layout.addStretch()
        self.layout.addWidget(self._map_row_widget, row, 1)
        row += 1

        self._lens_edit_widgets = {}
        self._lens_row_widgets = {}
        for field in DBFields.MANUAL_LENS_FIELDS:
            label = QLabel(FIELD_DISPLAY_LABELS[field])
            edit = TitleEdit()
            edit.edit_finished.connect(
                lambda field_name=field: self._on_field_saved(field_name)
            )
            edit.edit_finished_explicit.connect(self.interaction_finished.emit)
            edit.edit_cancelled.connect(self._on_edit_cancelled)
            edit.edit_cancelled.connect(self.interaction_finished.emit)
            self.layout.addWidget(label, row, 0)
            self.layout.addWidget(edit, row, 1)
            self._lens_edit_widgets[field] = edit
            self._lens_row_widgets[field] = (label, edit)
            row += 1
        self.lens_make_edit = self._lens_edit_widgets[DBFields.MANUAL_LENS_MAKE]
        self.lens_model_edit = self._lens_edit_widgets[DBFields.MANUAL_LENS_MODEL]
        self.focal_length_edit = self._lens_edit_widgets[DBFields.MANUAL_FOCAL_LENGTH]
        self.focal_length_35mm_edit = self._lens_edit_widgets[
            DBFields.MANUAL_FOCAL_LENGTH_35MM
        ]

        self._field_edit_widgets = {
            DBFields.TITLE: self.title_edit,
            DBFields.DESCRIPTION: self.description_edit,
            DBFields.LATITUDE: self.lat_edit,
            DBFields.LONGITUDE: self.lon_edit,
            DBFields.KEYWORDS: self.keywords_edit,
            DBFields.TIME_TAKEN: self.time_edit,
            **self._lens_edit_widgets,
        }

        scroll_area.setWidget(container)
        main_layout.addWidget(scroll_area)

        # Status line (used when EXIF/DB data isn't ready yet)
        self.reading_label = QLabel("")
        self.reading_label.setContentsMargins(10, 5, 10, 5)
        self.reading_label.setStyleSheet("color: gray;")
        self.reading_label.hide()
        main_layout.addWidget(self.reading_label)

    def _set_editing_enabled(self, enabled: bool) -> None:
        for widget in self._field_edit_widgets.values():
            widget.setEnabled(enabled)
        self.keyword_tree_btn.setEnabled(enabled)
        self._apply_metadata_read_only_state()
        self._update_map_button_state()
        self._sync_hidden_metadata_row_visibility()

    def focus_metadata_field(self, field_name: str) -> None:
        """Start title/keyword editing without disturbing an active edit."""
        if field_name not in (DBFields.TITLE, DBFields.KEYWORDS):
            return
        editor = self._field_edit_widgets[field_name]
        if not editor.isEnabled() or editor.isReadOnly() or editor.hasFocus():
            return
        editor.setFocus(Qt.FocusReason.ShortcutFocusReason)
        if field_name == DBFields.TITLE:
            editor.selectAll()
        else:
            editor.moveCursor(QTextCursor.MoveOperation.End)
            editor.ensureCursorVisible()

    def set_description_field_visible(self, visible: bool) -> None:
        self._show_description_field = bool(visible)
        should_show = self._should_show_description_field()
        if not should_show and self.description_edit.hasFocus():
            self.description_edit.clearFocus()
            if self.title_edit.isEnabled() and not self.title_edit.isHidden():
                self.title_edit.setFocus(Qt.FocusReason.OtherFocusReason)
        self._sync_hidden_metadata_row_visibility()

    def set_show_hidden_metadata_fields_if_not_empty(self, enabled: bool) -> None:
        self._show_hidden_metadata_fields_if_not_empty = bool(enabled)
        self._sync_hidden_metadata_row_visibility()

    def set_non_text_metadata_protection(self, enabled: bool) -> None:
        self._protect_non_text_metadata = bool(enabled)
        self._apply_metadata_read_only_state()

    def reload_map_links(self) -> None:
        self._clear_qgis_map_status()
        self._map_links = list(get_user_setting(UserSettingKey.MAP_LINKS) or [])
        self._qgis_map_enabled = get_user_setting(
            UserSettingKey.QGIS_REMOTE_CONTROL
        ).enabled
        self.map_btn.setVisible(self._map_option_count() > 0)
        if self._map_menu is not None:
            self._map_menu.close()
            self._map_menu.deleteLater()
            self._map_menu = None
        self._update_map_button_state()

    def _metadata_value_is_visible(self, value: object) -> bool:
        if value == MULTIPLE_VALUES:
            return True
        return bool(str(value or "").strip())

    def _should_show_description_field(self) -> bool:
        if self._show_description_field:
            return True
        if not self._show_hidden_metadata_fields_if_not_empty:
            return False
        return self._metadata_value_is_visible(self.description_edit.toPlainText())

    def _should_show_lens_fields(self) -> bool:
        if not self._show_hidden_metadata_fields_if_not_empty:
            return False
        return any(
            self._metadata_value_is_visible(widget.text())
            for widget in self._lens_edit_widgets.values()
        )

    def _sync_hidden_metadata_row_visibility(self) -> None:
        description_visible = self._should_show_description_field()
        self.description_label.setVisible(description_visible)
        self.description_edit.setVisible(description_visible)

        lens_visible = self._should_show_lens_fields()
        for label, edit in self._lens_row_widgets.values():
            label.setVisible(lens_visible)
            edit.setVisible(lens_visible)

    def _is_field_gui_editable(self, field_name: str) -> bool:
        if field_name not in self._field_edit_widgets:
            return True
        if not self._protect_non_text_metadata:
            return True
        return field_name in GUI_EDITABLE_METADATA_FIELDS_WHEN_PROTECTED

    def _apply_metadata_read_only_state(self) -> None:
        for field_name, widget in self._field_edit_widgets.items():
            is_editable = self._is_field_gui_editable(field_name)
            widget.setReadOnly(not is_editable)
            if is_editable:
                widget.setToolTip("")
            else:
                widget.setToolTip(PROTECTED_FIELD_TOOLTIP)

    def commit_pending_edits(self) -> bool:
        """Commit editor drafts before a metadata export or import."""
        if not self._current_items:
            return True
        pending = []
        for field_name, widget in self._field_edit_widgets.items():
            if not widget.isEnabled() or not self._is_field_gui_editable(field_name):
                continue
            text = (
                widget.toPlainText()
                if isinstance(widget, QPlainTextEdit)
                else widget.text()
            )
            if text == MULTIPLE_VALUES or text == widget._original_value:
                continue
            if isinstance(widget, (CoordinateEdit, TimeEdit)):
                widget._validate()
                if not widget._is_valid:
                    widget.setFocus()
                    return False
            pending.append(field_name)
        for field_name in pending:
            self._on_field_saved(field_name)
        return True

    def shutdown_background_saves(
        self, timeout_ms: int, *, clear_queued: bool = True
    ) -> bool:
        """Stop pending DB save tasks for a clean app shutdown."""
        completed = drain_qthread_pool(
            self._db_writer_pool,
            timeout_ms,
            clear_queued=clear_queued,
        )
        if not completed:
            logger.warning(
                "Timed out waiting for edit panel metadata saves to finish on shutdown"
            )
        return completed

    def show_selection_pending(self, count: int) -> None:
        self._clear_qgis_map_status()
        self._current_items = []
        self._is_multi_select = bool(count > 1)
        self._has_missing_data = False
        self._set_editing_enabled(False)
        self.reading_label.hide()
        self._update_map_button_state()

    def clear_selection_pending(self) -> None:
        self.reading_label.hide()

    def update_for_selection(self, items: list[ImageItem]):
        """Update the panel for a selection of items.

        Args:
            items: List of selected ImageItem objects.
        """
        self.clear_selection_pending()
        if (
            len(items) != 1
            or len(self._current_items) != 1
            or items[0].path != self._current_items[0].path
        ):
            self._clear_qgis_map_status()
        self._current_items = items
        self._is_multi_select = len(items) > 1

        if not items:
            self._clear_fields()
            self._set_editing_enabled(False)
            self._update_map_button_state()
            return

        # Check if any items are still missing DB data (EXIF not read yet)
        self._has_missing_data = any(
            not self.db_manager.get_db_for_image(item.path).has_metadata(item.path)
            for item in items
        )

        if self._has_missing_data:
            self._clear_fields()
            self._set_editing_enabled(False)
            self.reading_label.setText("Reading...")
            self.reading_label.show()
            self._update_map_button_state()
            return

        self.reading_label.hide()
        self._set_editing_enabled(True)

        # Gather values for each field
        field_values = self._gather_field_values(items)

        # Update each field
        self._update_field(
            DBFields.TITLE, field_values[DBFields.TITLE], self.title_edit
        )
        self._update_field(
            DBFields.DESCRIPTION,
            field_values[DBFields.DESCRIPTION],
            self.description_edit,
        )
        self._update_coordinate_field(
            DBFields.LATITUDE, field_values[DBFields.LATITUDE], self.lat_edit
        )
        self._update_coordinate_field(
            DBFields.LONGITUDE, field_values[DBFields.LONGITUDE], self.lon_edit
        )
        self._update_field(
            DBFields.KEYWORDS, field_values[DBFields.KEYWORDS], self.keywords_edit
        )
        self._update_field(
            DBFields.TIME_TAKEN, field_values[DBFields.TIME_TAKEN], self.time_edit
        )
        self._update_lens_fields(field_values)
        self._update_map_button_state()
        self._sync_hidden_metadata_row_visibility()

    def _gather_field_values(self, items: list[ImageItem]) -> dict:
        """Gather field values from items, preferring cached db_metadata.

        Uses item.db_metadata if available (most up-to-date after saves),
        otherwise falls back to querying the database.

        Returns:
            Dictionary mapping field names to values or MULTIPLE_VALUES.
        """
        fields = {field: set() for field in EDITABLE_FIELDS}

        for item in items:
            # Prefer cached db_metadata (updated synchronously after saves)
            db_data = item.db_metadata
            if db_data is None:
                # Fall back to database query
                db = self.db_manager.get_db_for_image(item.path)
                db_data = db.get_metadata(item.path)

            if db_data is not None:
                for field in fields:
                    value = db_data.get(field)
                    fields[field].add(value if value is not None else "")
            else:
                # No DB data yet - show empty for all fields
                for field in fields:
                    fields[field].add("")

        # Convert sets to single values or MULTIPLE_VALUES
        result = {}
        for field, values in fields.items():
            if len(values) == 1:
                result[field] = values.pop()
            else:
                result[field] = MULTIPLE_VALUES

        return result

    def _update_field(self, field_name: str, value, widget):
        """Update a text field widget."""
        if value == MULTIPLE_VALUES:
            widget.set_value(MULTIPLE_VALUES)
        else:
            widget.set_value(str(value) if value else "")

    def _update_lens_fields(self, field_values: dict) -> None:
        for field_name, widget in self._lens_edit_widgets.items():
            self._update_field(field_name, field_values[field_name], widget)

    def _update_coordinate_field(self, field_name: str, value, widget):
        """Update a coordinate field widget."""
        if value == MULTIPLE_VALUES:
            widget.set_value(None)
            widget.setText(MULTIPLE_VALUES)
            widget._original_value = MULTIPLE_VALUES
            widget._validate()
        elif value == "" or value is None:
            widget.set_value(None)
        else:
            widget.set_value(float(value))

    def _clear_fields(self):
        """Clear all fields."""
        self.title_edit.set_value("")
        self.description_edit.set_value("")
        self.lat_edit.set_value(None)
        self.lon_edit.set_value(None)
        self.keywords_edit.set_value("")
        self.time_edit.set_value("")
        for widget in self._lens_edit_widgets.values():
            widget.set_value("")
        self._update_map_button_state()
        self._sync_hidden_metadata_row_visibility()

    def _map_option_count(self) -> int:
        return len(self._map_links) + self._qgis_map_enabled

    def _map_coordinates(self) -> tuple[float, float] | None:
        lat, lon = self.lat_edit.get_value(), self.lon_edit.get_value()
        if lat is None or lon is None:
            return None
        return lat, lon

    def _update_map_button_state(self) -> None:
        if not hasattr(self, "map_btn"):
            return
        if self.map_btn.isHidden():
            self.map_btn.setEnabled(False)
            return

        can_open = (
            len(self._current_items) == 1
            and not self._is_multi_select
            and not self._has_missing_data
            and self._map_coordinates() is not None
        )
        self.map_btn.setEnabled(can_open)

    def _open_map_option(self, option: MapLinkOption) -> None:
        coordinates = self._map_coordinates()
        if not self.map_btn.isEnabled() or coordinates is None:
            return
        lat, lon = coordinates
        try:
            url = option.url_template.format(lat=lat, lon=lon)
        except Exception:
            logger.warning("Invalid map link template for option %r", option.name)
            return
        webbrowser.open_new_tab(url)
        self.interaction_finished.emit()

    def _on_open_map(self) -> None:
        if not self.map_btn.isEnabled():
            return

        if self._map_option_count() == 1:
            if self._qgis_map_enabled:
                self._request_qgis_map()
            else:
                self._open_map_option(self._map_links[0])
            return

        if self._map_menu is not None:
            self._map_menu.deleteLater()

        menu = QMenu(self.map_btn)
        self._populate_map_menu(menu)
        self._map_menu = menu
        menu.popup(self.map_btn.mapToGlobal(self.map_btn.rect().bottomLeft()))

    def add_map_action(self, menu: QMenu) -> None:
        if self.map_btn.isHidden():
            return
        label = self.map_btn.text()
        if self._map_option_count() == 1:
            action = menu.addAction(label, self._on_open_map)
        else:
            submenu = menu.addMenu(label)
            self._populate_map_menu(submenu)
            action = submenu.menuAction()
        action.setEnabled(self.map_btn.isEnabled())

    def _populate_map_menu(self, menu: QMenu) -> None:
        for option in self._map_links:
            action = menu.addAction(option.name)
            action.triggered.connect(
                lambda _checked=False, current_option=option: self._open_map_option(
                    current_option
                )
            )
        if self._qgis_map_enabled:
            menu.addAction("QGIS Remote Control", self._request_qgis_map)

    def _request_qgis_map(self) -> None:
        coordinates = self._map_coordinates()
        if (
            self._qgis_map_enabled
            and self.map_btn.isEnabled()
            and coordinates is not None
        ):
            self.qgis_map_requested.emit(self._current_items[0].path, *coordinates)
            self.interaction_finished.emit()

    def _clear_qgis_map_status(self) -> None:
        self._qgis_map_pending = False
        label = self.qgis_map_status_label
        label.hide()
        if label.full_text:
            label.setText("")
            label.setToolTip("")

    def start_qgis_map_request(self) -> None:
        self._clear_qgis_map_status()
        self._qgis_map_pending = True

    def finish_qgis_map_request(self, result: QgisMapResult | None) -> None:
        if not self._qgis_map_pending:
            return
        self._qgis_map_pending = False
        if result is not None:
            status = result.status
            color = (
                Qt.GlobalColor.darkYellow
                if status
                in (QgisMapStatus.ZOOMED_TO_POSITION, QgisMapStatus.LAYER_NOT_FOUND)
                else Qt.GlobalColor.red
            )
            self.qgis_map_status_label.setStyleSheet(f"color: {QColor(color).name()};")
            self.qgis_map_status_label.setText(status.value)
            self.qgis_map_status_label.setToolTip(
                result.remote_message or "" if status is QgisMapStatus.OPERATION else ""
            )
            self.qgis_map_status_label.show()

    def _on_field_saved(self, field_name: str):
        """Handle field save event."""
        if not self._current_items:
            return
        if not self._is_field_gui_editable(field_name):
            return

        # Get the new value
        value = self._get_field_value(field_name)

        # If the value is MULTIPLE_VALUES, do not save (no edit was performed)
        if value == MULTIPLE_VALUES:
            return

        # Save to all selected items
        for item in self._current_items:
            self._save_field_for_item(item, field_name, value)

        if field_name == DBFields.KEYWORDS:
            self.keywords_edit.set_value(value or "")

        self.metadata_saved.emit(field_name)
        self.edit_finished.emit()

    def _get_field_value(self, field_name: str):
        """Get the current value from a field widget."""
        if field_name == DBFields.TITLE:
            return self.title_edit.text() or None
        elif field_name == DBFields.DESCRIPTION:
            text = self.description_edit.toPlainText()
            return text if text else None
        elif field_name == DBFields.LATITUDE:
            return self.lat_edit.get_value()
        elif field_name == DBFields.LONGITUDE:
            return self.lon_edit.get_value()
        elif field_name == DBFields.KEYWORDS:
            return normalize_keywords(self.keywords_edit.text())
        elif field_name == DBFields.TIME_TAKEN:
            return self.time_edit.get_value()
        elif field_name in DBFields.MANUAL_LENS_FIELDS:
            text = self._lens_edit_widgets[field_name].text().strip()
            return text or None
        return None

    def _save_field_for_item(self, item: ImageItem, field_name: str, value):
        """Save a single field for an item."""
        db = self.db_manager.get_db_for_image(item.path)

        # Get existing data or create new
        existing = db.get_metadata(item.path)
        if existing:
            data = existing.copy()
        else:
            # Initialize with empty values
            data = {field: None for field in EDITABLE_FIELDS}

        # Update the specific field
        data[field_name] = value

        submit_background_save = getattr(
            self.window(),
            "_submit_background_metadata_save",
            None,
        )
        if callable(submit_background_save):
            submit_background_save(
                file_path=item.path,
                data=data,
                changed_fields={field_name},
                source="edit_panel",
            )
        else:
            worker = MetadataSaveWorker(
                self.db_manager,
                item.path,
                data,
                changed_fields={field_name},
                source="edit_panel",
            )
            self._db_writer_pool.start(worker)

        # Update item's cached db_metadata
        item.db_metadata = data

    def _on_edit_cancelled(self):
        """Handle edit cancellation."""
        self.edit_finished.emit()

    def _on_open_keyword_tree(self):
        """Open the keyword tree dialog."""
        if not self._current_items:
            return

        from .keyword.keyword_tree_dialog import KeywordTreeDialog

        dialog = KeywordTreeDialog(
            self._current_items,
            self._keyword_tree_manager,
            parent=self,
        )

        try:
            with managed_modal_dialog(dialog):
                accepted = dialog.exec() == QDialog.DialogCode.Accepted
                modifications = dialog.get_modifications() if accepted else {}
            if modifications:
                self._apply_keyword_modifications(modifications)
        finally:
            self.interaction_finished.emit()

    def _apply_keyword_modifications(self, modifications: dict[str, bool]):
        """Apply keyword modifications to all selected items.

        Preserves original keyword order: removes deleted keywords from their
        positions, adds new keywords at the end.

        Args:
            modifications: Dict mapping keyword name to True (add) or False (remove).
        """
        for item in self._current_items:
            # Get current keywords as ordered list
            current_kws: list[str] = []
            if item.db_metadata and item.db_metadata.get(DBFields.KEYWORDS):
                current_kws = normalize_keyword_list(
                    parse_keywords(item.db_metadata[DBFields.KEYWORDS])
                )

            # Apply removals (filter out removed keywords, preserving order)
            removed = {
                clean_keyword.casefold()
                for keyword, is_add in modifications.items()
                if is_add is False
                for clean_keyword in normalize_keyword_list([keyword])
            }
            result_kws = [kw for kw in current_kws if kw.casefold() not in removed]

            # Apply additions (add new keywords at the end)
            existing = {kw.casefold() for kw in result_kws}
            for keyword, is_add in modifications.items():
                if not is_add:
                    continue
                cleaned = normalize_keyword_list([keyword])
                if not cleaned:
                    continue
                clean_keyword = cleaned[0]
                key = clean_keyword.casefold()
                if key not in existing:
                    result_kws.append(clean_keyword)
                    existing.add(key)

            # Format and save
            new_value = format_keywords(normalize_keyword_list(result_kws))
            self._save_field_for_item(item, DBFields.KEYWORDS, new_value or None)

        # Update the keywords field display
        self.update_for_selection(self._current_items)
        self.metadata_saved.emit(DBFields.KEYWORDS)
        self.edit_finished.emit()
