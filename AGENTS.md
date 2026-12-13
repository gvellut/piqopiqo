# PiqoPiqo

Photo viewer / metadata viewer + editor built with Python 3 and PySide6 (Qt).

It is similar in focus to Adobe Bridge (grid view, fullscreen, shortcuts) but tailored to a custom workflow (and with a limited set of views : only photo grid + fullscreen).

## Running the Application

For testing that all the imports work and that the app initializes correctly. As well as testing that the changes are correct, using PyQtAuto if explicitly told by the user (use PIQO_INITIAL_RESOLUTION and PIQO_NUM_COLUMNS for setting suitable values)

```bash
# Run with a folder path
uv run piqopiqo /path/to/images

# Run without arguments (opens last folder)
uv run piqopiqo

# Run with environment variable overrides
PIQO_NUM_COLUMNS=10 uv run piqopiqo /path/to/images
```

## Development

The tool uses `uv` for package management and `ruff` for formatting and linint.

!!!!!!! After an edit of the Python code, ALWAYS run linting and formatting as the final step of your work. Fix the issues that come up. !!!!!!!

```bash
# Run linting and formatting. Always use --fix.
ruff check --fix
ruff format src tests
```

### System dependencies

- `exiftool` is installed on the system

### Considerations

Do not use async.

Never use dataclasses. Use attrs and @define, including frozen=True if relevant.

Do not use .. for relative imports (in parent folder). Use the fully qualified name in that case (piqopiqo.). You can use a relative with single . if in the same folder or below.

Do not use PyqtAuto and do not suggest its use.

Do not use too much abstraction: This software is not a library. Also do not try to maintain compatibility in the code (it is not a library).

For new arbitrary values, add them to the internal Runtime Setting structure, so can be easily seen and changed.

## Update of AGENTS.md

After completing a feature, update this file AGENTS.md with the updated project structure. Also add considerations for reference for future work.

## Do not read any file in .prompts folder or subfolder / Completely ignore those files

Do not read any file from the .prompts folder or any subfolder. Do not mention or remark on changes to them or ask the user about any file or changes in those. Completely ignore those files, even after git status. Never deviate from those rules.

## English

Always reply in English even if the request is in French.

## Dialogs

When creating dialogs : do not just center the labels and the fields and leave the sides empty. Maximise the use of space : The labels must be aligned to the left, the fields must take the reamining space and aligned on the left. Just add some space between the labels and the fields to make that happen. Adjust the size of the dialogs so they take minimun space in height (so if components are removed or added depending on the screens, make the dialog smaller or bigger: do not just remove the components). See the existing dialogs in tools module.

When using the OK Cancel buttons : Always put the OK on the right (or other positive action) and the Cancel on the left.

## Tests

When doing refactoring, it is possible the code was changed by the user: config values changed, enum members changed. And the test was not updated. Then ascertain with the user that the change is intended. !!!! IN THAT CASE, DO NOT CHANGE THE CODE TO MAKE THE TESTS PASS !!!!! Especially, when the user requests a change that has nothing to do with the test, it is of paramount importance that you ascertain the intention of the change.


## Project Structure

```
src/piqopiqo/
├── __main__.py      # Entry point, CLI with click, Qt app setup
├── cache_paths.py   # Cache path helpers (thumb/db dirs) + source-folder metadata key - no Qt imports
├── color_management.py # Shared image/screen color-space extraction + conversion helpers
├── config.py        # Reference-only legacy config (kept for migration checks)
├── folder_scan.py   # Folder scan (initial image list)
├── folder_watcher.py # watchfiles-based folder watcher (auto add/remove/modify)
├── main_window.py   # Main application window with initial grid keyboard focus
├── ssf
    ├── settings_state.py # QSettings-backed state + settings registries/accessors
├── photo_model.py   # PhotoListModel: accent/ligature-insensitive text filtering, sorting, selection, add/remove photos
├── qgis_remote_control.py # QGIS socket commands, coded failures, frozen result payloads and missing-layer GPS fallback
├── shortcuts.py     # Keyboard shortcut utilities + view and tool shortcut registries
├── storage.py       # Qt-free storage write probes + full-volume fault payloads/classification
├── model.py         # Data models (ImageItem, FilterCriteria, StatusLabel, ExifField)
├── external_apps.py # Finder photo selection by folder, external viewer/editor launch
├── utils.py         # Logging setup and utilities
├── label_utils.py   # Status label colors + base-label digits and 0/No Label parsing/validation
├── orientation.py   # EXIF orientation handling and rotation utilities
├── background/        # Background data loaded
│   ├── media_man.py    # Unified multiprocessing manager + editable-read readiness including empty photos
│   ├── media_worker.py # Worker entrypoints (no Qt imports)
├── metadata/        # Metadata sqllite database layer
│   ├── metadata_db.py   # SQLite metadata, source-folder identity and transactional sparse JSON imports
│   ├── metadata_json.py # pq2meta.json format, validation, keyword/label/lens conversion and atomic snapshots
│   ├── db_fields.py     # Database field definitions and EXIF mappings
│   ├── exif_write.py    # Shared DB->EXIF tag builder, including synchronized manual lens ranges
│   └── save_workers.py  # Background worker to save metadata
├── dialogs/         # Standalone dialogs not tied to a specific feature
│   ├── modal.py # managed_modal_dialog scopes result consumption before deferred main-thread deletion
│   ├── error_list_dialog.py # Dialog showing loading errors (thumb/EXIF)
│   ├── storage_full_dialog.py # Shared cache-full Retry/Exit dialog
│   └── unsaved_changes_dialog.py # Shared dirty-input dismissal confirmation
├── components/      # Reusable UI components
│   ├── ellided_label.py     # Truncated label with ellipsis
│   ├── scrollable_strip.py  # Horizontal scrollable strip base class
│   ├── summary_text_edit.py # Shared tool results/details with optional per-line formatting and scrollbar height allowance
│   └── status_bar.py        # Loading status bar with progress and error button
├── fullscreen/      # Fullscreen image viewing
│   ├── overlay.py   # Fullscreen overlay + focus-only activation clicks, mouse/keyboard pan, shared Eject/Flush loop removal, dynamic rank and label swatch border
│   ├── pan.py       # Pan logic for zoomed images
│   └── zoom.py      # Absolute pixel zoom states + per-image fit-relative multipliers
├── grid/            # Photo grid display
│   ├── photo_cell.py    # Single photo cell widget (left/right click, configurable label swatch border)
│   ├── photo_grid.py    # Grid of photo thumbnails with context menu and visible-edge arrow selection
│   └── context_menu.py  # Right-click context menu and file operations (duplicate, trash, external apps)
├── panels/          # Side panels and tightly coupled editing dialogs
│   ├── edit_panel.py      # Editable metadata panel + title/keyword shortcuts and map-launch grid focus handoff
│   ├── edit_widgets.py    # Field editors; Keywords preserves pending edits during temporary focus loss
│   ├── exif_panel.py      # Read-only EXIF display
│   ├── filter_panel.py    # Filtering UI; folder refresh preserves paths; base labels replace only label filters
    └── keyword
        |-- keyword_tree.py    #Hierarchical keyword model
│       └── keyword_tree_dialog.py # Hierarchical keyword selection dialog with node-specific edits
├── settings_panel/  # Autogenerated Settings dialog (schema + editors + custom panels)
│   ├── dialog.py # Shared row spacing with an extra gap before Base labels
│   ├── schema.py
│   ├── editors.py # Shared editors + compact Base labels input, 0/No Label hint and live draft-label validation
│   ├── map_links_editor.py # HTTP template and QGIS layer mapping editors with a shared list dialog
│   ├── manual_lenses_editor.py
│   ├── status_labels_editor.py # Complete draft rows for validation/change tracking + compact centered Add Label button
│   └── shortcuts_editor.py # Sectioned shortcut editor, including grid metadata editing and Tool Shortcuts
|-- tools
    ├── archive.py       # Folder archive workflow, independent remembered EXIF/Metadata JSON exports before moving
    ├── clean_cache.py   # Read-only cache discovery, grouped folder selection and confirmed cache-only deletion with progress/counts
    ├── copy_sd.py       # Copy-from-SD workflow (dialogs, scan/copy/eject workers, plain eject status labels)
    ├── manual_lens.py   # Dialog + launcher for applying manual lens presets to selected/visible photos
    ├── save_exif.py    # Dialog + launcher for saving metadata to EXIF
    ├── metadata_json.py # Folder-wide save/load menus, metadata readiness, worker, confirmation/progress/results
    ├── flickr_utils.py  # Shared Flickr auth, token, paging, retry, ID and tag helpers
    ├── edit_tools/      # Database-only editing tools
    │   ├── service.py        # Shared title/keyword replacement rules
    │   └── find_replace.py   # Edit > Find & Replace workflow (selection, else visible)
    ├── flickr_tools/    # Flickr menu tools
    │   ├── album_order.py # Shared modal-date ordering and album-order backup helpers
    │   ├── auth_flow.py      # Shared token-validation/browser-login dialog flow
    │   ├── find_replace.py   # Remote Flickr title/tag replacement workflow
    │   ├── reorder.py        # Modal-photo-date album reorder + retained backups + fixed two-line progress
    │   └── upload/           # Flickr upload workflow (filtered scope + optional early-stop new-album insertion)
    │       ├── constants.py, service.py, albums.py
    │       ├── workers.py, media_worker.py, manager.py
    │       └── dialogs.py
    ├── gpx2exif/        # GPX/OCR time-shift workflows (DB updates + KML, no EXIF write by default)
    │   ├── constants.py      # GPX workflow constants (TIME_SHIFT/GPX_PATH keys, labels, defaults)
    │   ├── time_shift.py     # Time-shift parsing/formatting/validation
    │   ├── time_shift_memory.py # Time-shift fallback resolution + LRU cache helpers
    │   ├── gpx_processing.py # GPX loading, interpolation and KML generation helpers
    │   ├── ocr_time_shift.py # GCP Vision OCR time extraction and shift computation
    │   ├── service.py        # Apply GPX service + folder-scoped rollback semantics
    │   ├── workers.py        # QRunnable worker wrappers for background execution
    │   ├── actions.py        # GPX feature callbacks (apply GPX, extract time shift, time shift persistence)
    │   └── dialogs.py        # GPX dialogs (extract confirm/progress, apply GPX input/progress, plain no-match/failure labels)
└── platform/        # Platform-specific code
    └── macos.py     # macOS utilities (resolution, move_to_trash)

tests/
├── test_metadata_json.py # JSON round trips, label restoration, sparse merges, folder isolation, atomic writes/transactions and UI lifecycle
├── test_settings_panel_dialog.py # Settings save modes, label validation (including empty new rows), persistence and layout
├── test_clean_cache.py # Source-path/legacy discovery, missing/Favorite grouping, deletion boundaries/counts and modal progress lifecycle
├── test_photo_model_sync.py # Metadata refresh, accent/ligature-insensitive search, filter normalization and path updates
├── test_external_apps.py # Finder reveal sends one selection per photo folder
├── test_modal_dialog_lifecycle.py # Worker-GC dialog destruction regression and reusable storage Retry ownership
├── test_modal_worker_callbacks.py # Late callbacks after GPX/Flickr/SD dialog disposal and queued task disconnection
├── test_exif_write.py # Manual lens tags + real ExifTool round trips for Save EXIF/Flickr, with/without Fujifilm MakerNotes
├── test_fullscreen_info_panel.py # Fullscreen loop rank, info panel layout, zoom overlay lifecycle
├── test_fullscreen_navigation_zoom.py # Absolute zoom, Retina, navigation, focus-only activation clicks, keyboard pan and shared mouse limits
├── test_main_window_fullscreen_sync.py # Live grid/fullscreen selection, Eject/Flush filtering, navigation and shortcut dispatch
├── test_unsaved_changes_dialog.py # Shared dirty-dialog dismissal behavior
├── test_edit_panel.py # Edit panel UI behavior, including Keywords focus/paste preservation and save normalization
├── test_qgis_remote_control.py # Layer resolution, coded errors, missing-layer recovery, select/move/raise ordering and result/log payloads
├── test_exif_panel.py # EXIF panel formatting, 35 mm focal length fallback, and pending selection summary
├── test_photo_grid_shortcuts.py # Grid shortcuts, text-input guards and empty-selection arrow navigation
├── test_main_window_sidebar_shortcuts.py # Startup/map-return arrow-key delivery, sidebar focus and metadata editing shortcuts
├── test_photo_grid_selection_refresh.py # Visible-only grid selection highlight refresh path
├── test_filter_panel_shortcuts.py # Folder-filter preservation/fallback, base-label replacement (including 0/No Label), idempotence and filter shortcuts
├── test_main_window_watcher_adds.py # Watcher updates, Edit/Duplicate folder-filter preservation and missing-folder fallback
├── test_main_window_label_undo.py # Label undo/redo history and selection after filtering
├── test_flickr_upload_timeouts.py # Flickr API timeout-class and worker-payload coverage
├── test_flickr_upload_reorder.py # New-album early-stop insertion, configurable cutoff, exhaustion and backup behavior
├── test_flickr_upload_dialogs.py # Flickr upload dialogs, single-line album progress and content-sized phase transitions
└── test_metadata_save_workers.py # QThreadPool drain helper shutdown semantics
```

