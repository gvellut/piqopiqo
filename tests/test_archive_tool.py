"""Tests for the Archive tool workflow."""

from __future__ import annotations

import json
from pathlib import Path
import time
import uuid

from PySide6.QtCore import QCoreApplication, QEvent, QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QWidget
import pytest
from shiboken6 import isValid

from piqopiqo.background.media_man import FolderPrimingResult
from piqopiqo.cache_paths import set_cache_base_dir
from piqopiqo.components.summary_text_edit import SummaryTextEdit
from piqopiqo.main_window import MainWindow
from piqopiqo.model import FilterCriteria, ImageItem
from piqopiqo.ssf.settings_state import (
    StateKey,
    UserSettingKey,
    get_state,
    get_state_value,
    init_qsettings_store,
    set_user_setting,
)
from piqopiqo.tools.archive import (
    ArchiveDialog,
    ArchiveMoveResult,
    ArchiveMoveWorker,
    launch_archive,
)
from piqopiqo.tools.metadata_json import MetadataJsonResult


class _SignalStub:
    def connect(self, *_args, **_kwargs) -> None:
        return None


class _MediaManagerStub:
    next_priming_result = FolderPrimingResult({}, set())

    def __init__(self, *_args, **_kwargs):
        self.thumb_ready = _SignalStub()
        self.thumb_progress_updated = _SignalStub()
        self.editable_ready = _SignalStub()
        self.editable_terminal = _SignalStub()
        self.exif_progress_updated = _SignalStub()
        self.panel_fields_ready = _SignalStub()
        self.all_completed = _SignalStub()

    def reset_for_folder(
        self, _file_paths: list[str], _source_folders: list[str]
    ) -> FolderPrimingResult:
        return self.next_priming_result

    def pause_processing(self) -> None:
        return None

    def resume_processing(self) -> None:
        return None

    def update_visible(self, _visible_paths_in_order: list[str]) -> None:
        return None

    def has_errors(self) -> bool:
        return False

    def get_thumb_errors(self) -> dict[str, str]:
        return {}

    def get_exif_errors(self) -> dict[str, str]:
        return {}

    def add_files(self, _file_paths: list[str]) -> None:
        return None

    def remove_files(self, _file_paths: list[str]) -> None:
        return None

    def request_thumbnail(self, _file_path: str) -> None:
        return None

    def regenerate_thumbnails(self, _file_paths: list[str]) -> None:
        return None

    def refresh_files(self, _file_paths: list[str]) -> None:
        return None

    def reload_exif(self, _file_paths: list[str]) -> None:
        return None

    def ensure_panel_fields_loaded_from_db(self, _file_paths: list[str]) -> None:
        return None

    def refresh_exif_field_keys(self, _field_keys: list[str]) -> None:
        return None

    def editable_metadata_is_ready(self, _paths: list[str]) -> bool:
        return True

    def stop(self, timeout_s: float | None = None) -> None:  # noqa: ARG002
        return None


class _FakeArchiveMediaManager(QObject):
    write_progress = Signal(int, int)
    write_file_completed = Signal(str, bool, str)
    write_all_completed = Signal()

    def __init__(self):
        super().__init__()
        self.write_calls: list[list[tuple[str, dict]]] = []
        self.stop_write_calls = 0

    def write_exif(self, items: list[tuple[str, dict]]) -> None:
        self.write_calls.append(list(items))

    def stop_write(self) -> None:
        self.stop_write_calls += 1


class _WatcherControlSpy:
    def __init__(self) -> None:
        self.suspend_calls = 0
        self.resume_calls = 0

    def suspend(self) -> None:
        self.suspend_calls += 1

    def resume_and_refresh(self) -> None:
        self.resume_calls += 1


class _FakeArchiveDbManager:
    def __init__(self, *, ready: bool = True):
        self.ready = ready
        self.ensure_calls: list[list[ImageItem]] = []

    def ensure_items_metadata_ready(self, items: list[ImageItem]) -> bool:
        self.ensure_calls.append(list(items))
        return self.ready


class _FakeLaunchPhotoModel:
    def __init__(self, all_photos: list[ImageItem], source_folders: list[str]):
        self.all_photos = list(all_photos)
        self.source_folders = list(source_folders)


class _FakeLaunchWindow(QWidget):
    def __init__(
        self,
        *,
        root_folder: str | None,
        all_photos: list[ImageItem] | None = None,
        source_folders: list[str] | None = None,
        watcher_control=None,
    ):
        super().__init__()
        self.root_folder = root_folder
        self.photo_model = _FakeLaunchPhotoModel(all_photos or [], source_folders or [])
        self.open_settings_calls: list[UserSettingKey] = []
        self._workspace_watcher = watcher_control

    @property
    def workspace_watcher_control(self):
        return self._workspace_watcher

    def open_settings_for_key(self, key: UserSettingKey) -> None:
        self.open_settings_calls.append(key)


