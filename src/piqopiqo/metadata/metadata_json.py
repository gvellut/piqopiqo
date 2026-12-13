"""The per-image-folder pq2meta.json format and atomic file writes."""

from __future__ import annotations

from datetime import datetime
import json
import math
import os
from pathlib import Path
import tempfile

from piqopiqo.keyword_utils import format_keywords, parse_keywords
from piqopiqo.metadata.db_fields import DBFields

METADATA_JSON_FILENAME = "pq2meta.json"
_TEXT_FIELDS = (
    DBFields.TITLE,
    DBFields.DESCRIPTION,
    DBFields.LABEL,
    *DBFields.MANUAL_LENS_FIELDS,
)


def metadata_to_json(metadata: dict) -> dict:
    """Export only stored editable values, without filling absent metadata."""
    record = {
        key: metadata[key] for key in _TEXT_FIELDS if metadata.get(key) is not None
    }
    date = metadata.get(DBFields.TIME_TAKEN)
    if date is not None:
        if isinstance(date, str):
            date = datetime.fromisoformat(date)
        record["datetime"] = date.isoformat()
    keywords = metadata.get(DBFields.KEYWORDS)
    if keywords is not None:
        record["keywords"] = parse_keywords(keywords)
    lat, lon = metadata.get(DBFields.LATITUDE), metadata.get(DBFields.LONGITUDE)
    if lat is not None and lon is not None:
        record["lat_lon"] = [float(lat), float(lon)]
    # Exported files must satisfy the same contract as imported files.
    metadata_from_json(record)
    return record


def metadata_from_json(record: object) -> dict:
    """Validate one sparse record and translate it to database fields."""
    if not isinstance(record, dict):
        raise ValueError("A photo's metadata must be an object.")
    changes = {}
    for key in _TEXT_FIELDS:
        if key in record:
            if not isinstance(record[key], str):
                raise ValueError(f"{key} must be a string.")
            changes[key] = record[key]
    if "datetime" in record:
        value = record["datetime"]
        if not isinstance(value, str) or not ("T" in value or " " in value):
            raise ValueError("datetime must be an ISO datetime string.")
        date = datetime.fromisoformat(value)
        if date.tzinfo is not None or date.microsecond:
            raise ValueError("datetime must have whole seconds and no timezone.")
        changes[DBFields.TIME_TAKEN] = date
    if "keywords" in record:
        keywords = record["keywords"]
        if not isinstance(keywords, list) or not all(
            isinstance(kw, str) for kw in keywords
        ):
            raise ValueError("keywords must be an array of strings.")
        changes[DBFields.KEYWORDS] = format_keywords(keywords)
    if "lat_lon" in record:
        pair = record["lat_lon"]
        if (
            not isinstance(pair, list)
            or len(pair) != 2
            or any(type(value) not in (int, float) for value in pair)
        ):
            raise ValueError("lat_lon must be an array of two numbers.")
        lat, lon = map(float, pair)
        if not (
            math.isfinite(lat)
            and math.isfinite(lon)
            and -90 <= lat <= 90
            and -180 <= lon <= 180
        ):
            raise ValueError("lat_lon is outside valid latitude/longitude ranges.")
        changes[DBFields.LATITUDE], changes[DBFields.LONGITUDE] = lat, lon
    return changes


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def read_metadata_json(
    folder: str, images: dict[str, dict]
) -> tuple[dict[str, dict], int]:
    """Validate the entire file before returning matched photo updates."""
    path = Path(folder) / METADATA_JSON_FILENAME
    with path.open(encoding="utf-8") as source:
        data = json.load(source, object_pairs_hook=_unique_object)
    if not isinstance(data, dict):
        raise ValueError("The JSON root must be an object keyed by image filenames.")
    updates = {}
    unmatched = 0
    for name, record in data.items():
        if (
            not name
            or name in (".", "..")
            or "/" in name
            or "\\" in name
            or "\0" in name
        ):
            raise ValueError(f"Invalid image filename: {name!r}")
        try:
            changes = metadata_from_json(record)
        except (ValueError, TypeError, OverflowError) as exc:
            raise ValueError(f"{name}: {exc}") from exc
        if name not in images:
            unmatched += 1
        elif changes:
            updates[str(Path(folder) / name)] = changes
    return updates, unmatched


def save_metadata_json(folder: str, images: dict[str, dict], *, indent: int) -> None:
    """Replace a folder snapshot only after the complete file has been written."""
    data = {
        name: metadata_to_json(metadata) for name, metadata in sorted(images.items())
    }
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=folder,
            prefix=f".{METADATA_JSON_FILENAME}.",
            suffix=".tmp",
            delete=False,
        ) as output:
            temporary_path = Path(output.name)
            json.dump(data, output, ensure_ascii=False, indent=indent, allow_nan=False)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary_path, Path(folder) / METADATA_JSON_FILENAME)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
