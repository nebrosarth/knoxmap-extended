"""Check the configured local indoor survey files, without generating a map."""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from shapely.geometry import Polygon, mapping
from shapely.ops import unary_union

from generator.local_indoor import _documents, _records, attach_plans, load_local_labels


def main() -> int:
    outlines = defaultdict(list)
    for document in _documents():
        props = document.get("properties") or {}
        if not isinstance(props, dict) or not props.get("plan") or not isinstance(props.get("floors"), list):
            continue
        for record in _records(document["features"], str(props["plan"]), areas=True):
            if record["role"] == "outline" and record["level"] == "1":
                outlines[record["plan"]].append(Polygon(record["ring"], record["holes"]).buffer(0))

    if not outlines:
        print("No configured indoor surveys with a ground-floor outline.")
        return 1
    features = []
    for plan, polygons in sorted(outlines.items()):
        features.append({"type": "Feature", "geometry": mapping(unary_union(polygons)),
                         "properties": {"name": plan, "rooms": [{"level": "0", "room": "office"}]}})
    attach_plans(features)
    failures = 0
    for feature in features:
        props = feature["properties"]
        mapped = [room for room in props["rooms"] if room.get("plan") == props["name"]]
        ok = bool(mapped) and {"level": "0", "room": "office"} in props["rooms"]
        failures += not ok
        levels = sorted({int(room["level"]) for room in mapped})
        print(f"[{'PASS' if ok else 'FAIL'}] {props['name']}: {len(mapped)} areas, levels {levels}")
    labels = load_local_labels()
    print(f"{len(labels)} optional POI labels")
    return int(bool(failures))


if __name__ == "__main__":
    sys.exit(main())