class _FakeArchiveWindow(QWidget):
    def __init__(self, *, ready: bool = True):
        super().__init__()
        self.media_manager = _FakeArchiveMediaManager()
        self.db_manager = _FakeArchiveDbManager(ready=ready)
        self.prepare_calls = 0
        self.resume_calls = 0
        self.unload_calls: list[bool] = []
        self.folder_dialog_hint_updates: list[str] = []
        self.removed_recent_folders: list[str] = []

    def _prepare_workspace_for_archive_move(self) -> None:
        self.prepare_calls += 1

    def _resume_workspace_after_archive_failure(self) -> None:
        self.resume_calls += 1

    def _unload_workspace(self, *, clear_last_folder: bool = False) -> None:
        self.unload_calls.append(bool(clear_last_folder))

    def _set_folder_dialog_directory_hint_from_folder(
        self,
        folder_path: str | None,
    ) -> None:
        self.folder_dialog_hint_updates.append(str(folder_path or ""))

    def _remove_recent_folder_from_history(self, folder_path: str | None) -> None:
        self.removed_recent_folders.append(str(folder_path or ""))


@pytest.fixture
def qapp(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance()
    if app is None:
        app = QApplication([])

    core = QCoreApplication.instance()
    core.setOrganizationName("PiqoPiqoTests")
    core.setOrganizationDomain("tests.local")
    core.setApplicationName(f"piqopiqo-test-archive-{uuid.uuid4().hex}")
    yield app
    app.closeAllWindows()
    app.processEvents()


@pytest.fixture
def settings_store():
    init_qsettings_store(dyn=True)
    return get_state()


@pytest.fixture
def main_window(qapp, settings_store, monkeypatch, tmp_path):  # noqa: ARG001
    set_cache_base_dir(tmp_path / "cache")
    _MediaManagerStub.next_priming_result = FolderPrimingResult({}, set())
    monkeypatch.setattr("piqopiqo.main_window.MediaManager", _MediaManagerStub)
    monkeypatch.setattr(
        "piqopiqo.main_window.refresh_main_screen_color_space_cache_macos",
        lambda: None,
    )

    root_folder = tmp_path / "root"
    root_folder.mkdir()
    images = [
        {
            "path": str(root_folder / "a.jpg"),
            "name": "a.jpg",
            "state": 0,
            "created": "2026-01-01 10:00:00",
            "source_folder": str(root_folder),
        }
    ]
    window = MainWindow(images, [str(root_folder)], str(root_folder))
    yield window
    window.close()


def _item(path: str) -> ImageItem:
    return ImageItem(
        path=path,
        name=path.rsplit("/", 1)[-1],
        created="2026-01-01 10:00:00",
        source_folder=path.rsplit("/", 1)[0],
    )


def _wait_for_archive_json(qapp, dialog):
    from PySide6.QtTest import QTest

    deadline = time.monotonic() + 5
    while dialog._running_stage == "json" and time.monotonic() < deadline:
        qapp.processEvents()
        QTest.qWait(10)
    qapp.processEvents()


@pytest.mark.parametrize("save_exif", [False, True])
def test_archive_json_is_saved_before_move(
    qapp, settings_store, tmp_path, monkeypatch, save_exif
):
    root = tmp_path / "photos"
    nested = root / "nested"
    nested.mkdir(parents=True)
    first = _item(str(root / "same.jpg"))
    second = _item(str(nested / "same.PNG"))
    first.db_metadata = {"title": "Root", "label": "Red"}
    second.db_metadata = {"title": "Nested"}
    window = _FakeArchiveWindow()
    monkeypatch.setattr(
        "piqopiqo.tools.archive.prepare_metadata_json", lambda *_args: True
    )
    dialog = ArchiveDialog(
        window,
        root_folder=str(root),
        archive_path=str(tmp_path / "archive"),
        items=[first, second],
        source_folders=[str(root), str(nested)],
    )
    dialog.save_exif_checkbox.setChecked(save_exif)
    assert not dialog.save_metadata_json_checkbox.isChecked()
    dialog.save_metadata_json_checkbox.setChecked(True)
    moved = []

    def move():
        moved.append([
            json.loads((folder / "pq2meta.json").read_text())
            for folder in (root, nested)
        ])
        dialog._running = False
        dialog._running_stage = None

    dialog._start_move_stage = move
    dialog._start_archive()
    assert get_state_value(StateKey.ARCHIVE_SAVE_METADATA_JSON) is True
    if save_exif:
        assert len(window.media_manager.write_calls) == 1
        assert not (root / "pq2meta.json").exists()
        window.media_manager.write_all_completed.emit()
    else:
        assert window.media_manager.write_calls == []
    _wait_for_archive_json(qapp, dialog)
    assert moved == [
        [
            {"same.jpg": {"title": "Root", "label": "Red"}},
            {"same.PNG": {"title": "Nested"}},
        ]
    ]
    assert dialog.save_metadata_json_checkbox.isHidden()
    dialog.close()
    reopened = ArchiveDialog(
        window,
        root_folder=str(root),
        archive_path=str(tmp_path / "archive"),
        items=[],
        source_folders=[],
    )
    assert reopened.save_metadata_json_checkbox.isChecked()
    reopened.close()


def test_archive_json_failure_prevents_move_and_resumes_watcher(
    qapp, settings_store, tmp_path, monkeypatch
):
    item = _item(str(tmp_path / "photo.jpg"))
    item.db_metadata = {"title": "Title"}
    watcher = _WatcherControlSpy()
    window = _FakeArchiveWindow()
    monkeypatch.setattr(
        "piqopiqo.tools.archive.prepare_metadata_json", lambda *_args: True
    )

    def fail(*_args, **_kwargs):
        raise OSError("Destination is full")

    monkeypatch.setattr("piqopiqo.tools.metadata_json.save_metadata_json", fail)
    dialog = ArchiveDialog(
        window,
        root_folder=str(tmp_path),
        archive_path=str(tmp_path / "archive"),
        items=[item],
        source_folders=[str(tmp_path)],
        watcher_control=watcher,
    )
    moved = []
    dialog._start_move_stage = lambda: moved.append(True)
    dialog.save_metadata_json_checkbox.setChecked(True)
    dialog._start_archive()
    _wait_for_archive_json(qapp, dialog)
    assert moved == []
    assert watcher.suspend_calls == watcher.resume_calls == 1
    assert dialog.current_screen_id == "result"
    assert "folder was not moved" in dialog.message_label.text()
    assert "Destination is full" in dialog.details_text.toPlainText()
    dialog.close()


def test_archive_both_exports_accept_completed_empty_photos(
    qapp, settings_store, tmp_path, monkeypatch
):
    item = _item(str(tmp_path / "empty.PNG"))
    window = _FakeArchiveWindow(ready=False)
    monkeypatch.setattr(
        "piqopiqo.tools.archive.prepare_metadata_json", lambda *_args: True
    )
    dialog = ArchiveDialog(
        window,
        root_folder=str(tmp_path),
        archive_path=str(tmp_path / "archive"),
        items=[item],
        source_folders=[str(tmp_path)],
    )
    dialog.save_exif_checkbox.setChecked(True)
    dialog.save_metadata_json_checkbox.setChecked(True)
    moved = []

    def move():
        moved.append(json.loads((tmp_path / "pq2meta.json").read_text()))
        dialog._running = False
        dialog._running_stage = None

    dialog._start_move_stage = move
    dialog._start_archive()
    _wait_for_archive_json(qapp, dialog)
    assert moved == [{"empty.PNG": {}}]
    assert window.media_manager.write_calls == []
    dialog.close()


def test_archive_json_cancel_and_readiness_prevent_move(
    qapp, settings_store, tmp_path, monkeypatch
):
    item = _item(str(tmp_path / "photo.jpg"))
    item.db_metadata = {}
    window = _FakeArchiveWindow()
    dialog = ArchiveDialog(
        window,
        root_folder=str(tmp_path),
        archive_path=str(tmp_path / "archive"),
        items=[item],
        source_folders=[str(tmp_path)],
    )
    dialog.save_metadata_json_checkbox.setChecked(True)
    moved = []
    dialog._start_move_stage = lambda: moved.append(True)
    monkeypatch.setattr(
        "piqopiqo.tools.archive.prepare_metadata_json", lambda *_args: False
    )
    dialog._start_archive()
    assert dialog.current_screen_id == "confirm"
    assert moved == []
    monkeypatch.setattr(
        "piqopiqo.tools.archive.prepare_metadata_json", lambda *_args: True
    )
    monkeypatch.setattr(dialog, "start_task", lambda *_args: None)
    dialog._start_archive()
    dialog._on_ok_clicked()
    assert dialog._json_worker._cancel_requested.is_set()
    # Completion may already be queued when Cancel is clicked.
    dialog._on_json_finished(MetadataJsonResult())
    assert moved == []
    assert "cancelled" in dialog.message_label.text()
    assert not (tmp_path / "pq2meta.json").exists()
    dialog.close()


def test_json_import_refreshes_main_window_filters(main_window, qapp, tmp_path):
    from piqopiqo.tools.metadata_json import MetadataJsonDialog

    item = main_window.photo_model.all_photos[0]
    db = main_window.db_manager.get_db_for_image(item.path)
    db.save_metadata(item.path, {"title": "visible"})
    item.db_metadata = db.get_metadata(item.path)
    main_window.photo_model.set_filter(FilterCriteria(search_text="visible"))
    assert main_window.photo_model.photos == [item]
    (Path(item.path).parent / "pq2meta.json").write_text(
        json.dumps({item.name: {"title": "hidden"}})
    )
    dialog = MetadataJsonDialog(main_window, load=True)
    dialog._start()
    from PySide6.QtTest import QTest

    deadline = time.monotonic() + 5
    while dialog.current_screen_id == "progress" and time.monotonic() < deadline:
        qapp.processEvents()
        QTest.qWait(10)
    assert dialog.current_screen_id == "result"
    assert item.db_metadata["title"] == "hidden"
    assert main_window.photo_model.photos == []
    dialog.close()


def test_launch_archive_warns_when_no_folder_loaded(qapp, settings_store, monkeypatch):  # noqa: ARG001
    window = _FakeLaunchWindow(root_folder=None)
    info_calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "piqopiqo.tools.archive.QMessageBox.information",
        lambda _parent, title, text: info_calls.append((title, text)),
    )

    launch_archive(window)

    assert info_calls == [("Archive", "No folder is currently loaded.")]


