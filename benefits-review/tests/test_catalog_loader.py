"""Tests for explicit Standard and Simplified prompt catalog selection."""

import json
import tempfile
import unittest
from pathlib import Path

from src.catalog_loader import catalog_candidates, load_catalog


class CatalogLoaderTests(unittest.TestCase):
    def test_configured_catalog_path_is_loaded(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "custom.json"
            path.write_text(
                json.dumps({
                    "catalog_version": "glb-v2-simplified",
                    "items": [{"comparison_key": "key-1"}],
                }),
                encoding="utf-8",
            )

            items, version, source = load_catalog("simplified", str(path))

        self.assertEqual(items[0]["comparison_key"], "key-1")
        self.assertEqual(version, "glb-v2-simplified")
        self.assertEqual(source, str(path))

    def test_modes_resolve_to_distinct_catalogs(self):
        standard = catalog_candidates("standard")[0]
        simplified = catalog_candidates("simplified")[0]

        self.assertEqual(standard.name, "datapoints_catalog.json")
        self.assertEqual(simplified.name, "datapoints_catalog_simplified.json")

    def test_missing_simplified_catalog_does_not_fall_back_to_standard(self):
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "missing.json"

            with self.assertRaises(FileNotFoundError):
                load_catalog("simplified", str(missing))