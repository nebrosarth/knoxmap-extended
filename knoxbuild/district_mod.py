"""Compile the district sidecar into a self-contained B42 Lua module."""
from __future__ import annotations

import json
import re
from pathlib import Path

from .districts import ROOMS
from .worldmap import lua_string


def _lua(value):
    if isinstance(value, dict):
        return "{" + ",".join(f"[{_lua(k)}]={_lua(v)}" for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "{" + ",".join(map(_lua, value)) + "}"
    if isinstance(value, str):
        return lua_string(value)
    return str(int(value))


def _batches(lines):
    # Limit constants per function for the game's Lua compiler on city-sized maps.
    for i, line in enumerate(lines):
        if i % 100 == 0:
            yield "do local function batch()"
        yield line
        if i % 100 == 99 or i + 1 == len(lines):
            yield "end batch() end"


def package(project_dir, mod_root, mod_id, folder, origin):
    safe = re.sub(r"[^A-Za-z0-9_]", "_", mod_id) or "map"
    lua = Path(mod_root) / "common/media/lua"
    runtime = lua / "shared/KnoxMap" / f"KnoxDistricts_{safe}.lua"
    maps = lua / "client/KnoxMap" / f"KnoxDistrictMaps_{safe}.lua"
    for path in (runtime, maps):
        path.unlink(missing_ok=True)
    source = next(iter(sorted(Path(project_dir).glob("*_districts.json"))), None)
    if not source:
        return 0
    data = json.loads(source.read_text(encoding="utf-8"))
    cfg = data["settings"]
    if not data["sites"] or not any(v for k, v in cfg.items() if k != "density"):
        return 0
    ox, oy = origin
    header = [
        f"local module = {_lua('KnoxDistricts_' + mod_id)}",
        f"local cfg = {_lua(cfg)}",
        f"local roomGroups = {_lua(ROOMS)}",
        f"local left, top, width, height = {ox},{oy},{data['width']},{data['height']}",
    ]
    rows, marks = [], []
    for site in data["sites"]:
        x, y = site["x"] + ox, site["y"] + oy
        ax, ay = site["anchor"][0] + ox, site["anchor"][1] + oy
        ident = f"{x}_{y}"
        floors = {f["z"]: [f["risk"], f["boxes"]] for f in site["floors"]}
        row = dict(id=ident, x=x, y=y, w=site["w"], h=site["h"],
                   peak=site["peak"], radius=site["radius"], floors=floors,
                   awards=site["awards"])
        if site["cache"] == "map":
            key = _lua(f"Knox_{safe}_{ident}")
            rows.append(f"stash({key},{ax},{ay})")
            marks.append(f"mark({key},{ax},{ay})")
        elif site["cache"] == "note":
            row["note"] = [ax, ay]
        rows.append(f"add({_lua(row)})")
    template = Path(__file__).with_name("lua") / "districts.lua"
    body = template.read_text(encoding="utf-8").replace("-- GENERATED SITES", "\n".join(_batches(rows)))
    runtime.parent.mkdir(parents=True, exist_ok=True)
    runtime.write_text("\n".join(header + [body]), encoding="ascii")
    if marks:
        maps.parent.mkdir(parents=True, exist_ok=True)
        maps.write_text('require "ISUI/Maps/ISMapDefinitions"\n'
                        + f"local directory = {_lua('media/maps/' + folder)}\n" + """
local function mark(id,x,y)
    LootMaps.Init[id] = function(ui)
        MapUtils.initDirectoryMapData(ui, directory)
        MapUtils.initDefaultStyleV3(ui)
        ui.javaObject:getAPIv1():setBoundsInSquares(x-300,y-300,x+299,y+299)
        MapUtils.overlayPaper(ui)
    end
end
""" + "\n".join(_batches(marks)) + "\n", encoding="ascii")
    return len(data["sites"])