def test_launch_archive_redirects_to_settings_for_missing_destination(
    qapp,
    settings_store,
    tmp_path,
    monkeypatch,  # noqa: ARG001
):
    root_folder = tmp_path / "20250502_annecy"
    root_folder.mkdir()
    window = _FakeLaunchWindow(root_folder=str(root_folder))
    prompted: list[str] = []
    monkeypatch.setattr(
        "piqopiqo.tools.archive.prompt_open_settings_for_missing_setting",
        lambda _parent, *, title, text, icon=None: (
            prompted.append(f"{title}:{text}") or True
        ),
    )

    launch_archive(window)

    assert prompted
    assert window.open_settings_calls == [UserSettingKey.ARCHIVE_DESTINATION]


def test_launch_archive_stops_on_same_name_conflict(
    qapp,
    settings_store,
    tmp_path,
    monkeypatch,  # noqa: ARG001
):
    root_folder = tmp_path / "20250502_annecy"
    root_folder.mkdir()
    destination = tmp_path / "archive"
    destination.mkdir()
    (destination / root_folder.name).mkdir()
    set_user_setting(UserSettingKey.ARCHIVE_DESTINATION, str(destination))

    window = _FakeLaunchWindow(root_folder=str(root_folder))
    warning_calls: list[tuple[str, str]] = []
    created: list[object] = []
    monkeypatch.setattr(
        "piqopiqo.tools.archive.QMessageBox.warning",
        lambda _parent, title, text: warning_calls.append((title, text)),
    )
    monkeypatch.setattr(
        "piqopiqo.tools.archive.ArchiveDialog",
        lambda *args, **kwargs: created.append((args, kwargs)),
    )

    launch_archive(window)

    assert len(warning_calls) == 1
    assert warning_calls[0][0] == "Archive"
    assert "already contains a folder with the same name" in warning_calls[0][1]
    assert created == []


