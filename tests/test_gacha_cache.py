"""Verify catalog caching preserves reload and fresh-result behavior."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

import json
import os
import sys
import tempfile

sys.path.insert(0, str(ROOT))
from app import gacha  # noqa: E402 — project root must be added before importing app


original_file = os.environ.get("GACHA_FILE")
original_resolver = gacha.resolve_image
try:
    with tempfile.TemporaryDirectory(prefix="jvgacha_cache_") as tmp:
        path = Path(tmp) / "gacha.json"

        def write_catalog(case_name: str, item_name: str) -> None:
            path.write_text(
                json.dumps({
                    "cases": [{
                        "id": "cache-test-case",
                        "name": case_name,
                        "pull_cost": 100,
                        "items": [{
                            "id": "cache-test-item",
                            "name": item_name,
                            "weight": 1,
                            "coin": 10,
                        }],
                    }],
                }),
                encoding="utf-8",
            )

        os.environ["GACHA_FILE"] = str(path)
        write_catalog("Before", "Item before")
        counter = {"count": 0}

        def counted_resolver(*args, **kwargs):
            counter["count"] += 1
            return original_resolver(*args, **kwargs)

        gacha.resolve_image = counted_resolver
        first = gacha.load_cases()
        assert first[0].name == "Before"
        first[0].items[0].name = "mutated caller copy"

        second = gacha.load_cases()
        assert second[0].items[0].name == "Item before"
        assert counter["count"] == 2

        write_catalog("After update", "Item after update")
        updated = gacha.load_cases()
        assert updated[0].name == "After update"
        assert updated[0].items[0].name == "Item after update"
        assert counter["count"] == 4
finally:
    gacha.resolve_image = original_resolver
    if original_file is None:
        os.environ.pop("GACHA_FILE", None)
    else:
        os.environ["GACHA_FILE"] = original_file

print(">>> GACHA CATALOG CACHE TEST PASS")
