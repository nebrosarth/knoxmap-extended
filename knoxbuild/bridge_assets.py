"""One procedural steel kit for isometric PZ sprites and Viewpoint meshes."""
import hashlib
import io
import os
from pathlib import Path
import re
import shutil

import numpy as np
from PIL import Image, ImageDraw

from .indoor_signs import _i, _string
from .viewpoint_signs import _write, write_loader

COLOURS = {"r": (184, 49, 37), "b": (46, 99, 144), "g": (51, 112, 93),
           "s": (96, 116, 128)}
SPRITE = re.compile(rb"knoxbridge_[rbgs](?:[rtv][0-9a-e]{2}|b[0-9a-f]{4})_[0-9]+")
FOLDER = "knoxmap-viewpoint-bridges"


def _members(code, index):
    """Beam end points in square-centred OBJ coordinates, section and finish."""
    kind = code[1]
    if kind == "b":
        dx, dy = (int(code[2:4], 16) - 32) / 2, (int(code[4:], 16) - 32) / 2
    else:
        dx, dy = int(code[2], 16) - 7, int(code[3], 16) - 7

    def point(t, z):
        return np.array([dx * t, dy * t, z], dtype=float)

    if kind == "r":
        # Concrete kerb, steel crash barrier, two posts and a cap rail.
        yield point(0, .13), point(1, .13), .26, 1
        for t in (0, .5):
            yield point(t, .2), point(t, 1.12), .105, 2
        yield point(0, .64), point(1, .64), .16, 2
        yield point(0, 1.12), point(1, 1.12), .105, 0
    elif kind == "v":
        yield point(0, 0), point(0, 3), .22, 0
        yield point(0, .04), point(0, .22), .32, 0
    elif kind == "b":
        yield point(0, index / 2 + 2.55), point(1, index / 2 + 2.55), .32, 0
    else:
        offset, slope = divmod(index, 9)
        z = offset / 2
        end = z + (slope - 4) / 2
        # Two box chords with a triangular web and bolted joint collars.
        yield point(0, 0), point(0, z + 2.6), .23, 0
        for h in (.28, 2.55):
            yield point(0, z + h), point(1, end + h), .32, 0
            yield point(0, z + h - .21), point(0, z + h + .21), .42, 0
        apex = point(.5, (z + end) / 2 + 2.55)
        yield point(0, z + .28), apex, .16, 0
        yield apex, point(1, end + .28), .16, 0


def _projected_members(code, index):
    """Keep the triangular web inside the chords at chunk seams."""
    for start, end, size, material in _members(code, index):
        axis = end - start
        # A neighbouring chunk may paint over the end of a long panel.
        # Only the longitudinal chords and rails can run through a post.
        if code[1] in ("t", "r") and max(abs(axis[0]), abs(axis[1])) > 0:
            length = np.linalg.norm(axis[:2])
            if code[1] == "t" and size < .2:
                # Seat the diagonals inside the box chords.
                inset = axis * (.12 / np.linalg.norm(axis))
                start = start + inset
                end = end - inset
            else:
                extension = axis * (min(1.1, length * .35) / length)
                start = start - extension
                end = end + extension
        yield start, end, size, material


def _faces(code, index, *, isometric=False):
    members = _projected_members if isometric else _members
    for start, end, size, material in members(code, index):
        axis = end - start
        right = np.cross(axis, [0, 0, 1] if axis[0] or axis[1] else [0, 1, 0])
        right *= size / (2 * np.linalg.norm(right))
        up = np.cross(axis / np.linalg.norm(axis), right)
        offsets = [-right - up, right - up, right + up, -right + up]
        front = start + offsets
        back = end + offsets
        yield front[::-1], material
        yield back, material
        for i in range(4):
            yield np.array([front[i-1], front[i], back[i], back[i-1]]), material