def test_launch_archive_uses_all_photos_not_visible_photos(
    qapp,
    settings_store,
    tmp_path,
    monkeypatch,  # noqa: ARG001
):
    root_folder = tmp_path / "20250502_annecy"
    root_folder.mkdir()
    destination = tmp_path / "archive"
    destination.mkdir()
    set_user_setting(UserSettingKey.ARCHIVE_DESTINATION, str(destination))

    all_photo = _item("/photos/root/all.jpg")
    window = _FakeLaunchWindow(
        root_folder=str(root_folder),
        all_photos=[all_photo],
        source_folders=["/photos/root"],
    )

    captured: dict[str, object] = {}

    class _DialogStub:
        def __init__(self, _window, **kwargs) -> None:
            captured.update(kwargs)

        def exec(self) -> int:
            return 0

        def deleteLater(self):
            self.deletion_scheduled = True

        def stop_all_tasks(self, *, cancel):
            self.tasks_cancelled = cancel

    monkeypatch.setattr("piqopiqo.tools.archive.ArchiveDialog", _DialogStub)

    launch_archive(window)

    assert captured["items"] == [all_photo]
    assert captured["source_folders"] == ["/photos/root"]


def test_launch_archive_schedules_native_dialog_deletion(
    qapp,
    settings_store,
    tmp_path,
    monkeypatch,
):
    root_folder = tmp_path / "photos"
    root_folder.mkdir()
    destination = tmp_path / "archive"
    destination.mkdir()
    set_user_setting(UserSettingKey.ARCHIVE_DESTINATION, str(destination))
    window = _FakeLaunchWindow(root_folder=str(root_folder))
    window.media_manager = _FakeArchiveMediaManager()
    dialogs = []

    def dismiss(dialog):
        dialogs.append(dialog)
        QTimer.singleShot(0, dialog.reject)
        return QDialog.exec(dialog)

    monkeypatch.setattr(ArchiveDialog, "exec", dismiss)
    launch_archive(window)
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert not isValid(dialogs[0])
    assert root_folder.is_dir()