## Key Features

- **Grid view**: Thumbnails with configurable columns, lazy loading
- **Grid arrows without selection**: Enter the current viewport from outside: Up selects the bottom row's horizontal center, Down the top row's horizontal center, Left the rightmost column's vertical center, and Right the leftmost column's vertical center. Select exactly one photo; even dimensions bias left/top. Ignore empty rows/columns and clamp to a real photo when the last row is incomplete; the viewport does not scroll. Subsequent arrows navigate normally.
- **Fullscreen**: Full resolution with zoom/pan, keyboard navigation. The fullscreen view can be started with a single image selected (then it can go on a user-controlled loop through the complete image list) OR it is started with a list of selected images (then it can go on a loop though those images).
- **Fullscreen refocus click**: Clicking the inactive fullscreen window only restores focus, preserving zoom and pan through the click/drag release. Subsequent clicks work normally; returning via Cmd+Tab leaves the next click enabled. Grid click behavior is unchanged.
- **Fullscreen keyboard pan**: `Cmd+Arrow` pans by 10% of the viewport width/height; `Cmd+Shift+Arrow` pans by 25%, only when zoomed beyond base view and with the same boundaries as mouse dragging. Arrows reveal more of the image in their direction by default; internal settings configure both percentages and reversed direction.
- **EXIF panel**: Read-only EXIF data display (uses pyexiftool)
- **Edit panel**: Editable metadata (title, description, keywords, coordinates, time taken)
- **Grid metadata shortcuts**: `Cmd+L` focuses Title and selects all text; `Cmd+K` focuses Keywords with the caret at the end and no selection. Repeating the shortcut while its editor is focused preserves the current edit, cursor, and selection. Configure both under Settings > Shortcuts > Grid Shortcuts.
- **Filter panel**: Fields to use for filtering the images displayed on the photo grid
- **Filter base labels**: Grid shortcut `Meta+\` (physical Control+backslash on macOS), configurable under Settings > Shortcuts > Filter Shortcuts. Replaces label filters with Settings > Labels > Base labels, includes No Label when `0` is present, and preserves folder/text filters. Repeating it is a no-op when those choices are already active.
- **Text search**: Title/keyword substring matching ignores capitalization, accents and cedillas, and treats `œ`/`oe` and `æ`/`ae` as equivalent in both directions. Search input and stored metadata retain their original text.
- **Thumbnail caching**: Multiprocessing pipeline, cached to disk
- **Status labels**: Configurable colored labels for photo workflow
- **Sorting**: View menu with sort by Time Taken, File Name, File Name by Folder
- **Context menu**: Right-click on photos for Reveal in Finder, View/Edit in external app, Regenerate Thumbnail, Duplicate, Move to Trash
- **Auto-refresh**: Folder changes (add/remove/modify) handled automatically via watchfiles
- **Image rotation**: Image menu with Rotate Left/Right (Ctrl+[/]) to rotate photos
- **Save EXIF**: Tools menu to write DB metadata back to image files using exiftool
- **Metadata JSON**: Tools > Save Metadata JSON and Load Metadata JSON process all supported photos in the loaded root and descendant folders, independently of selection/filters. Each folder has its own `pq2meta.json` keyed by filenames. Archive offers a separate remembered Save Metadata JSON checkbox and completes requested exports before moving.
- **Set Lens Info**: Tools menu workflow to apply a configured lens preset to selected photos (or all visible photos when nothing is selected)
- **Regenerate EXIF**: Tools/context menu to re-read EXIF into the Metadata DB
- **External apps**: Open photos in external viewer/editor (configurable via PIQO_EXTERNAL_VIEWER/EDITOR)
- **Reveal in Finder**: Context menu to show selected files in the system file manager
- **Clear All Data**: File menu action to wipe cached thumbnails + DB and reload from scratch
- **Clean cache**: Tools menu action directly below Archive scans all image-folder caches. Missing source folders are checked and bold at the top, then existing folders outside Favorite are checked; each group is alphabetical. Existing folders at or below Favorite are initially hidden; Include ignored appends them unchecked, red, and relative to Favorite. Paths elide on the left and tooltips show full image-folder paths. A second confirmation precedes fixed-height background deletion and a summary of cleaned image folders, deleted files and remaining image-cache directories.
- **Settings panel**: Descriptor-driven, tabbed settings UI with Save/Cancel or autosave mode
- **External app paths**: External Viewer/Editor settings use app paths (e.g. `/Applications/Preview.app`) with Browse support
- **Extract GPS Time shift**: Grid context menu action runs GCP Vision OCR in background for the clicked photo folder and persists computed shift
- **Apply GPX**: Tools workflow edits per-folder time shifts, applies fallback from remembered state, then processes all loaded source folders to generate KML and optionally update DB `time_taken` + coordinates (no EXIF writes by default)
- **Find & Replace**: Edit menu workflow updates SQLite title/keywords for selected photos, or all visible photos with an explicit warning when selection is empty; it never reads or writes EXIF
- **Flickr menu**: Contains Upload to Flickr, album reordering by modal photo-taken date, and remote title/tag Find & Replace with shared login/token handling
- **Upload to Flickr**: Flickr menu workflow uploads only currently visible (filtered) photos in current sort order, with login/token validation, album preflight input (title/ID/URL), temp EXIF write, upload-date reset, make-public, optional album add/create, and optional ordering of newly created albums
- **Fullscreen filter sync**: Optional `FILTER_IN_FULLSCREEN` setting immediately updates fullscreen loop membership after label shortcut changes without leaving fullscreen
- **Flush loop**: Fullscreen-only configurable shortcut (`Shift+\` by default) removes active loop photos that fail the current grid filters, independently of `FILTER_IN_FULLSCREEN`. It keeps a matching current photo, otherwise advances to the next survivor or falls backward; an empty loop exits with Eject's grid-selection fallback.
- **Full-storage recovery**: Cache/SQLite/thumbnail and Copy-from-SD writes report a clear Retry/Exit flow; cache work resumes manually after a successful write probe

## PhotoListModel Architecture

The `photo_model.py` module contains `PhotoListModel`, a QObject that manages:
- All photos (`all_photos`) and filtered/sorted view (`photos`)
- Filtering via `set_filter(FilterCriteria)`
- Sorting via `set_sort_order(SortOrder)` - TIME_TAKEN, FILE_NAME, FILE_NAME_BY_FOLDER
- Selection management
- Photo addition/removal (list updates + cleanup on removal)
- Signals: `photos_changed`, `photo_added`, `photo_removed`, `selection_changed`

MainWindow uses properties `images_data` and `_all_images_data` that delegate to the model for backward compatibility.

## Configuration

State and settings are managed in `settings_state.py` using `QSettings` (native format), with env var overrides via `PIQO_` prefix.

- `StateKey` values are persisted under `AppState/...`
- `UserSettingKey` values are persisted under `Settings/<lowerCamelKey>`
- `RuntimeSettingKey` values are memory-only (not written to QSettings)
- Resolution priority is: env var > persisted value (user settings only) > default
- `UserSettingKey.FILTER_IN_FULLSCREEN` (default `False`) controls whether fullscreen immediately drops label-filtered-out images from the navigation loop after label shortcut changes
- `UserSettingKey.BASE_LABELS` (default empty string) stores status-label numbers as individual digits, optionally separated by whitespace (`123`, `0 1 2 3`, or mixed spacing). `0` means No Label and can be used alone or alongside numbered labels; the field has a visible `0 = No Label` hint beside it. Duplicates are ignored. Empty means no label restriction when recalled. Invalid characters and undefined nonzero numbers prevent saving; removing labels revalidates this field against the draft list without blocking the removal itself.
- `UserSettingKey.ON_FULLSCREEN_EXIT_SELECTION_MODE` (default : `KEEP_SELECTION`) controls whether exiting from fullscreen keeps all the images selected or just the last, if the fullscreen naviagation was started with multiple selected images (instead of a single image and a loop through all the current image list).
- `UserSettingKey.FORCE_SRGB` (default `False`) skips image-profile extraction and tags fullscreen/grid images as sRGB before optional screen conversion.
- `UserSettingKey.SCREEN_COLOR_PROFILE` (default `FROM_MAIN_SCREEN`) controls the display conversion target (`From main screen`, `sRGB`, `Display P3`, `Bt2020`, `No conversion`) used by fullscreen and color-managed thumbnails.
- `UserSettingKey.SHOW_DESCRIPTION_FIELD` (default `True`) controls whether the Description editor row is shown in the Metadata panel (`EditPanel`); hiding it is UI-only and does not change DB/EXIF behavior.
- `UserSettingKey.QGIS_REMOTE_CONTROL` stores the optional QGIS Map action, its socket name (`qgis-remote-control` by default), and workspace-relative folder mappings to exact layer labels or zero-based indexes. The checkbox enables the socket, Zoom, and **Edit mappings…** controls. HTTP templates keep their own setting.
- `RuntimeSettingKey.QGIS_REMOTE_CONTROL_TIMEOUT_MS` (default `5000`) limits the full QGIS socket exchange. Override it with `PIQO_QGIS_REMOTE_CONTROL_TIMEOUT_MS`.
- `UserSettingKey.QGIS_REMOTE_CONTROL_ZOOM` (default `17`) sets the Web Mercator zoom level for QGIS Map moves. Edit it on the QGIS Remote Control row in Settings. The `PIQO_QGIS_REMOTE_CONTROL_ZOOM` environment variable takes precedence over the saved value.
- `UserSettingKey.MANUAL_LENSES` (default `[]`) stores lens presets used by `Tools > Set Lens Info ...`.
- `StateKey.FLICKR_REORDER_SAVE_EXISTING_ORDER` (default `True`) remembers whether Flickr album reorder saves the current order first.
- `StateKey.ARCHIVE_SAVE_METADATA_JSON` (default `False`) remembers Archive's independent Metadata JSON export checkbox.
- `RuntimeSettingKey.METADATA_JSON_DIALOG_WIDTH` (default `560`) and `METADATA_JSON_INDENT` (default `2`) control Metadata JSON dialog width and JSON indentation, with `PIQO_` environment overrides.
- `UserSettingKey.FLICKR_UPLOAD_REORDER_NEW_ALBUMS` (default `False`) adds a final album-ordering stage only after photos are added to a newly created Flickr album.
- `RuntimeSettingKey.FLICKR_UPLOAD_REORDER_NEW_ALBUMS_LIMIT` (default `50`) caps the leading Flickr album window whose photo-taken dates may be examined for that stage, including the new album; fetching stops at the first strictly older album.
- `RuntimeSettingKey.FLICKR_REORDER_BACKUP_LIMIT` (default `3`) controls how many timestamped album-order JSON backups are retained.
- `RuntimeSettingKey.FLICKR_REORDER_FROM_ALBUM_REQUIRED` (default `True`) requires a Flickr album ID/URL boundary; when disabled, an empty boundary reorders the complete album list.
- `RuntimeSettingKey.FLICKR_API_QUICK_TIMEOUT_S` (default `5.0`) is the per-attempt timeout for OAuth/token operations and ordinary Flickr reads/metadata updates.
- `RuntimeSettingKey.FLICKR_API_HEAVY_TIMEOUT_S` (default `30.0`) is the per-attempt timeout for image upload/replace, upload album-photo listing, album creation, and `photosets.editPhotos`.
- `RuntimeSettingKey.FLICKR_API_VERY_LONG_TIMEOUT_S` (default `120.0`) is the per-attempt timeout for bulk `photosets.orderSets` and `photosets.reorderPhotos` operations.
- `RuntimeSettingKey.DIALOG_DISCARD_CONFIRMATION_MODE` (default `ESC_ONLY`) controls whether dirty input dialogs confirm only on Escape or on every dismissal (`EVERY_DISMISSAL`).
- `RuntimeSettingKey.KEYBOARD_PAN_PERCENT` (default `10.0`) and `KEYBOARD_PAN_FAST_PERCENT` (default `25.0`) set fullscreen keyboard pan distances as percentages of the viewport width or height. `KEYBOARD_PAN_DIRECTION` defaults to `KeyboardPanDirection.VIEW_DIRECTION` (Right reveals farther right); `REVERSED` moves the image itself in the arrow's direction. These settings are internal and memory-only, with `PIQO_` environment overrides.
- `RuntimeSettingKey.INFO_PANEL_RANK_FONT_SIZE` (default `18`) sets the fullscreen info panel rank font size in points; override with `PIQO_INFO_PANEL_RANK_FONT_SIZE`.
- `RuntimeSettingKey.FULLSCREEN_INFO_PANEL_SWATCH_BORDER_COLOR` (default `"white"`) sets the fullscreen info panel label swatch border color; override with `PIQO_FULLSCREEN_INFO_PANEL_SWATCH_BORDER_COLOR`.
- `RuntimeSettingKey.FULLSCREEN_INFO_PANEL_SWATCH_BORDER_WIDTH` (default `1`) sets the fullscreen info panel label swatch border width in pixels (`0` disables it); override with `PIQO_FULLSCREEN_INFO_PANEL_SWATCH_BORDER_WIDTH`.
- `RuntimeSettingKey.GRID_ITEM_SWATCH_BORDER_COLOR` (default `"black"`) sets the grid label swatch border color; override with `PIQO_GRID_ITEM_SWATCH_BORDER_COLOR`.
- `RuntimeSettingKey.GRID_ITEM_SWATCH_BORDER_WIDTH` (default `1`) sets the grid label swatch border width in pixels (`0` disables it); override with `PIQO_GRID_ITEM_SWATCH_BORDER_WIDTH`.

Useful env vars for agent testing:

- `PIQO_NUM_COLUMNS` - Grid columns (default: 8)
- `PIQO_CACHE_BASE_DIR` - Thumbnail cache location
- `PIQO_THUMB_MAX_DIM` - Max thumbnail dimension (default: 1024)
- `PIQO_MEDIA_FILE_STABILITY_DELAY_MS` - Time an externally changed image must keep the same file fingerprint before metadata/thumbnail refresh starts (default: 1000)
- `PIQO_MAX_WORKERS` - Max worker processes (default: 4)
- `PIQO_MIN_IDLE_WORKERS` - Idle worker processes to keep (default: 1)
- `PIQO_MAX_EXIFTOOLS_IMAGE_BATCH` - Max images per EXIF batch (default: 8)
- `PIQO_INITIAL_RESOLUTION` - Initial window size as `WIDTHxHEIGHT` (e.g. `1280x800`). If not set, window opens maximized.
- `PIQO_KEYBOARD_PAN_PERCENT` / `PIQO_KEYBOARD_PAN_FAST_PERCENT` - Fullscreen keyboard pan distance as a viewport percentage (defaults: 10 / 25).
- `PIQO_KEYBOARD_PAN_DIRECTION` - `VIEW_DIRECTION` (default) or `REVERSED`.
- `PIQO_GRID_HQ_THUMB_DELAY_ENABLED` - If true, keeps embedded previews while navigating and switches to HQ after idle delay
- `PIQO_GRID_HQ_THUMB_LOAD_DELAY_MS` - Idle delay before switching grid thumbnails to HQ when delay mode is enabled
- `PIQO_GRID_EMBEDDED_BUFFER_ROWS` - Rows around visible area to keep embedded thumbnails in memory (default: 20)
- `PIQO_GRID_LOWRES_ONLY` - If true, only embedded previews are used (HQ thumbnails are not queued/loaded)
- `PIQO_COLOR_MANAGE_EMBEDDED_THUMBNAILS` - If true, apply color management when loading embedded thumbnail pixmaps for grid display
- `PIQO_COLOR_MANAGE_HQ_THUMBNAILS` - If true, apply color management when loading HQ thumbnail pixmaps for grid display
- `PIQO_PILLOW_FOR_EXTRACT_IMAGE_COLOR_PROFILE` - If true, fullscreen fallback profile extraction uses Pillow instead of the default PyObjC path
- `PIQO_GPX_TIMEZONE` - Override GPX timezone setting (empty by default)
- `PIQO_GPX_IGNORE_OFFSET` - Override GPX ignore-offset setting (default false)
- `PIQO_GPX_KML_FOLDER` - Override GPX KML output folder setting (empty by default)
- `PIQO_TIME_SHIFT_UNKNOWN_FOLDER_IGNORE` - Ignore global last time shift for unknown folders (default true)
- `PIQO_TIMESHIFT_CACHE_NUM` - Max remembered folder time shifts in LRU cache (default 10)
- `PIQO_GCP_PROJECT` - Override GCP project used by OCR time extraction
- `PIQO_GCP_SA_KEY_PATH` - Override service-account key path used by OCR time extraction
- `PIQO_FLICKR_UPLOAD_MAX_WORKERS` - Flickr upload multiprocessing worker count (default: 2)
- `PIQO_FLICKR_REORDER_BACKUP_LIMIT` - Number of Flickr album-order backups retained (default: 3)
- `PIQO_FLICKR_UPLOAD_REORDER_NEW_ALBUMS_LIMIT` - Leading album window for ordering a new Flickr album (default: 50, includes the new album)
- `PIQO_FLICKR_REORDER_FROM_ALBUM_REQUIRED` - Require a starting Flickr album ID/URL for album reorder (default: true)
- `PIQO_FLICKR_API_QUICK_TIMEOUT_S` - Flickr OAuth, normal-read, and metadata-update timeout per attempt (default: 5 seconds)
- `PIQO_FLICKR_API_HEAVY_TIMEOUT_S` - Flickr upload/replace and heavy album-write timeout per attempt (default: 30 seconds)
- `PIQO_FLICKR_API_VERY_LONG_TIMEOUT_S` - Flickr bulk album/photo reorder timeout per attempt (default: 120 seconds)
- `PIQO_DIALOG_DISCARD_CONFIRMATION_MODE` - Dirty-dialog confirmation mode (`ESC_ONLY` by default; `EVERY_DISMISSAL` also guards Cancel and window close)


## EXIF Panel Configuration

EXIF fields are defined in `RuntimeSettingKey.EXIF_FIELDS` as a list of `ExifField` objects:
- `ExifField(key, label, format)` - key is the exiftool field (e.g., "EXIF:DateTimeOriginal"), label is optional display name, `format` is an optional display-only formatter id used by the EXIF panel UI
- If `label` is None and `EXIF_AUTO_FORMAT` is True, the key is auto-formatted (e.g., "File:FileName" → "File Name")
- Built-in EXIF panel fields can use display formatters (currently `shutter_speed`, `focal_mm`) without affecting DB values or EXIF writes
- **Focal Length (35 mm)** prefers a positive stored `EXIF:FocalLengthIn35mmFormat`. For a missing or zero stored value, it displays `Composite:FocalLength35efl` when ExifTool also provides a valid `Composite:ScaleFactor35efl`.
- `format_exif_key(key)` function handles the auto-formatting (removes prefix, adds spaces around capitals)

## Edit Panel

The edit panel supports editing metadata fields (title, description, keywords, coordinates, time taken).
- The Description row visibility is configurable in `Settings > Interface > Metadata Panel > Show description field` (default enabled).
- **Auto-save on focus out**: When user leaves a field to focus elsewhere, changes are automatically saved to DB
- **Keywords temporary focus loss**: Opening another window (including Maccy) or a popup preserves pending text, trailing separators, cursor, and selection. Keywords save/normalization is deferred until Enter or another non-temporary focus change.
- **Enter/Tab**: Saves the field and moves focus
- **Escape**: Reverts changes and cancels edit
- Validation is applied for coordinates and datetime fields (red border on invalid input)
- **Open map** requires a single selected photo with valid coordinates. The grid context menu uses the same activation rules and map providers as the Metadata panel button. QGIS uses the workspace-relative parent folder as the layer label when there is no mapping, with `.` for the workspace root. The Qt worker selects features whose `Name` matches the full filename, then sends `move` with the photo coordinates, configured zoom, and `marker: true`. After the move succeeds, it sends `raiseWindow` on the same connection.
- Launching an HTTP map or requesting QGIS emits `interaction_finished` to return keyboard focus to the grid, so arrow navigation works immediately when returning from the map app. Emit only after choosing a provider, including menu/context-menu choices; opening the provider menu alone must not restore grid focus.
- The eliding label next to **Open map** shows a yellow **Image not found. Zoomed to position** warning when the move and raise succeed and `selectedCount` is zero. A `LAYER_NOT_FOUND` error from `select` continues with the same marked move and raise, then shows **Layer not found. Zoomed to position.** Other selection errors stop the sequence; failed move/raise requests override the recovery warning. Warnings have no tooltip. Generic remote errors appear in red with the exact QGIS `error` text as their tooltip; local failures have no tooltip. A selection change clears the status and invalidates pending replies for the old selection. Retrying or reloading Map settings also clears the status and tooltip. The first DEBUG log records the filename, workspace-relative folder, and mapped layer. Later entries identify the mapped layer and record `selectedCount` and `move` parameters at DEBUG, recoverable selection failures and zero matches at WARNING, and failures at ERROR with codes alongside text and one record per line.

## Save EXIF (Tools Menu)

The "Tools > Save exif" action writes DB metadata back to image files using exiftool:
- Operates on selected photos, or all filtered photos if none selected
- Shows dialog with progress bar and error log
- Uses MWG (Metadata Working Group) composite tags where available for cross-format compatibility
- Adds XMP history (HistoryAction, HistoryWhen, HistorySoftwareAgent) and processing metadata (ProcessingSoftware, MetadataDate)

### EXIF Field Mappings

Defined in `db_fields.py`:
- **EXIF_TO_DB_MAPPING**: Maps DB fields to EXIF tags for reading (uses MWG:Description, MWG:Keywords)
- **DB_TO_EXIF_WRITE_MAPPING**: Maps DB fields to EXIF tags for writing

| DB Field | Read From | Write To |
|----------|-----------|----------|
| TITLE | XMP:Title, IPTC:ObjectName | XMP:Title + IPTC:ObjectName |
| DESCRIPTION | MWG:Description | MWG:Description |
| KEYWORDS | MWG:Keywords | MWG:Keywords |
| LATITUDE | EXIF:GPSLatitude | EXIF:GPSLatitude + GPSLatitudeRef |
| LONGITUDE | EXIF:GPSLongitude | EXIF:GPSLongitude + GPSLongitudeRef |
| TIME_TAKEN | EXIF:DateTimeOriginal | EXIF:DateTimeOriginal |
| LABEL | XMP:Label | XMP:Label |
| ORIENTATION | EXIF:Orientation | EXIF:Orientation |

Manual lens override fields are hidden DB columns (created lazily on first use of `Set Lens Info`) and are write-only to EXIF/Flickr temp EXIF:
- `manual_lens_make` -> `lensmake`
- `manual_lens_model` -> `lensmodel`
- `manual_focal_length` -> `focallength`, `lens`, `LensInfo`, `MinFocalLength`, `MaxFocalLength`
- `manual_focal_length_35mm` -> `FocalLengthIn35mmFormat`

### Version

Package version is defined in `__init__.py` as `__version__ = "1"` and used in XMP metadata.

## Image Rotation (Image Menu)

The "Image" menu provides rotation controls for selected photos:
- **Rotate Left** (`Ctrl+[`): Rotates 90° counter-clockwise
- **Rotate Right** (`Ctrl+]`): Rotates 90° clockwise

### How Rotation Works

1. EXIF orientation is read from image files and stored in the DB on import
2. Orientation is applied when displaying (grid thumbnails and fullscreen)
3. Rotation modifies the orientation value in the DB (not the original file)
4. "Save EXIF" writes the modified orientation back to image files

### EXIF Orientation Values

Orientation is stored as an integer (1-8) representing the transform needed:
- 1 = Normal (no transform)
- 3 = Rotate 180°
- 6 = Rotate 90° CW
- 8 = Rotate 270° CW (= 90° CCW)
- Values 2, 4, 5, 7 include horizontal/vertical mirroring

The `orientation.py` module provides utilities for:
- Rotation mappings (`ROTATE_LEFT_MAP`, `ROTATE_RIGHT_MAP`)
- Transform application (`apply_orientation_to_pixmap`, `get_orientation_transform`)

## Context Menu (Right-Click)

Right-click on a photo in the grid to access:
- **Reveal in Finder**: Opens each containing folder with all its selected photos highlighted together.
- **Open in {App}**: Opens selected photos in the configured external viewer. It appears between **Reveal in Finder** and **Open map** in the same section.
- **Open map**: Opens the sole configured map or lists the providers in a submenu. It is enabled for a single selected photo with valid coordinates.
- **Edit in {App}**: Duplicates selected photos and opens them in the configured external editor. It appears in a separate section below **Open map**.
- **Other commands**: Starts with **Extract GPS Time Shift**, enabled for a single selected photo. **Regenerate Thumbnail(s)** and **Reload EXIF**, **Duplicate**, and **Move to Trash** follow in separate sections.

Selection behavior:
- Right-click on unselected photo: selects only that photo
- Right-click on selected photo in multi-selection: keeps all selected, action applies to all


## Considerations
- Metadata JSON saves complete per-folder snapshots through a sibling temporary file and atomic replacement. Include all loaded JPG/JPEG/PNG photos beneath the root, never the filtered view or selection; image files are untouched. A filename keeps an empty `{}` record when all fields are unset. Omit NULL/missing fields, including datetime, without a filesystem fallback. Keywords are string arrays; `lat_lon` is `[latitude, longitude]` and is omitted unless both coordinates exist (zero is valid).
- Metadata JSON lens fields are the four exact `manual_*` DB strings, preserving decimal commas for later EXIF writes. Datetime uses ISO text at the DB's whole-second precision without a timezone. The fixed filename is `pq2meta.json`; imports match basenames in the same loaded image folder, skip missing files/unmatched photos, and ignore unknown metadata keys. Invalid recognized values or malformed JSON skip the entire folder and report errors while other folders continue.
- Metadata JSON includes the image's stored label name as the string `label`, including an explicit empty string for No Label. Omit a NULL/missing label on export; preserve the current label when its key is absent on import. Present labels overwrite the stored value without requiring the name to remain defined in Settings.
- Metadata JSON loading confirms replacement of present editable fields, preserves omitted fields and unrelated orientation values, and uses `MetadataDB.update_metadata_fields` for one transaction per folder, creating rows for previously empty photos only when importing values. Commit pending editor drafts and drain existing metadata writes before save/load; do not cancel queued saves. `MediaManager.editable_metadata_is_ready` distinguishes completed empty reads (which may have no metadata row) from pending/failed reads and queued reloads. Reconcile committed worker updates into items and call `MainWindow.sync_model_after_metadata_update`, including after partial cancellation. Ordinary folder opening never imports JSON automatically.
- Archive runs requested EXIF and JSON exports before moving. Either export failing or being canceled prevents the move and resumes the watcher. JSON cancellation waits for the current folder's atomic operation; a cancellation received after completion was queued must still prevent the move.
- QGIS error handling uses the remote `errorCode`, never message matching. Only `LAYER_NOT_FOUND` from `select` is recoverable; invalid layers, unknown/absent codes, transport errors and other command failures stop execution. Keep the connection and original deadline for recovery. `QgisMapResult` is a frozen attrs payload carrying status, code and unmodified remote text through the worker; `None` means complete success.
- Send photo file URLs to `NSWorkspace.activateFileViewerSelectingURLs_` in one request per containing folder. A separate reveal request for each file can replace the previous selection in that folder.
- Wrap application-created modal dialogs in `managed_modal_dialog` and consume/copy their results inside that scope. The scope schedules `deleteLater()`; never rely on Python garbage collection to destroy Qt dialogs, since collection can run inside a worker. Keep reusable dialogs (such as storage Retry) in one scope covering their complete retry loop.
- Detach dialog UI callbacks and cancel unfinished dialog-owned tasks before disposing a modal dialog, including exceptional exits. `ToolTaskHandle.disconnect()` clears its dispatcher so queued callbacks become harmless. GPX completion callbacks outlive the progress dialog to reconcile the model, but skip UI/model work during shutdown. SD eject workers hold only their input and signal objects, never a bound dialog method.
- Editable dialogs use `UnsavedChangesDialog` and explicit opening-state snapshots. Track only dialog-local values that would be discarded; reset or scope the baseline when a workflow consumes its input or exposes a later editable result choice.
- Copy-from-SD uses `UserSettingKey.COPY_SD_BASE_EXTERNAL_FOLDER` as the destination base; ensure the target volume is mounted.
- Output folders are created as `YYYYMMDD_<name>/<VOLUME_NAME>` using the SD card volume name directly.
- Optional SD card name filtering is controlled by `RuntimeSettingKey.SDCARD_NAMES`.
- Date spec supports `TD`, `YD`, `YD2`, `YD3`, `YYYYMMDD`, `YYYYMMDD-YYYYMMDD`, `since:YYYYMMDD`, `since:last`, `between:YYYYMMDD-YYYYMMDD`, `between:-YYYYMMDD`, `L/L2/L3` and uses file modification time.
- `between:` returns dates strictly between start and end (exclusive of both sides); missing start resolves to last copied date for the volume (like `since:last`).
- Synonym prefixes: `s:` expands to `since:`, `b:` expands to `between:`.
- Copy runs in a background worker with progress and cancel; eject uses `diskutil` and is skipped on cancel.
- Cache storage-full faults are distinct from removable-cache disconnect faults: concurrent SQLite/thumbnail failures are coalesced into one manual Retry/Exit flow, while genuine disconnects keep automatic reconnect behavior.
- Embedded and HQ thumbnails are staged and atomically replaced. Automatic external-edit refresh and manual regeneration retain the last valid cached preview until its replacement succeeds.
- Automatic external-edit refresh and manual thumbnail regeneration wait until the source fingerprint (`mtime_ns`, size, device, inode) remains unchanged for `RuntimeSettingKey.MEDIA_FILE_STABILITY_DELAY_MS` (default 1000 ms). HQ work is serialized per file, forced refreshes defer one follow-up behind in-flight work, and transient source-read failures retry only after the source is stable again.
- Copy-from-SD writes through sibling `.part` files. A full destination pauses on the failed image; Retry continues from that image, while Exit removes the partial file, keeps completed copies, skips eject, and quits PiqoPiqo.
- `MediaManager` handles EXIF + thumbnails via multiprocessing; DB writes happen in the main process (SQLite single-writer). Filesystem/tool paths are resolved in the parent process and passed explicitly in worker task payloads.
- Initial folder priming (`MediaManager.reset_for_folder`) uses one per-folder bulk metadata read, one grouped EXIF-coverage read, and one listing of each thumbnail cache directory. Keep reset-time cache/DB checks batched; incremental watcher additions and explicit refreshes intentionally retain targeted per-file checks.
- Thumbnail cache layout is split by quality under each folder cache:
  - `thumb/embedded/<base>.jpg` (EXIF embedded preview)
  - `thumb/hq/<base>.jpg` (HQ thumbnail from full image)
  - Legacy `*_embedded.jpg` / `*_hq.jpg` are migrated best-effort.
- EXIF panel fields are cached in the per-folder DB (`photo_exif_fields` key/value table).
- EXIF panel field list is the effective merge of `RuntimeSettingKey.EXIF_FIELDS` + `UserSettingKey.CUSTOM_EXIF_FIELDS` (base fields first, custom fields appended, deduped by key, empty custom keys ignored).
- When the 35 mm row is requested, both composite tags are included in the extraction keys. The existing EXIF coverage check backfills the cache for photos missing either key. Add the tags as custom fields to display their raw values separately.
- `UserSettingKey.CUSTOM_EXIF_FIELDS` changes are applied at runtime: `MainWindow` rebuilds the EXIF panel rows and `MediaManager.refresh_exif_field_keys(...)` incrementally backfills missing EXIF rows (no folder rescan needed).
- EXIF panel extraction requests use exiftool `-n` (numeric output); EXIF panel display formatters convert those raw values for user display only.
- Folder watching uses `watchfiles`; internal create/delete actions suppress watcher events briefly to avoid double-processing.
- `FilterPanel.set_folders(...)` preserves the selected folder by its full path across list refreshes, including Edit in, Duplicate, and watcher updates. If that folder disappears from the available list, select All folders and emit the updated criteria so the model and grid also drop the old folder restriction. An unchanged folder selection emits no filter change.
- Text search uses `photo_model._normalize_search_text` on the query, title and keywords: Unicode case folding, explicit `œ`/`æ` expansion, NFD decomposition and removal of nonspacing combining marks. Normalize only for matching; preserve original text in `FilterCriteria`, the search field and metadata. Description and filenames are outside the search scope.
- Grid memory policy: both embedded and HQ thumbnails are evicted outside their respective buffer ranges. Embedded previews are kept for `RuntimeSettingKey.GRID_EMBEDDED_BUFFER_ROWS` (default 20) rows around the visible area. HQ thumbnails are kept for `RuntimeSettingKey.GRID_THUMB_BUFFER_ROWS` (default 2) rows. If `RuntimeSettingKey.GRID_HQ_THUMB_DELAY_ENABLED` is true, embedded previews are displayed while navigating (scroll/row movement) and HQ is shown after `RuntimeSettingKey.GRID_HQ_THUMB_LOAD_DELAY_MS` of idle time; if false, HQ is preferred immediately in the buffered range. Selection state does not affect which thumbnail quality mode is active. Orientation is pre-applied to `item.pixmap` (the display pixmap) when loaded, not on every paint; rotating invalidates this cache via `item.pixmap = None`.
- Sort-driven grid refreshes preserve viewport context by path (not index): a visible selection anchor stays on the same viewport row, otherwise the first visible selected item gets that treatment; if no selection is visible, the previous first visible item is only kept in view, and offscreen selections are never revealed. Filter and layout refreshes retain their existing row-aware visible-path fallback behavior.
- View sort order (`View > Sort By`) is persisted globally in app state via `StateKey.SORT_ORDER` using `SortOrder.name` strings, and is restored before `PhotoListModel.set_photos(...)` on startup and folder loads.
- Grid multi-selection keyboard collapse/navigation uses a persistent selection anchor (`PhotoGrid` tracks the last selected item by path/time of selection), not min/max selected index in the sorted list.
- With no grid selection, arrow keys initialize a single selection at the opposite visible edge center, as if entering from outside the grid (Up from bottom, Down from top, Left from right, Right from left), using `get_viewport_visible_indices()` and left/top tie-breaking. Keep the viewport unchanged, ignore empty layout rows/columns, clamp incomplete-row targets to an existing photo, and set the regular selection anchor so subsequent arrows navigate normally.
- MainWindow explicitly gives the grid initial keyboard focus before showing the window; otherwise Qt focuses the FilterPanel scroll area, which consumes startup arrow keys. Startup navigation regression tests must deliver keys through the window handle rather than calling the grid handler directly.
- When the current grid selection anchor becomes unselected or disappears, the next remaining selected image in grid order becomes the anchor; the search wraps to the first selected image, while an explicit valid anchor still takes precedence.
- Grid image rendering scales thumbnails to fit the image area (up or down) with aspect ratio preserved and centered; this avoids visible size jumps when HQ replaces embedded previews.
- Tool result data and error details use `SummaryTextEdit`, including Save EXIF, Archive, Copy-from-SD/eject error details, GPS/GPX tools, Flickr Upload/label transitions/Reorder, and local/Flickr Find & Replace. The Copy-from-SD date list also uses the shared component. It accepts plain text or a mixed list of strings and `SummaryLine` objects with optional `QTextCharFormat`, counts embedded newlines, and sizes itself for up to eight unwrapped lines with scrollbar allowance. Use `set_lines` to update content and sizing; do not impose tool-specific result heights or assemble HTML for formatted results. Hide running status/count labels and progress bars on completion.
- Standalone status messages use normal `QLabel` widgets for Copy-from-SD safe removal/eject failure, Apply GPX no-match/failure, Clear GPS failure, and Archive failure/cancellation. Keep error details in separate `SummaryTextEdit` widgets; result summaries with counts or the archive destination retain `SummaryTextEdit`. Hide unused labels/summary widgets and resize dialogs to their visible content. Form labels, confirmations, running progress text, and warning icons may also use `QLabel`.
- `SummaryTextEdit` resets its text cursor and both scrollbars to the document start (value `0`) after `set_lines` and whenever shown. Manual scrolling must remain available, with no scroll reset on focus changes or ordinary resizing.
- If `RuntimeSettingKey.GRID_LOWRES_ONLY` is true, HQ thumbnails are skipped in both scheduling and grid display logic; this mode is intended for debugging low-res placeholder behavior.
- HQ thumbnails means: The thumbnails generated by scaling down the full pixels of images
- Low res thumnbails means: The thumbnail JPEGs embedded inside the EXIF
- Settings > External/Workflow uses app-path selectors. On macOS, Browse starts in `/Applications` when empty (or in the parent folder of the currently configured `.app`) and uses an application file picker so `.app` bundles are selectable.
- Folder DB schema includes `folder_metadata(data, value)` for per-folder workflow values; GPX uses keys `TIME_SHIFT` and `GPX_PATH`.
- `folder_metadata.SOURCE_FOLDER_PATH` records the absolute source image folder on connection initialization, including when opening older DBs. Clearing metadata retains this cache identity. Clean cache reads DBs directly in SQLite read-only mode without creating or migrating them, falling back to a `photo_metadata.file_path` or `photo_exif_fields.file_path` parent when the key is absent. Unidentifiable caches are kept and reported; Flickr credentials are excluded.
- Clean cache deletes only discovered immediate cache directories, rejects directory links/outside targets/targets containing their source images, and never follows links inside a cache. When a selected cache belongs to the open workspace, drain metadata saves, stop the watcher and media workers with `discard_results=True`, and unload the workspace before deletion so in-flight writes cannot recreate it. Discarding replaces the old worker result queue so reopening the folder cannot apply stale results. Partial cleanup errors do not stop subsequent folders.
- `RuntimeSettingKey.CLEAN_CACHE_DIALOG_WIDTH` (default `720`) and `CLEAN_CACHE_LIST_VISIBLE_ROWS` (default `12`) control cleanup dialog width and list height. The running progress reserves one plain-text left-elided path line and a fixed-width counter; path changes must not resize it. All cleanup dialogs follow `managed_modal_dialog` ownership and disconnect worker callbacks before disposal.
- `Set Lens Info` scope is selected photos; when selection is empty it applies to all currently visible photos.
- `Set Lens Info` lens picker never remembers the last chosen lens: dialog opens with a placeholder, no preset selected, and `OK` disabled until the user picks one.
- `Set Lens Info` includes `Clear lens info` in the picker to clear hidden manual lens DB fields (`manual_lens_make`, `manual_lens_model`, `manual_focal_length`, `manual_focal_length_35mm`) for target images.
- Manual lens presets are edited in `Settings > External/Tools > Manual Lens`; each preset requires non-empty make/model and valid numeric focal/focal-35mm (supports `.` or `,` input).
- Manual lens focal values are normalized to `.` decimal separator when writing EXIF/Flickr temp EXIF (`focallength`, `lens`, `LensInfo`, `MinFocalLength`, `MaxFocalLength`, `FocalLengthIn35mmFormat`). Both writers use ExifTool numeric mode (`-n`), so `LensInfo` must be one space-separated string `<focal> <focal> undef undef`; this keeps aperture unknown (`f/?`). The same focal value is written to existing supported camera minimum/maximum focal-length tags, without creating MakerNotes on images that lack them.
- GPX workflows are DB-first: "Update images" mode label is kept for compatibility, but normal processing updates SQLite metadata and KML outputs; it does not write EXIF.
- Apply GPX scope ignores grid selection/filter and always processes all photos in all loaded source folders.
- Clear GPS scope ignores grid selection/filter and always processes all photos in all loaded source folders; it clears DB latitude/longitude and restores DB `time_taken` from image `EXIF:DateTimeOriginal` (or cached EXIF data if direct EXIF read fails).
- Empty time shift means "not set"; Apply GPX shows an empty field and treats it as `0` during processing.
- Apply GPX initial shift precedence per folder is: folder DB `TIME_SHIFT` -> state cache `LAST_TIMESHIFT_BY_FOLDERS[relative_folder]` -> global `LAST_TIMESHIFT` (unless `TIME_SHIFT_UNKNOWN_FOLDER_IGNORE` is enabled).
- Apply GPX pre-fills the GPX path input from the first non-empty folder `GPX_PATH` value among loaded source folders.
- Apply GPX writes the selected GPX path to folder key `GPX_PATH` for all loaded source folders on `OK`, before processing starts, in all modes.
- Time-shift memory cache keys use root-relative folder names (for example `abc/def`, `poi/def`) and are stored in insertion order for LRU behavior.
- Non-empty saved shifts from OCR extraction and Apply GPX update both `LAST_TIMESHIFT_BY_FOLDERS` (with LRU eviction based on `TIMESHIFT_CACHE_NUM`) and global `LAST_TIMESHIFT`.
- GPX matching uses per-folder time shift and supports timezone correction (`GPX_TIMEZONE`) or EXIF `OffsetTimeOriginal` handling (unless `GPX_IGNORE_OFFSET` is enabled).
- KML is always generated per completed folder using `photos_<root>_<relative_folder>.kml`; when KML folder setting is empty, output falls back to the loaded root folder.
- Cancellation during Apply GPX rolls back metadata changes only for the in-progress folder; already completed folders remain committed and keep their generated KML.
- Flickr API credentials are configured in Settings > External/Workflow > Flickr (`FLICKR_API_KEY`, `FLICKR_API_SECRET` user settings).
- Flickr Upload, Reorder Albums, and Flickr Find & Replace share the same write-permission OAuth token cache and browser login flow.
- Flickr Reorder Albums sorts an inclusive prefix newest-first by each album's modal valid photo-taken date. If Flickr returns `[A, B, C, D, E]` and album `C` is entered, `[A, B, C]` is reordered while `[D, E]` remains unchanged. An empty boundary is accepted only when `FLICKR_REORDER_FROM_ALBUM_REQUIRED` is disabled, in which case the complete list is reordered. Empty/fully-undated albums abort before `photosets.orderSets`.
- Flickr Reorder Albums progress reserves two lines: `Reading album` above a single-line plain-text title (album ID when empty), with embedded line breaks replaced by spaces. Only truncated titles receive an ellipsis. Keep the title line reserved but empty during initial loading, cancellation, and applying the new order so title length never changes the dialog height.
- Flickr Upload's optional new-album reorder reads the complete album ID list, then fetches the new album's modal photo-taken date first. Existing albums are assumed newest-first: inspect them in order, continue through equal dates, and insert the new album before the first strictly older album without changing existing albums' relative order. The runtime-configured leading window includes the new album. If no older album is found and unexamined albums remain beyond the window, leave the new album first, skip both backup and reorder API call, and show the manual-placement note in red through a formatted `SummaryLine`. If the complete list is exhausted without an older album, put the new album last, including when exhaustion occurs exactly at the configured limit. A successful reorder always saves a full-order backup first, even when the new album remains first. An encountered undated album or failed backup/API call is reported as an upload issue without undoing the uploaded photos; albums after the insertion point are not read.
- Every Flickr client is constructed with `FLICKR_API_QUICK_TIMEOUT_S` as its default so OAuth and any non-overridden request cannot be unbounded. Ordinary reads/searches, token checks, ticket checks, and metadata updates use the quick timeout; upload/replace, upload album-photo listing, album creation, and `photosets.editPhotos` use the heavy timeout; `photosets.orderSets` and `photosets.reorderPhotos` use the very-long timeout.
- Resolve all three Flickr timeout runtime settings in the main process and pass them into Qt workers and the Flickr upload multiprocessing payload. Worker processes must not read application settings directly.
- Flickr Reorder Albums submits `photosets.orderSets` once with `FLICKR_API_VERY_LONG_TIMEOUT_S`; do not add a retry loop because Flickr may finish the server-side reorder after a client read timeout.
- When enabled, Flickr reorder writes the complete pre-change album ID order as a JSON array under `Application Support/PiqoPiqo/flickr-album-orders`; only the newest `FLICKR_REORDER_BACKUP_LIMIT` matching files are retained.
- Flickr Find & Replace supports album order or an exact inclusive photostream range. A title regex, when present, gates both title and tag changes; per-photo failures are reported while remaining photos continue.
- Flickr Find & Replace progress shows the photo ID above a single-line elided title (`<No title>` when empty); result totals are shown one per line in a read-only summary field.
- Edit > Find & Replace targets selected grid photos, or captures all currently visible photos when selection is empty and shows a warning. It updates only SQLite `title`/`keywords`, never reads/writes EXIF, and synchronizes the model after completed or canceled partial changes.
- Multiline tool result summaries that users may need to copy use selectable, read-only `QTextEdit` fields with plain text and no wrapping. Escape literal ampersands in Qt menu action labels as `&&` so they render as `&`.
- If Flickr API credentials are missing when launching upload, the warning dialog offers `Go to settings` and opens Settings on the `External/Workflow` tab.
- Flickr OAuth token cache is stored in `<cache_base>/flickr/oauth-tokens.sqlite`.
- Flickr preflight token state is based on physical existence of `oauth-tokens.sqlite`.
- Flickr upload scope always uses the current visible grid (`images_data`) only; hidden/filtered-out photos are not uploaded.
- Flickr upload ordering follows the current visible sort order from the grid model.
- Missing DB metadata for a photo is allowed: upload uses a temporary copy of the original file without DB-driven EXIF updates for that file.
- Flickr token validation runs before upload and invalid tokens trigger token file deletion so the flow returns to Login.
- Flickr preflight shows an `Add to album` field only when token file is present (Upload mode); it accepts album title, numeric album ID, or Flickr album URL.
- Flickr upload title lookup checks only the first page returned by `photosets.getList`, using Flickr's maximum of 500 albums per page. The first exact, case-sensitive title match is reused. Album IDs and URLs resolve directly.
- When `Add to album` is empty at upload launch, `FLICKR_ALBUM_ID` is cleared for all loaded source folders.
- Folder DB metadata key `FLICKR_ALBUM_ID` is written for all loaded source folders:
  - before upload starts for existing album (resolved from title/ID/URL),
  - after album creation succeeds for new album creation flow.
- Preflight auto-prefills album input from the first non-empty folder `FLICKR_ALBUM_ID`; when album info is resolvable, it shows title + clickable Flickr album URL.
- Flickr upload manager stages are `Upload -> Reset date -> Make public -> Add to album` when album mode is enabled.
- Album add uses grouped `photosets.editPhotos` semantics (existing album photos + uploaded photo IDs).
- Flickr upload progress dialog keeps one running step label (`Step: ...`) above the progress bar, merges Add-to-album sub-status into that label, resizes height to fit currently visible content on every state change, and hides step/progress UI when finished so only the completion summary remains.
- Flickr Upload new-album reorder uses `reorder_progress(completed, total, status, album_title)`: keep the stage and bounded runtime-window count on the same top row, with `Fetching dates...` and a plain-text, single-line elided album title below. Normalize embedded title line breaks to spaces and fall back to the album ID. Hide the title outside date fetching and clear reorder details on stage exit/completion; resize to visible content when entering or leaving loading, fetching, applying, and result phases. Title length must never change dialog dimensions.
- Model/filter/sort synchronization after metadata writes is centralized in `MainWindow.sync_model_after_metadata_update(...)`. Any new feature/tool that mutates metadata DB fields must call this method with the changed fields so grid filtering, sort order, selection panels, and fullscreen loop state stay consistent.
- `PhotoGrid` owns grid label shortcuts plus shared grid-view `Space`/`Select All` shortcuts. `FullscreenOverlay` owns fullscreen label shortcuts and zoom/navigation keys. Fullscreen label shortcuts act on the current fullscreen image only; grid label undo/redo is disabled/ignored while fullscreen is active.
- Preserve the current label undo/redo entry when all target photos already have the requested label. A missing or empty label counts as unlabeled. Undo and Redo both reselect the photos in the entry that pass the current grid filter after the labels are applied.
- Grid shared-view shortcuts (`Space`, `Select All`) are attached to the central grid+panels scope so they still work after non-text panel interactions, but editable text widgets win focus (search/metadata fields keep normal typing + `Cmd+A` text selection).
- Grid metadata focus shortcuts (`Shortcut.EDIT_TITLE`, `Shortcut.EDIT_KEYWORDS`) use a separate grid+panels shortcut bucket that stays active in text editors, allowing direct switching between fields. MainWindow flushes pending selection-panel updates and reveals collapsed metadata panels before EditPanel applies focus/selection. Disabled/read-only editors are skipped, and an already focused target is a no-op. Older shortcut mappings receive `Ctrl+L`/`Ctrl+K` defaults (Command on macOS); save explicit empty strings when clearing these bindings so reload does not restore them.
- `MainWindow` binds menu actions from **Settings > Shortcuts > Tool Shortcuts** and refreshes them after saves. The defaults are `Cmd+Shift+Z` for Undo/Redo Label, `Cmd+Shift+C` for Copy from SD, `Cmd+Shift+G` for Apply GPX, and `Cmd+Shift+U` for Upload to Flickr. Older shortcut mappings receive defaults for missing tool keys. Save cleared tool fields as explicit empty strings to keep them disabled.
- When fullscreen opens, `MainWindow` disables all menu actions (and their menu shortcuts) except Quit; this prevents `Cmd+O`, `Cmd+,`, and future menu shortcuts from acting on the hidden grid view.
- Fullscreen exit selection/visibility restoration is path-based and centralized in `MainWindow` (single-image loop vs selected-images loop, `FILTER_IN_FULLSCREEN`, and `ON_FULLSCREEN_EXIT_SELECTION_MODE` all converge there). Hidden/filtered-out loop members are not kept selected in the grid on exit.
- `FullscreenOverlay.remove_paths_from_loop(...)` shares batch removal between Eject and Flush. Flush intersects only the existing loop with current filtered grid paths and records removals as session-ejected paths. Use `MainWindow._pick_replacement_path_in_order` for forward-then-backward replacement without wrapping, preserve zoom/pan, and apply empty-loop grid fallback before closing. A surviving current image only needs its loop rank refreshed, without reloading it.
- `Shortcut.FLUSH_LOOP` appears under Fullscreen Shortcuts and defaults to `Shift+\`, including when older saved mappings lack it. Preserve an explicit empty string when clearing it so default backfill does not re-enable it. Shifted-backslash matching also accepts Qt's `Shift+|` event representation; plain `\` remains Eject.
- Fullscreen zoom percentages are absolute pixel mappings: 100% means one image pixel per physical render-buffer pixel (including Retina/device pixel ratio). Navigation and loop ejection preserve the selected percentage and image-center screen position, recalculating the fit-relative zoom multiplier after loading and orienting each destination image. Never carry the previous image's multiplier across different orientations or resolutions. Base view still fits without upscaling beyond 100%, and a completely offscreen destination falls back to base view.
- Fullscreen keyboard pan reserves exact `Cmd+Arrow` and `Cmd+Shift+Arrow` combinations before configurable shortcuts; consume them even in base view or at a boundary. Qt's `Ctrl` modifier maps to Command on macOS. Pan only when the fit-relative zoom multiplier exceeds `1.0` outside base view. Both input paths use `_pan_by_screen_delta` for screen-to-image translation, immediate clamping, per-side extra-space updates, and repaint; keep mouse gesture/cursor handling outside that helper. Viewport percentage steps use logical widget dimensions without an extra device-pixel-ratio multiplier.
- Fullscreen `ActivationChange` reads AppKit's native pressed-button mask because macOS activates the window before Qt updates its mouse-button state. Suppress the activating left press and its release, and cancel pending pan/cursor state on activation changes without changing the image transform. Do not blanket-ignore the next click after deactivation: keyboard activation must immediately allow normal clicks.
- Fullscreen info panel starts with `#N`, the current 1-based position in the active loop (`current_visible_idx + 1`). Single-selection entry uses the filtered grid order; multi-selection entry uses the selected loop. Navigation, ejection, filtering, and filesystem rebinding refresh the rank without gaps, even when the current photo path stays unchanged or image decoding fails. Rank is never stored in photo metadata.
- Fullscreen info panel label swatches draw a solid, square-cornered border inside the existing 20×20 footprint. Border color/width use internal `FULLSCREEN_INFO_PANEL_SWATCH_BORDER_*` runtime settings; missing or unrecognized labels stay transparent and borderless while retaining their layout space.
- Grid label swatches retain their 16×16 rectangle and 4-pixel margin. Their border uses internal `GRID_ITEM_SWATCH_BORDER_*` runtime settings (black, 1 pixel by default); `GRID_ITEM_SHOW_LABEL_SWATCH` still controls visibility, and missing or unrecognized labels show no swatch.
- Filter/Edit/EXIF panel interactions can hand focus back to the grid via `interaction_finished` signals (explicit interaction end); edit-panel focus restore uses explicit Enter/Escape completion, not passive focus-out saves between fields.
- `KeywordsEdit.focusOutEvent` skips saving for `ActiveWindowFocusReason` and `PopupFocusReason`, while still calling the base Qt handler. Keep temporary window/popup interruptions from normalizing the pending edit buffer and resetting its paste position; other focus reasons and Enter retain normal save/normalization behavior.
- Add Keyword and Delete Keyword use the `KeywordNode` references stored in tree items. Match nodes by object identity because the tree can contain repeated names and identical subtrees.
- Large grid selections (for example `Cmd+A`) use a responsive-first panel update path in `MainWindow`: visible grid selection highlights refresh immediately without a full grid render, while Metadata/EXIF panel aggregation is deferred/coalesced with a short single-shot timer. During that pending refresh, Metadata/EXIF panels keep their previous visible contents and editing is disabled; selection-refresh activity is indicated only by the status bar's indeterminate progress bar, and folder loading progress takes precedence.
- `EditPanel` metadata rows are top-anchored for layout stability: the form `QGridLayout` uses `Qt.AlignTop`, the scroll-area content container uses a non-fixed vertical size policy, and the `Keywords:` label is top-aligned so only the keyword editor row height change is visible when `KeywordsEdit` auto-height changes.
- Filter panel controls still emit synchronously, but `MainWindow` queues filter application to the next event-loop turn (`QTimer.singleShot(0, ...)`) so checkbox/button/combo visual feedback appears before the model/grid refresh work.
- `Edit in {External App}` now selects the newly duplicated files in the grid before launching the editor.
- Settings tab `Grid/Display` was renamed to `Interface`; its groups are split into `Grid`, `Fullscreen`, `Color`, `Metadata Panel`, and `EXIF Panel`.
- Color management is centralized in `piqopiqo.color_management`; fullscreen and optional grid thumbnail loading share the same source-tag + target-conversion pipeline.
- `Screen Color Profile = From main screen` uses a cached macOS main-screen ICC profile read at startup and refreshed when color settings change.
- Grid thumbnail color management uses the thumbnail file profile detected by Qt (or `Force sRGB`); expensive fallback profile extraction remains fullscreen-only for scrolling performance.
- Fullscreen source-profile fallback tries Qt first, then uses PyObjC by default or Pillow when `RuntimeSettingKey.PILLOW_FOR_EXTRACT_IMAGE_COLOR_PROFILE` is enabled.
- Settings dialog Enter handling is widget-scoped (no app-wide/global interception): `QLineEdit` and `QAbstractSpinBox` consume Enter to exit field focus, while focused Save consumes Enter to trigger `_on_save()`. Save remains non-default to avoid implicit submits from other controls.
- Settings dialog initial focus is cleared on first show, so opening Settings does not auto-focus the first text field or Save button.
- Settings dialog clears focus after tab switches (`QTabWidget.currentChanged`), preventing first-focusable controls (for example checkboxes) from getting blue focus highlight automatically.
- Settings > Labels adds 8 px between Filter in fullscreen and Base labels via `RuntimeSettingKey.SETTINGS_PANEL_BASE_LABELS_EXTRA_SPACING` (`PIQO_SETTINGS_PANEL_BASE_LABELS_EXTRA_SPACING` override). Keep this extra gap local to that row when recalculating form spacing.
- Base labels has a fixed input width of approximately 10 digits, calculated from its font and native minimum size. `RuntimeSettingKey.SETTINGS_PANEL_BASE_LABELS_WIDTH_DIGITS` controls the width; this is a display size, not an input-length limit. Keep the `0 = No Label` hint immediately beside the field and put spare row space after the hint.
- PyQtAuto tab switching note: `@text:` selectors do not reliably target `QTabWidget` tabs; use `@class:QTabBar` click with `pos` (relative coords) and verify tab changes via `@class:QTabWidget` `currentIndex`.
- Manual-mode Save enablement validates only fields changed in the current dialog session; unchanged legacy invalid values in other editors do not block saving unrelated changes.
- Base labels also revalidates when Status Labels changes, even when the Base labels text is unchanged. `parse_base_labels` returns `(labels, include_no_label)` with `0` reserved for the existing No Label filter (including unknown/removed label names); only nonzero digits require matching draft status-label indexes. Mark invalid text with a red border and an explanatory tooltip, and disable Save until fixed. Autosave holds invalid pending Status Labels/Base labels changes until the pair is valid, then saves both before notifying listeners.
- `Shortcut.FILTER_BASE_LABELS` is grid-only, defaults to `Meta+\`, and is backfilled into older saved shortcut mappings. Preserve explicit empty shortcut values so clearing the binding remains disabled after reload. Resolve Base labels against current status-label indexes on each recall; never toggle those labels or clear folder/text filters.
- In manual mode, Save button stays non-default (no implicit Enter-submit behavior from other focused controls); enablement tracks changed-field validity.
- Status labels editor validation in `settings_panel/status_labels_editor.py` is live while typing: each label name must be non-empty and unique (case-insensitive), and invalid rows keep the red border until fixed. `get_value()` includes all draft rows, including empty names, so adding a blank row marks Settings dirty and blocks Save until the row is named or removed. Validate before persisting draft labels.
- In the Labels + Shortcuts tab, `Add Label` uses its natural button width and stays horizontally centered. It retains `NoFocus` policy so tab switches do not auto-focus it with the blue focus ring.
- Quit-time cleanup is split in two phases: `MainWindow.closeEvent` stays fast (state persistence only), while heavy teardown runs from `QApplication.aboutToQuit`.
- Metadata-save `QThreadPool`s (label shortcut saves and edit panel saves) are drained on quit with bounded wait semantics (`clear()` queued tasks, then `waitForDone()` up to `SHUTDOWN_TIMEOUT_S`) before DB connections are closed.
- On CPython 3.13, app startup patches `threading._DeleteDummyThreadOnDel.__del__` defensively to suppress a known interpreter-shutdown race (`_active_limbo_lock` becoming `None`) that can be triggered by Qt worker threads. Switched the pyproject.toml to 3.14.
