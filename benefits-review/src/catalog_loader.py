"""Resolve and load the configured datapoint prompt catalog."""

from __future__ import annotations

import json
from pathlib import Path


_CATALOG_FILENAMES = {
    "standard": "datapoints_catalog.json",
    "simplified": "datapoints_catalog_simplified.json",
}


def catalog_candidates(mode: str, configured_path: str = "") -> list[Path]:
    """Return catalog locations without falling back to a different prompt mode."""
    project_root = Path(__file__).resolve().parent.parent
    if configured_path:
        path = Path(configured_path)
        return [path if path.is_absolute() else project_root / path]

    filename = _CATALOG_FILENAMES[mode]
    return [
        project_root / "data" / "catalog" / filename,
        Path("/app/data/catalog") / filename,
    ]


def load_catalog(mode: str, configured_path: str = "") -> tuple[list[dict], str, str]:
    """Load one configured catalog and return items, version, and source path."""
    if mode not in _CATALOG_FILENAMES:
        raise ValueError(f"Unsupported catalog mode: {mode}")

    candidates = catalog_candidates(mode, configured_path)
    path = next((candidate for candidate in candidates if candidate.is_file()), None)
    if path is None:
        locations = ", ".join(str(candidate) for candidate in candidates)
        raise FileNotFoundError(
            f"Catalog for mode {mode!r} was not found. Checked: {locations}"
        )

    with path.open(encoding="utf-8") as stream:
        raw = json.load(stream)
    if isinstance(raw, dict) and "items" in raw:
        items = raw["items"]
        version = str(raw.get("catalog_version", ""))
    elif isinstance(raw, list):
        items = raw
        version = "legacy-flat"
    else:
        raise ValueError(f"Catalog has an unsupported structure: {path}")
    if not items:
        raise ValueError(f"Catalog contains no datapoints: {path}")
    return items, version, str(path)