def test_launch_archive_passes_workspace_watcher_control(
    qapp,
    settings_store,
    tmp_path,
    monkeypatch,  # noqa: ARG001
):
    root_folder = tmp_path / "20250502_annecy"
    root_folder.mkdir()
    destination = tmp_path / "archive"
    destination.mkdir()
    set_user_setting(UserSettingKey.ARCHIVE_DESTINATION, str(destination))

    watcher_control = _WatcherControlSpy()
    window = _FakeLaunchWindow(
        root_folder=str(root_folder),
        watcher_control=watcher_control,
    )

    captured: dict[str, object] = {}

    class _DialogStub:
        def __init__(self, _window, **kwargs) -> None:
            captured.update(kwargs)

        def exec(self) -> int:
            return 0

        def deleteLater(self):
            self.deletion_scheduled = True

        def stop_all_tasks(self, *, cancel):
            self.tasks_cancelled = cancel

    monkeypatch.setattr("piqopiqo.tools.archive.ArchiveDialog", _DialogStub)

    launch_archive(window)

    assert captured["watcher_control"] is watcher_control


def test_archive_dialog_checkbox_state_round_trip(qapp, settings_store):  # noqa: ARG001
    get_state().set(StateKey.ARCHIVE_SAVE_EXIF, True)
    window = _FakeArchiveWindow()
    dialog = ArchiveDialog(
        window,
        root_folder="/photos/root",
        archive_path="/archive/root",
        items=[],
        source_folders=[],
    )
    try:
        dialog.save_exif_checkbox.setChecked(False)
        dialog._start_move_stage = lambda: None

        dialog._start_archive()

        assert get_state_value(StateKey.ARCHIVE_SAVE_EXIF) is False
    finally:
        dialog.close()


def test_archive_dialog_initial_focus_is_ok_button(qapp, settings_store):  # noqa: ARG001
    window = _FakeArchiveWindow()
    dialog = ArchiveDialog(
        window,
        root_folder="/photos/root",
        archive_path="/archive/root",
        items=[],
        source_folders=[],
    )

    dialog.show()
    qapp.processEvents()

    assert dialog.ok_btn.hasFocus() is True
    assert dialog.save_exif_checkbox.hasFocus() is False

    dialog.close()


def test_archive_dialog_exif_stage_shows_compact_progress_and_suspends_watcher(
    qapp,
    settings_store,  # noqa: ARG001
):
    watcher_control = _WatcherControlSpy()
    window = _FakeArchiveWindow()
    item = _item("/photos/root/a.jpg")
    item.db_metadata = {"title": "Title"}
    dialog = ArchiveDialog(
        window,
        root_folder="/photos/root",
        archive_path="/archive/root",
        items=[item],
        source_folders=["/photos/root"],
        watcher_control=watcher_control,
    )

    dialog.show()
    qapp.processEvents()
    initial_height = dialog.height()

    dialog.save_exif_checkbox.setChecked(True)
    dialog._start_archive()
    qapp.processEvents()

    assert watcher_control.suspend_calls == 1
    assert dialog.confirm_label.isHidden() is True
    assert dialog.progress_header_widget.isHidden() is False
    assert dialog.progress_count_label.text() == "0/1"
    assert dialog.ok_btn.text() == "Cancel"
    assert dialog.ok_btn.isEnabled() is True
    assert dialog.cancel_btn.isHidden() is True
    assert dialog.save_exif_checkbox.isHidden() is True
    assert dialog.height() < initial_height

    dialog._cancel_exif_stage()
    dialog.close()


def test_archive_dialog_exif_progress_updates_counter_and_bar(
    qapp,
    settings_store,  # noqa: ARG001
):
    watcher_control = _WatcherControlSpy()
    window = _FakeArchiveWindow()
    items = [
        _item("/photos/root/a.jpg"),
        _item("/photos/root/b.jpg"),
        _item("/photos/root/c.jpg"),
    ]
    for index, item in enumerate(items):
        item.db_metadata = {"title": f"Title {index}"}

    dialog = ArchiveDialog(
        window,
        root_folder="/photos/root",
        archive_path="/archive/root",
        items=items,
        source_folders=["/photos/root"],
        watcher_control=watcher_control,
    )

    dialog.show()
    qapp.processEvents()
    dialog.save_exif_checkbox.setChecked(True)
    dialog._start_archive()
    window.media_manager.write_progress.emit(1, 3)
    qapp.processEvents()

    assert dialog.progress_bar.value() == 1
    assert dialog.progress_bar.format() == "1/3"
    assert dialog.progress_count_label.text() == "1/3"
    assert dialog.ok_btn.height() >= dialog.ok_btn.sizeHint().height()

    dialog._cancel_exif_stage()


