"""Generate Viewpoint model-pack assets for KnoxMap's wall sign sprites."""
from __future__ import annotations

import hashlib
from pathlib import Path
import shutil

from PIL import Image

# Viewpoint OBJ coordinates are square-centred: X/Y along the ground and Z up
# (one storey is three world units). North and west walls lie at -0.5.
WALL = -0.5
STANDOFF = 0.12
THICKNESS = 0.025
TOP = 2.19
BOTTOM = TOP - 35 / 64
PACK_FOLDER = "knoxmap-viewpoint-signs"
LUA_NAME = "KnoxMap_ViewpointSigns.lua"


def _texture(board, direction, width, position):
    """Two outward-facing sign sections, one per side of the wall.

    The lettering on a series of tiles must read left-to-right from each
    side. The opposite side thus uses the opposite section of the same
    sign, with its own UV orientation rather than mirrored lettering.
    """
    # Viewpoint's rendered horizontal axes are opposite the OBJ camera
    # convention used for winding. Reverse the section order across tiles.
    face_index = position if direction == "N" else width - position - 1
    atlas = Image.new("RGBA", (256, 64), "#26343a")
    for start, section in ((8, face_index), (136, width - face_index - 1)):
        segment = board.crop((64 * section, 0, 64 * (section + 1), board.height))
        atlas.paste(segment, (start, 8))
        # A horizontal gutter filled with edge pixels keeps texture filtering
        # between tiles from sampling the other side of the sign.
        atlas.paste(segment.crop((0, 0, 1, segment.height)).resize((8, segment.height)),
                    (start - 8, 8))
        atlas.paste(segment.crop((63, 0, 64, segment.height)).resize((8, segment.height)),
                    (start + 64, 8))
    return atlas


def _mesh(direction, height):
    """Two thin wall-mounted panels, with a square-wide rectangular face."""
    lines = ["mtllib board.mtl", "usemtl m"]
    vertices = []
    texcoords = []
    faces = []

    def quad(points, uv):
        start = len(vertices) + 1
        vertices.extend(points)
        texcoords.extend(uv)
        # Counter-clockwise from outside, triangulated for simple OBJ readers.
        faces.extend(((start, start+1, start+2), (start, start+2, start+3)))

    def point(along, depth, z):
        return (along, depth, z) if direction == "N" else (depth, along, z)

    def tex_rect(x):
        # Viewpoint renders the OBJ's apparent left/right in reverse.
        # Flip U only; winding, normals and vertical orientation stay intact.
        return (((x+64)/256, 1-(8+height)/64), (x/256, 1-(8+height)/64),
                (x/256, 1-8/64), ((x+64)/256, 1-8/64))

    edge_uv = [(.45, .05)] * 4
    for side, x in ((1, 8), (-1, 136)):
        face = WALL + side * STANDOFF
        back = face - side * THICKNESS
        # Looking at the north wall from +Y, screen-right is -X.
        # Looking at the west wall from +X, screen-right is +Y.
        right = side * (-1 if direction == "N" else 1)
        left = -.5 * right
        right = .5 * right
        front = [point(left,face,BOTTOM), point(right,face,BOTTOM),
                 point(right,face,TOP), point(left,face,TOP)]
        rear = [point(left,back,BOTTOM), point(right,back,BOTTOM),
                point(right,back,TOP), point(left,back,TOP)]
        quad(front, tex_rect(x))
        quad(list(reversed(rear)), edge_uv)
        for i in range(4):
            j = (i+1) % 4
            quad([front[j], front[i], rear[i], rear[j]], edge_uv)

    lines.extend("v %.6f %.6f %.6f" % vertex for vertex in vertices)
    lines.extend("vt %.6f %.6f" % uv for uv in texcoords)
    lines.extend("f " + " ".join(f"{i}/{i}" for i in face) for face in faces)
    return "\n".join(lines) + "\n"


def _write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")


def write_model_pack(mod_root, sheets):
    """Write an optional companion model pack in the map mod's common media.

    The Lua entry point is guarded, so the generated map still runs normally
    on a vanilla PZ client without Viewpoint.
    """
    from .indoor_signs import _board

    mod_root = Path(mod_root)
    mod_id = mod_root.name
    media = mod_root / "common" / "media"
    folder = media / PACK_FOLDER
    manifest = folder / "package.properties"
    loader = media / "lua" / "client" / LUA_NAME
    if not sheets:
        if folder.is_dir():
            shutil.rmtree(folder)
        loader.unlink(missing_ok=True)
        return 0

    pack_id = "knoxmap-indoor-" + hashlib.sha256(mod_id.encode("utf-8")).hexdigest()[:10]
    records = [f"id={pack_id}", "name=KnoxMap indoor signs", "version=1"]
    count = 0
    sprites = set()
    for sheet, (name, kind, direction, width) in sorted(sheets.items()):
        board = _board(name, kind, width)
        for index in range(width):
            sprite = f"{sheet}_{index}"
            sprites.add(sprite)
            model_dir = folder / "models" / sprite
            model_dir.mkdir(parents=True, exist_ok=True)
            _texture(board, direction, width, index).save(model_dir / "board.png")
            _write(model_dir / "board.obj", _mesh(direction, board.height))
            _write(model_dir / "board.mtl", "newmtl m\nKd 1 1 1\nmap_Kd board.png\n")
            records.extend((f"model.{sprite}=models/{sprite}/board.obj",
                            f"bind.{sprite}={sprite},0,0,0,0,1"))
            count += 1
    _write(manifest, "\n".join(records) + "\n")
    # A reinstall can remove or resize signs. Keep the Workshop payload in
    # sync with the manifest, rather than accumulating obsolete model files.
    for model_dir in (folder / "models").glob("knoxsign_*"):
        if model_dir.is_dir() and model_dir.name not in sprites:
            shutil.rmtree(model_dir)
    write_loader(loader, mod_id, PACK_FOLDER, "Signs")
    return count


def write_loader(loader, mod_id, folder, label):
    from .worldmap import lua_string
    # Viewpoint exposes ModelPacks.register(mod ID, relative manifest path).
    # Retry at boot/start because the Java class can become visible later.
    lua = (
        "local loaded = false\n"
        "local function registerPack()\n"
        "    if loaded or not Viewpoint or not Viewpoint.ModelPacks then return end\n"
        f"    local ok, result = pcall(Viewpoint.ModelPacks.register, {lua_string(mod_id)}, "
        f"{lua_string('media/' + folder + '/package.properties')})\n"
        "    if ok and result then loaded = true end\n"
        f"    if not ok then print('[KnoxMap {label}] ' .. tostring(result)) end\n"
        "end\n"
        "Events.OnGameBoot.Add(registerPack)\n"
        "Events.OnGameStart.Add(registerPack)\n"
        "registerPack()\n"
    )
    _write(loader, lua)
