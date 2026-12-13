"""Metadata JSON format, database merge, and folder-level isolation."""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import sqlite3
from unittest.mock import Mock
import uuid

from PySide6.QtCore import QCoreApplication, QEvent, QThreadPool, QTimer
from PySide6.QtWidgets import QApplication, QDialog, QWidget
import pytest
from shiboken6 import isValid

from piqopiqo.cache_paths import set_cache_base_dir
from piqopiqo.metadata.db_fields import DBFields
from piqopiqo.metadata.exif_write import build_exif_tags
from piqopiqo.metadata.metadata_db import MetadataDBManager, MetadataDBUnavailableError
from piqopiqo.metadata.metadata_json import (
    METADATA_JSON_FILENAME,
    metadata_from_json,
    metadata_to_json,
    read_metadata_json,
    save_metadata_json,
)
from piqopiqo.model import ImageItem
from piqopiqo.panels.edit_panel import EditPanel
from piqopiqo.ssf.settings_state import init_qsettings_store
from piqopiqo.tools.metadata_json import (
    MetadataJsonDialog,
    MetadataJsonWorker,
    launch_metadata_json,
    prepare_metadata_json,
    snapshot_metadata_json,
)


@pytest.fixture
def qapp(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    core = QCoreApplication.instance()
    core.setOrganizationName("PiqoPiqoTests")
    core.setApplicationName(f"metadata-json-{uuid.uuid4().hex}")
    init_qsettings_store(dyn=True)
    yield app
    app.closeAllWindows()
    app.processEvents()


@pytest.fixture
def manager(qapp, tmp_path):
    set_cache_base_dir(tmp_path / "cache")
    manager = MetadataDBManager()
    yield manager
    manager.close_all()


def _item(manager, folder, name="same.jpg", **metadata):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(b"original image bytes")
    db = manager.get_db_for_image(str(path))
    db.save_metadata(str(path), metadata)
    return ImageItem(
        path=str(path),
        name=name,
        created="2025-01-01",
        source_folder=str(folder),
        db_metadata=db.get_metadata(str(path)),
    )


def _write(folder, data):
    (folder / METADATA_JSON_FILENAME).write_text(json.dumps(data), encoding="utf-8")


def _run(worker):
    results = []
    worker.signals.finished.connect(results.append)
    worker.run()
    assert len(results) == 1
    return results[0]


def test_format_round_trip_and_lens_exif_tags():
    metadata = {
        "time_taken": datetime(2026, 12, 12, 10, 20, 30),
        "title": "Rivière",
        "description": "Morning\nwalk",
        "label": "Red",
        "keywords": 'river, "Paris, France"',
        "latitude": 0.0,
        "longitude": -2.35,
        "manual_lens_make": "Example",
        "manual_lens_model": "12.5 mm",
        "manual_focal_length": "12,5",
        "manual_focal_length_35mm": "19",
    }
    exported = metadata_to_json(metadata)
    assert exported["datetime"] == "2026-12-12T10:20:30"
    assert exported["lat_lon"] == [0.0, -2.35]
    assert exported["keywords"] == ["river", "Paris, France"]
    restored = metadata_from_json(exported)
    assert restored == metadata
    before = build_exif_tags(metadata)
    after = build_exif_tags(restored)
    for key in (
        "lensmake",
        "lensmodel",
        "focallength",
        "LensInfo",
        "MinFocalLength",
        "MaxFocalLength",
        "FocalLengthIn35mmFormat",
    ):
        assert before[key] == after[key]


def test_unset_empty_and_partial_metadata():
    assert metadata_to_json({}) == {}
    assert (
        metadata_to_json({
            "time_taken": None,
            "title": None,
            "latitude": 1,
            "label": None,
        })
        == {}
    )
    assert metadata_to_json({
        "title": "",
        "description": "",
        "keywords": "",
        "manual_focal_length": "",
        "label": "",
    }) == {
        "title": "",
        "description": "",
        "keywords": [],
        "manual_focal_length": "",
        "label": "",
    }


def test_save_atomic_replacement_and_unicode(tmp_path, monkeypatch):
    _write(tmp_path, {"old.jpg": {"title": "old"}})
    original = (tmp_path / METADATA_JSON_FILENAME).read_bytes()
    monkeypatch.setattr(
        "piqopiqo.metadata.metadata_json.os.replace",
        Mock(side_effect=OSError("disk error")),
    )
    with pytest.raises(OSError):
        save_metadata_json(
            str(tmp_path), {"b.png": {}, "a.jpg": {"title": "Rivière"}}, indent=2
        )
    assert (tmp_path / METADATA_JSON_FILENAME).read_bytes() == original
    assert list(tmp_path.iterdir()) == [tmp_path / METADATA_JSON_FILENAME]
    monkeypatch.undo()
    save_metadata_json(
        str(tmp_path), {"b.png": {}, "a.jpg": {"title": "Rivière"}}, indent=2
    )
    text = (tmp_path / METADATA_JSON_FILENAME).read_text()
    assert "Rivière" in text
    assert list(json.loads(text)) == ["a.jpg", "b.png"]
    assert json.loads(text)["b.png"] == {}


@pytest.mark.parametrize(
    "record",
    [
        None,
        [],
        {"title": None},
        {"label": None},
        {"label": 1},
        {"keywords": "one"},
        {"keywords": [1]},
        {"datetime": "invalid"},
        {"datetime": "2026-12-12"},
        {"datetime": "2026-12-12T10:20:30+01:00"},
        {"lat_lon": [None, 2]},
        {"lat_lon": [True, 2]},
        {"lat_lon": [1]},
        {"lat_lon": [91, 0]},
        {"lat_lon": [0, float("nan")]},
        {"lat_lon": [0, float("inf")]},
    ],
)
def test_invalid_records_are_rejected(record):
    with pytest.raises(ValueError):
        metadata_from_json(record)


@pytest.mark.parametrize(
    "name", ["../outside.jpg", "/outside.jpg", "a/b.jpg", "..", "a\\b.jpg", "bad\0.jpg"]
)
def test_names_cannot_escape_folder(tmp_path, name):
    _write(tmp_path, {name: {}})
    with pytest.raises(ValueError, match="filename"):
        read_metadata_json(str(tmp_path), {})


def test_duplicate_json_keys_are_rejected(tmp_path):
    (tmp_path / METADATA_JSON_FILENAME).write_text('{"a.jpg": {}, "a.jpg": {}}')
    with pytest.raises(ValueError, match="Duplicate"):
        read_metadata_json(str(tmp_path), {"a.jpg": {}})


@pytest.mark.parametrize("imported_label", ["Blue", ""])
def test_folder_scope_and_import_merge(manager, tmp_path, imported_label):
    root = tmp_path / "photos"
    first = _item(
        manager, root, title="Original", description="Keep", label="Red", orientation=6
    )
    second = _item(
        manager, root / "nested", name="same.PNG", title="Second", label="Green"
    )
    outside = _item(manager, tmp_path / "other", title="Outside")
    first.is_selected = True
    folders = snapshot_metadata_json([first, second, outside], str(root))
    assert set(folders) == {str(root), str(root / "nested")}
    saved = _run(MetadataJsonWorker(folders=folders, load=False))
    assert saved.folders_saved == 2
    assert saved.errors == []
    assert json.loads((root / METADATA_JSON_FILENAME).read_text())[first.name] == {
        "title": "Original",
        "description": "Keep",
        "label": "Red",
    }
    _write(
        root,
        {
            first.name: {
                "title": "Imported",
                "keywords": ["Paris, France"],
                "label": imported_label,
                "orientation": 1,
                "manual_focal_length": "12,5",
            },
            "gone.jpg": {},
        },
    )
    _write(root / "nested", {second.name: {"description": "New"}})
    loaded = _run(MetadataJsonWorker(folders=folders, load=True, db_manager=manager))
    assert loaded.folders_loaded == 2
    assert loaded.unmatched == 1
    assert loaded.errors == []
    first_metadata = manager.get_db_for_image(first.path).get_metadata(first.path)
    assert first_metadata["title"] == "Imported"
    assert first_metadata["description"] == "Keep"
    assert first_metadata["label"] == imported_label
    assert first_metadata["orientation"] == 6
    assert first_metadata["manual_focal_length"] == "12,5"
    assert first_metadata["keywords"] == '"Paris, France"'
    assert loaded.updates[first.path] == first_metadata
    assert "label" in loaded.changed_fields
    assert (
        manager.get_db_for_image(second.path).get_metadata(second.path)["label"]
        == "Green"
    )
    assert (
        manager.get_db_for_image(second.path).get_metadata(second.path)["title"]
        == "Second"
    )
    for item in (first, second, outside):
        assert Path(item.path).read_bytes() == b"original image bytes"


@pytest.mark.parametrize(
    "bad",
    ["malformed", {"same.jpg": {"title": "Would change"}, "bad.jpg": {"title": 2}}],
)
def test_invalid_folder_is_unchanged_while_other_folders_load(manager, tmp_path, bad):
    root = tmp_path / "photos"
    first = _item(manager, root, title="Original")
    second = _item(manager, root / "good", title="Second")
    third = _item(manager, root / "missing")
    if bad == "malformed":
        (root / METADATA_JSON_FILENAME).write_text("{")
    else:
        _write(root, bad)
    _write(root / "good", {second.name: {"title": "Imported"}})
    result = _run(
        MetadataJsonWorker(
            folders=snapshot_metadata_json([first, second, third], str(root)),
            load=True,
            db_manager=manager,
        )
    )
    assert len(result.errors) == 1
    assert str(root) in result.errors[0]
    assert result.folders_loaded == 1
    assert result.missing == 1
    assert (
        manager.get_db_for_image(first.path).get_metadata(first.path)["title"]
        == "Original"
    )
    assert (
        manager.get_db_for_image(second.path).get_metadata(second.path)["title"]
        == "Imported"
    )


def test_folder_database_transaction_rolls_back(manager, tmp_path):
    first = _item(manager, tmp_path / "photos", name="a.jpg", title="A")
    second = _item(manager, tmp_path / "photos", name="b.jpg", title="B")
    db = manager.get_db_for_image(first.path)
    with sqlite3.connect(db.db_path) as connection:
        connection.execute(
            "CREATE TRIGGER reject_b BEFORE UPDATE ON photo_metadata "
            "WHEN NEW.file_name = 'b.jpg' "
            "BEGIN SELECT RAISE(FAIL, 'test failure'); END"
        )
    with pytest.raises(MetadataDBUnavailableError):
        db.update_metadata_fields({
            first.path: {"title": "new A"},
            second.path: {"title": "new B"},
        })
    assert db.get_metadata(first.path)["title"] == "A"
    assert db.get_metadata(second.path)["title"] == "B"


def test_sparse_import_does_not_create_manual_lens_columns(manager, tmp_path):
    item = _item(manager, tmp_path / "photos", title="Original")
    db = manager.get_db_for_image(item.path)
    db.update_metadata_fields({item.path: {"title": "Imported"}})
    with sqlite3.connect(db.db_path) as connection:
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(photo_metadata)")
        }
    assert not columns.intersection(DBFields.MANUAL_LENS_FIELDS)