def test_archive_dialog_finished_state_keeps_current_width(
    qapp,
    settings_store,  # noqa: ARG001
):
    window = _FakeArchiveWindow()
    item = _item("/photos/root/a.jpg")
    item.db_metadata = {"title": "Title"}
    dialog = ArchiveDialog(
        window,
        root_folder="/photos/root",
        archive_path="/archive/root",
        items=[item],
        source_folders=["/photos/root"],
    )

    dialog.show()
    qapp.processEvents()
    dialog.resize(760, dialog.height())
    qapp.processEvents()

    dialog._show_finished_result(
        text=(
            "Archive complete.\nMoved to:\n"
            "/Volumes/CrucialX8/photos/__uploaded/20260308_croixstecatherine"
        ),
    )
    qapp.processEvents()

    assert dialog.width() == 760

    dialog.close()


def test_archive_dialog_finished_state_shows_summary_and_clickable_ok(
    qapp,
    settings_store,  # noqa: ARG001
):
    window = _FakeArchiveWindow()
    item = _item("/photos/root/a.jpg")
    item.db_metadata = {"title": "Title"}
    dialog = ArchiveDialog(
        window,
        root_folder="/photos/root",
        archive_path="/archive/root",
        items=[item],
        source_folders=["/photos/root"],
    )

    dialog.show()
    qapp.processEvents()
    dialog._show_finished_result(text="Archive complete.\nMoved to:\n/archive/root")
    qapp.processEvents()

    assert isinstance(dialog.summary_text, SummaryTextEdit)
    assert dialog.summary_text.isVisible() is True
    assert dialog.message_label.isHidden()
    assert (
        dialog.summary_text.toPlainText()
        == "Archive complete.\nMoved to:\n/archive/root"
    )
    assert dialog.progress_row.isHidden()
    assert dialog.progress_bar.isHidden()
    assert dialog.ok_btn.isVisible() is True
    assert dialog.ok_btn.height() >= dialog.ok_btn.sizeHint().height()

    dialog.close()


def test_archive_dialog_unchecked_exif_starts_move_immediately(qapp, settings_store):  # noqa: ARG001
    window = _FakeArchiveWindow()
    dialog = ArchiveDialog(
        window,
        root_folder="/photos/root",
        archive_path="/archive/root",
        items=[_item("/photos/root/a.jpg")],
        source_folders=["/photos/root"],
    )
    dialog.save_exif_checkbox.setChecked(False)
    started: list[bool] = []
    dialog._start_move_stage = lambda: started.append(True)

    dialog._start_archive()

    assert started == [True]
    assert window.media_manager.write_calls == []


def test_archive_dialog_exif_cancel_stops_before_move_and_resumes_watcher(
    qapp,
    settings_store,  # noqa: ARG001
):
    watcher_control = _WatcherControlSpy()
    window = _FakeArchiveWindow()
    item = _item("/photos/root/a.jpg")
    item.db_metadata = {"title": "Title"}
    dialog = ArchiveDialog(
        window,
        root_folder="/photos/root",
        archive_path="/archive/root",
        items=[item],
        source_folders=["/photos/root"],
        watcher_control=watcher_control,
    )
    started: list[bool] = []
    dialog._start_move_stage = lambda: started.append(True)

    dialog.save_exif_checkbox.setChecked(True)
    dialog._start_archive()
    dialog._on_ok_clicked()
    window.media_manager.write_all_completed.emit()

    assert window.media_manager.stop_write_calls == 1
    assert watcher_control.suspend_calls == 1
    assert watcher_control.resume_calls == 1
    assert started == []
    assert dialog._finished is True
    assert isinstance(dialog.message_label, QLabel)
    assert dialog.message_label.isHidden() is False
    assert dialog.message_label.text() == "Archive cancelled. The folder was not moved."
    assert dialog.summary_text.isHidden()


def test_archive_dialog_exif_failure_stops_before_move(qapp, settings_store):  # noqa: ARG001
    window = _FakeArchiveWindow()
    watcher_control = _WatcherControlSpy()
    item = _item("/photos/root/a.jpg")
    item.db_metadata = {"title": "Title"}
    dialog = ArchiveDialog(
        window,
        root_folder="/photos/root",
        archive_path="/archive/root",
        items=[item],
        source_folders=["/photos/root"],
        watcher_control=watcher_control,
    )
    dialog.save_exif_checkbox.setChecked(True)
    started: list[bool] = []
    dialog._start_move_stage = lambda: started.append(True)

    dialog._start_archive()
    window.media_manager.write_file_completed.emit(item.path, False, "boom")
    window.media_manager.write_all_completed.emit()

    assert len(window.media_manager.write_calls) == 1
    assert watcher_control.suspend_calls == 1
    assert watcher_control.resume_calls == 1
    assert started == []
    assert dialog._finished is True
    assert isinstance(dialog.message_label, QLabel)
    assert dialog.message_label.isHidden() is False
    assert dialog.message_label.text() == (
        "Archive stopped because saving EXIF failed. The folder was not moved."
    )
    assert dialog.summary_text.isHidden()
    assert isinstance(dialog.error_text, SummaryTextEdit)
    assert isinstance(dialog.details_text, SummaryTextEdit)
    assert dialog.error_text.toPlainText() == "EXIF save failed for 1 file(s)."
    assert dialog.details_text.toPlainText() == "a.jpg: boom"