def panel_art(code, index, model=None):
    # Both views use exactly the same joints, including the slope at panel ends.
    palette = [COLOURS[code[0]], (158, 153, 140), (113, 121, 126)]
    obj = ["mtllib steel.mtl", "usemtl m"]
    polygons = []
    for i, (face, material) in enumerate(_faces(code, index)):
        obj.extend("v %.5f %.5f %.5f" % tuple(v) for v in face)
        obj.extend(f"vt {(material + u) / 3:.5f} {v}" for u, v in
                   ((.1, .1), (.9, .1), (.9, .9), (.1, .9)))
        a = i * 4 + 1
        for triangle in ((a, a+1, a+2), (a, a+2, a+3)):
            obj.append("f " + " ".join(f"{j}/{j}" for j in triangle))
    for face, material in _faces(code, index, isometric=True):
        normal = np.cross(face[1] - face[0], face[2] - face[0])
        if normal.sum() <= 0:
            continue
        normal /= np.linalg.norm(normal)
        shade = .8 + normal @ [-.15, .12, .31]
        colour = tuple(min(255, round(v * shade)) for v in palette[material])
        points = [(64 + 64*(x-y), 224 + 32*(x+y) - 64*z) for x, y, z in face]
        polygons.append((face.sum(), points, colour))
    if model is not None:
        texture = Image.new("RGB", (48, 16))
        for k, colour in enumerate(palette):
            texture.paste(colour, (k * 16, 0, k * 16 + 16, 16))
        texture.save(model / "steel.png")
        _write(model / "steel.mtl", "newmtl m\nKd 1 1 1\nmap_Kd steel.png\n")
        _write(model / "steel.obj", "\n".join(obj) + "\n")

    # A panel can project past its anchor. PZ stores signed offsets relative
    # to the usual 128x256 tile, independently of the atlas rectangle.
    xs, ys = zip(*(p for _, points, _ in polygons for p in points))
    left, top = int(min(xs)) - 2, int(min(ys)) - 2
    size = int(max(xs)) - left + 3, int(max(ys)) - top + 3
    frame = Image.new("RGBA", (size[0]*2, size[1]*2))
    draw = ImageDraw.Draw(frame)
    for _, points, colour in sorted(polygons, key=lambda p: p[0]):
        draw.polygon([((x-left)*2, (y-top)*2) for x, y in points], colour)
    return frame.resize(size, Image.Resampling.LANCZOS), left, top


def _write_pages(pack, frames):
    # Shelf-pack variable-size panels, with a transparent gutter for filtering.
    with pack.open("wb") as file:
        file.write(b"PZPK" + _i(1, 0))
        page = 0
        while frames:
            atlas = Image.new("RGBA", (1024, 1024))
            entries = []
            x = y = row = 0
            while frames:
                name, image, left, top = frames[-1]
                w, h = image.size
                if max(w, h) > 1024:
                    raise ValueError(f"Oversize bridge panel {name}")
                if x + w > 1024:
                    y += row + 2
                    x = row = 0
                if y + h > 1024:
                    break
                atlas.paste(image, (x, y))
                entries.append(_string(name) + _i(x, y, w, h, left, top, 128, 256))
                frames.pop()
                x += w + 2
                row = max(row, h)
            file.write(_string(f"{pack.stem}_{page}") + _i(len(entries), 0))
            file.writelines(entries)
            png = io.BytesIO()
            atlas.save(png, format="PNG")
            file.write(_i(png.tell()) + png.getvalue())
            page += 1
        file.seek(8)
        file.write(_i(page))