def test_cancel_before_work_changes_nothing(manager, tmp_path):
    item = _item(manager, tmp_path / "photos")
    worker = MetadataJsonWorker(
        folders=snapshot_metadata_json([item], str(tmp_path)), load=False
    )
    worker.request_cancel()
    result = _run(worker)
    assert result.cancelled
    assert result.folders_saved == 0
    assert not (Path(item.path).parent / METADATA_JSON_FILENAME).exists()


class _Window(QWidget):
    def __init__(self, manager, root, items):
        super().__init__()
        self.root_folder = str(root)
        self.photo_model = Mock(all_photos=items)
        self.db_manager = manager
        self.media_manager = Mock()
        self.media_manager.editable_metadata_is_ready.return_value = True
        self.edit_panel = None
        self._background_db_save_pool = QThreadPool(self)
        self._db_recovery_pending_metadata_saves = {}
        self.sync_model_after_metadata_update = Mock()


def test_dialog_confirmation_refresh_and_results(manager, tmp_path, qapp):
    item = _item(manager, tmp_path / "photos", title="Original", label="Red")
    _write(tmp_path / "photos", {item.name: {"title": "Imported", "label": "Blue"}})
    window = _Window(manager, tmp_path / "photos", [item])
    dialog = MetadataJsonDialog(window, load=True)
    dialog.show()
    qapp.processEvents()
    assert "overwrite" in dialog.confirm_label.text()
    assert "omitted" in dialog.confirm_label.text()
    assert dialog.button("cancel").x() < dialog.button("start").x()
    dialog._start()
    # Pump the UI to consume the worker's queued completion.
    from PySide6.QtTest import QTest

    for _ in range(500):
        qapp.processEvents()
        if dialog.current_screen_id == "result":
            break
        QTest.qWait(10)
    assert dialog.current_screen_id == "result"
    assert item.db_metadata["title"] == "Imported"
    assert item.db_metadata["label"] == "Blue"
    window.sync_model_after_metadata_update.assert_called_once_with(
        {"title", "label"}, source="metadata_json"
    )
    assert dialog.progress_row.isHidden()
    assert dialog.progress_bar.isHidden()
    assert "Photos updated: 1" in dialog.summary_text.toPlainText()
    dialog.close()