def test_archive_dialog_exif_success_keeps_watcher_suspended_until_move(
    qapp,
    settings_store,  # noqa: ARG001
):
    watcher_control = _WatcherControlSpy()
    window = _FakeArchiveWindow()
    item = _item("/photos/root/a.jpg")
    item.db_metadata = {"title": "Title"}
    dialog = ArchiveDialog(
        window,
        root_folder="/photos/root",
        archive_path="/archive/root",
        items=[item],
        source_folders=["/photos/root"],
        watcher_control=watcher_control,
    )
    started: list[bool] = []
    dialog._start_move_stage = lambda: started.append(True)

    dialog.save_exif_checkbox.setChecked(True)
    dialog._start_archive()
    window.media_manager.write_all_completed.emit()

    assert watcher_control.suspend_calls == 1
    assert watcher_control.resume_calls == 0
    assert started == [True]


def test_archive_dialog_move_prepare_failure_after_exif_success_resumes_watcher(
    qapp,
    settings_store,  # noqa: ARG001
):
    watcher_control = _WatcherControlSpy()
    window = _FakeArchiveWindow()
    item = _item("/photos/root/a.jpg")
    item.db_metadata = {"title": "Title"}
    dialog = ArchiveDialog(
        window,
        root_folder="/photos/root",
        archive_path="/archive/root",
        items=[item],
        source_folders=["/photos/root"],
        watcher_control=watcher_control,
    )

    def _raise_prepare() -> None:
        raise RuntimeError("boom")

    window._prepare_workspace_for_archive_move = _raise_prepare

    dialog.save_exif_checkbox.setChecked(True)
    dialog._start_archive()
    window.media_manager.write_all_completed.emit()

    assert watcher_control.suspend_calls == 1
    assert watcher_control.resume_calls == 1
    assert dialog._finished is True
    assert isinstance(dialog.message_label, QLabel)
    assert dialog.message_label.isHidden() is False
    assert dialog.message_label.text() == "Archive could not start."
    assert dialog.summary_text.isHidden()
    assert isinstance(dialog.error_text, SummaryTextEdit)
    assert dialog.error_text.toPlainText() == "boom"


def test_archive_dialog_move_stage_uses_current_root_and_source_folders(
    qapp,
    settings_store,
    monkeypatch,  # noqa: ARG001
):
    window = _FakeArchiveWindow()
    dialog = ArchiveDialog(
        window,
        root_folder="/photos/root",
        archive_path="/archive/root",
        items=[],
        source_folders=["/photos/root", "/photos/root/xs20"],
    )

    captured: dict[str, object] = {}

    class _WorkerStub:
        def __init__(self, **kwargs) -> None:
            captured.update(kwargs)
            self.signals = type(
                "_Signals",
                (),
                {
                    "finished": type(
                        "_Finished", (), {"connect": lambda self, cb: None}
                    )()
                },
            )()

    class _FakePool:
        def __init__(self):
            self.started: list[object] = []

        def start(self, worker) -> None:
            self.started.append(worker)

    fake_pool = _FakePool()
    monkeypatch.setattr("piqopiqo.tools.archive.ArchiveMoveWorker", _WorkerStub)
    monkeypatch.setattr(
        "piqopiqo.tools.archive.QThreadPool",
        type(
            "_FakeThreadPool",
            (),
            {"globalInstance": staticmethod(lambda: fake_pool)},
        ),
    )

    dialog._start_move_stage()

    assert window.prepare_calls == 1
    assert captured == {
        "root_folder": "/photos/root",
        "archive_path": "/archive/root",
        "source_folders": ["/photos/root", "/photos/root/xs20"],
    }
    assert len(fake_pool.started) == 1