def write_distant_bridges(project, destination):
    """Export the structural members anchored to each actual map square."""
    import json
    import struct
    from knoxbuild.placement import project_origin

    project = Path(project)
    source = project / f"{project.name}_structures.json"
    if not source.exists():
        return
    rows = json.loads(source.read_text(encoding="utf-8")).get("tiles", ())
    panels = [row for row in rows if row[4].startswith("knoxbridge_")]
    if not panels:
        return
    origin_cell = project_origin(str(project), project.name)
    if origin_cell is None:
        raise ValueError("Build the map before exporting bridge geometry.")
    ox, oy = (v * 300 for v in origin_cell)
    with destination.open("wb") as stream:
        stream.write(b"KBL1")
        # Sample a painted steel pixel from an existing atlas page per colour.
        # The distant mesh can share that page without loading OBJ materials.
        rails = {}
        for *_, tile in panels:
            code = tile.split("_")[1]
            if code[1] == "r":
                rails.setdefault(code[0], code)
        stream.write(bytes([len(rails)]))
        for colour, code in sorted(rails.items()):
            image, left, top = panel_art(code, 0)
            pixels = np.asarray(image, dtype=int)
            error = np.sum((pixels[:, :, :3] - COLOURS[colour]) ** 2, axis=2)
            error[pixels[:, :, 3] < 254] = 1000000
            y, x = np.unravel_index(error.argmin(), error.shape)
            stream.write(struct.pack(">4sHH", code.encode("ascii"), x, y))
        for x, y, level, _, tile in panels:
            _, code, number = tile.split("_")
            index = int(number)
            # One cap rail per panel at distance. Keep the whole arch silhouette.
            for a, b, size, material in _members(code, index):
                if material or size > .4 or (code[1] == "v" and size > .25) or code[0] not in rails:
                    continue
                origin = np.array([ox + x + .5, oy + y + .5, level * 3])
                stream.write(struct.pack(">c7f", code[0].encode("ascii"),
                                         *(origin + a), *(origin + b), max(.24, size)))


def package_bridges(mod_root, cells):
    names = set()
    for path in cells:
        if str(path).endswith(".lotheader"):
            names.update(m.decode("ascii") for m in SPRITE.findall(Path(path).read_bytes()))
    mod = Path(mod_root)
    media = mod / "common/media"
    folder = media / FOLDER
    loader = media / "lua/client/KnoxMap_ViewpointBridges.lua"
    key = hashlib.sha256(mod.name.encode()).hexdigest()[:10]
    pack = media / "texturepacks" / f"knoxmap_bridges_{key}.pack"
    defs = media / (pack.stem + ".tiles")
    if folder.is_dir():
        shutil.rmtree(folder)
    if not names:
        for path in (pack, defs, loader):
            path.unlink(missing_ok=True)
        return ""
    records = [f"id=knoxmap-bridges-{key}", "name=KnoxMap bridges", "version=1"]
    frames = []
    sheets = {}
    for name in sorted(names):
        sheet, index = name.rsplit("_", 1)
        index = int(index)
        sheets[sheet] = max(sheets.get(sheet, 0), index + 1)
        model = folder / "models" / name
        model.mkdir(parents=True)
        frames.append((name, *panel_art(sheet.split("_")[1], index, model)))
        records.extend((f"model.{name}=models/{name}/steel.obj",
                        f"bind.{name}={name},0,0,0,0,1"))
    pack.parent.mkdir(parents=True, exist_ok=True)
    _write_pages(pack, sorted(frames, key=lambda f: f[1].height))
    with defs.open("wb") as file:
        file.write(b"tdef" + _i(1, len(sheets)))
        for number, (sheet, count) in enumerate(sheets.items(), 1):
            file.write(f"{sheet}\n{sheet}.png\n".encode("ascii"))
            file.write(_i(count, 1, number, count))
            # Collision belongs to the underlying vanilla railings alone.
            file.write((_i(1) + b"MaterialType\nMetal_Large\n") * count)
    _write(folder / "package.properties", "\n".join(records) + "\n")
    write_loader(loader, mod.name, FOLDER, "Bridges")
    tile_id = int(os.getenv("KNOXMAP_BRIDGE_TILEDEF_ID", 4000 + int(key, 16) % 2000))
    return f"pack={pack.stem}\ntiledef={pack.stem} {tile_id}\n"