def test_launch_disposes_modal_dialog(manager, tmp_path, qapp, monkeypatch):
    window = _Window(manager, tmp_path, [])
    dialogs = []

    def dismiss(dialog):
        dialogs.append(dialog)
        QTimer.singleShot(0, dialog.reject)
        return QDialog.exec(dialog)

    monkeypatch.setattr(MetadataJsonDialog, "exec", dismiss)
    launch_metadata_json(window, load=False)
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert not isValid(dialogs[0])


def test_pending_keywords_are_saved_before_json_snapshot(manager, tmp_path, qapp):
    item = _item(manager, tmp_path / "photos", keywords="old")
    window = _Window(manager, tmp_path / "photos", [item])
    window.edit_panel = EditPanel(manager, window)
    window.edit_panel.update_for_selection([item])
    window.edit_panel.keywords_edit.setPlainText("old, new, ")
    assert prepare_metadata_json(window, [item], window)
    assert (
        manager.get_db_for_image(item.path).get_metadata(item.path)["keywords"]
        == "old, new"
    )
    assert (
        snapshot_metadata_json([item], window.root_folder)[window.root_folder][
            item.name
        ]["keywords"]
        == "old, new"
    )


def test_completed_empty_photo_exports_and_imports_without_existing_row(
    manager, tmp_path
):
    root = tmp_path / "photos"
    root.mkdir()
    path = root / "empty.PNG"
    path.write_bytes(b"original image bytes")
    item = ImageItem(
        path=str(path), name=path.name, created="2025-01-01", source_folder=str(root)
    )
    window = _Window(manager, root, [item])
    assert manager.get_db_for_image(item.path).get_metadata(item.path) is None
    assert prepare_metadata_json(window, [item], window)
    folders = snapshot_metadata_json([item], str(root))
    saved = _run(MetadataJsonWorker(folders=folders, load=False))
    assert saved.errors == []
    assert json.loads((root / METADATA_JSON_FILENAME).read_text()) == {path.name: {}}
    _write(
        root,
        {
            path.name: {
                "title": "Imported",
                "datetime": "2026-12-12T10:20:30",
                "lat_lon": [0, 0],
            }
        },
    )
    loaded = _run(MetadataJsonWorker(folders=folders, load=True, db_manager=manager))
    assert loaded.errors == []
    metadata = manager.get_db_for_image(item.path).get_metadata(item.path)
    assert metadata["title"] == "Imported"
    assert metadata["time_taken"] == datetime(2026, 12, 12, 10, 20, 30)
    assert metadata["latitude"] == metadata["longitude"] == 0.0
    assert path.read_bytes() == b"original image bytes"


def test_metadata_readiness_blocks_in_flight_work(manager, tmp_path, monkeypatch):
    item = _item(manager, tmp_path / "photos", title="Original")
    window = _Window(manager, tmp_path / "photos", [item])
    window.media_manager.editable_metadata_is_ready.return_value = False
    warning = Mock()
    monkeypatch.setattr("piqopiqo.tools.metadata_json.QMessageBox.warning", warning)
    assert not prepare_metadata_json(window, [item], window)
    warning.assert_called_once()
    assert "still loading" in warning.call_args.args[2]