def test_archive_move_worker_cleans_only_loaded_source_folders(monkeypatch):
    thumb_calls: list[list[str]] = []
    metadata_calls: list[list[str]] = []
    moved: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "piqopiqo.tools.archive.shutil.move",
        lambda src, dst: moved.append((src, dst)) or dst,
    )
    monkeypatch.setattr(
        "piqopiqo.tools.archive.clear_thumb_cache_for_folders",
        lambda folders: thumb_calls.append(list(folders)),
    )
    monkeypatch.setattr(
        "piqopiqo.tools.archive.clear_metadata_cache_for_folders",
        lambda folders: metadata_calls.append(list(folders)),
    )
    worker = ArchiveMoveWorker(
        root_folder="/photos/root",
        archive_path="/archive/root",
        source_folders=["/photos/root", "/photos/root/xs20"],
    )
    results: list[ArchiveMoveResult] = []
    worker.signals.finished.connect(lambda result: results.append(result))

    worker.run()

    assert moved == [("/photos/root", "/archive/root")]
    assert metadata_calls == [["/photos/root", "/photos/root/xs20"]]
    assert thumb_calls == [["/photos/root", "/photos/root/xs20"]]
    assert results == [
        ArchiveMoveResult(success=True, archive_path="/archive/root", cleanup_error="")
    ]


def test_archive_dialog_move_failure_restores_workspace_when_source_still_exists(
    qapp,
    settings_store,  # noqa: ARG001
):
    window = _FakeArchiveWindow()
    dialog = ArchiveDialog(
        window,
        root_folder="/photos/root",
        archive_path="/archive/root",
        items=[],
        source_folders=[],
    )

    dialog._on_move_finished(
        ArchiveMoveResult(
            success=False,
            archive_path="/archive/root",
            move_error="boom",
            source_exists_after_failure=True,
        )
    )

    assert window.resume_calls == 1
    assert window.unload_calls == []
    assert dialog._finished is True
    assert isinstance(dialog.message_label, QLabel)
    assert dialog.message_label.isHidden() is False
    assert dialog.message_label.text() == "Archive failed. The folder was not moved."
    assert dialog.summary_text.isHidden()
    assert isinstance(dialog.error_text, SummaryTextEdit)
    assert dialog.error_text.toPlainText() == "boom"
    assert isinstance(dialog.details_text, SummaryTextEdit)
    assert dialog.details_text.toPlainText() == "boom"


def test_archive_dialog_success_does_not_override_folder_dialog_hint(
    qapp,
    settings_store,  # noqa: ARG001
):
    window = _FakeArchiveWindow()
    dialog = ArchiveDialog(
        window,
        root_folder="/photos/root",
        archive_path="/archive/root",
        items=[],
        source_folders=[],
    )

    dialog._on_move_finished(
        ArchiveMoveResult(
            success=True,
            archive_path="/archive/root",
            cleanup_error="",
        )
    )

    assert window.folder_dialog_hint_updates == []
    assert window.removed_recent_folders == ["/photos/root"]
    assert window.unload_calls == [True]


def test_unload_workspace_clears_current_folder_state(main_window, settings_store):
    get_state().set(StateKey.LAST_FOLDER, str(main_window.root_folder))
    main_window._last_visible_paths = [main_window.photo_model.all_photos[0].path]
    active_filter = FilterCriteria(search_text="missing")
    main_window._current_filter = main_window.photo_model.normalize_filter_criteria(
        active_filter
    )
    main_window.photo_model.set_filter(active_filter)

    main_window._unload_workspace(clear_last_folder=True)

    assert main_window.root_folder is None
    assert main_window.source_folders == []
    assert main_window._current_filter is None
    assert main_window.photo_model._filter is None
    assert main_window.photo_model.all_photos == []
    assert main_window.photo_model.source_folders == []
    assert main_window.filter_panel.folder_combo.isEnabled() is False
    assert main_window._items_by_path == {}
    assert main_window._last_visible_paths == []
    assert get_state_value(StateKey.LAST_FOLDER) == ""


def test_open_folder_after_unload_does_not_keep_stale_filter(
    main_window,
    tmp_path,
    monkeypatch,
):
    active_filter = FilterCriteria(search_text="missing")
    main_window._current_filter = main_window.photo_model.normalize_filter_criteria(
        active_filter
    )
    main_window.photo_model.set_filter(active_filter)
    assert main_window.photo_model.photos == []

    main_window._unload_workspace(clear_last_folder=True)

    new_root = tmp_path / "new-root"
    new_root.mkdir()
    new_image = new_root / "visible.jpg"
    new_image.write_bytes(b"jpg")

    monkeypatch.setattr(
        "piqopiqo.main_window.scan_folder",
        lambda folder: (
            [
                {
                    "path": str(new_image),
                    "name": new_image.name,
                    "state": 0,
                    "created": "2026-01-02 10:00:00",
                    "source_folder": str(new_root),
                }
            ],
            [str(new_root)],
        ),
    )

    main_window._clear_filters_before_folder_load()
    main_window._load_folder(str(new_root), reset_grid_to_top=True)

    assert [item.path for item in main_window.photo_model.photos] == [str(new_image)]

    main_window.filter_panel.clear_filter()
    if main_window._filter_apply_scheduled:
        main_window._apply_pending_filter_change()

    assert [item.path for item in main_window.photo_model.photos] == [str(new_image)]
