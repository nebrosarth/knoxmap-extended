"""Generate plain-text shop fascia sprites and package B42 tile assets.

Sprite names are derived from the artwork, so workers, the TBX compiler and
the map packager can agree without a shared registry or hardcoded shop names.
"""

from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path
import struct
import xml.etree.ElementTree as ET

from PIL import Image, ImageDraw, ImageFont

PREFIX = "knoxsign_"
PACK = "knoxmap_indoor_signs"
# Tile numbers can be overridden when packaging alongside another tile mod.
DEFAULT_TILEDEF_MIN = 6000
DEFAULT_TILEDEF_COUNT = 2000
PANEL_HEIGHT = 35

PALETTES = {
    "grocery": ("#8e292f", "#fff3e1"),
    "pharmacy": ("#246b48", "#f0fff2"),
    "giftstore": ("#744a73", "#fff4ee"),
    "electronicsstore": ("#215474", "#f2fbff"),
    "clothingstore": ("#34383f", "#fff7e6"),
    "gardenstore": ("#58704b", "#fff4dc"),
    "restaurantdining": ("#89532d", "#fff4db"),
    "cafe": ("#86583a", "#fff6df"),
}


def sheet_name(name, kind, direction, width):
    key = repr((name, kind, direction, width)).encode("utf-8")
    return PREFIX + hashlib.sha256(key).hexdigest()[:20]


def sign_sheet(sign):
    return sheet_name(sign.name, sign.kind, sign.edges[0][2], len(sign.edges))


def sign_tiles(sign):
    """Tile order follows the actual wall's increasing coordinate."""
    sheet = sign_sheet(sign)
    count = len(sign.edges)
    return [f"{sheet}_{i:03d}" for i in range(count)]


def _font(size):
    # DejaVu Sans is present on most Linux installations. Arial supports the
    # same scripts on Windows. Do not silently substitute missing glyphs.
    fonts = (
        "DejaVuSans-Bold.ttf",
        r"C:\Windows\Fonts\arialbd.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    )
    for candidate in fonts:
        try:
            return ImageFont.truetype(candidate, size)
        except OSError:
            continue
    raise OSError("Install DejaVu Sans or Arial Bold to generate indoor sign textures")


def _board(name, kind, width):
    color, ink = PALETTES.get(kind, ("#38595c", "#fff5e0"))
    image = Image.new("RGBA", (64 * width, PANEL_HEIGHT))
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, image.width - 1, PANEL_HEIGHT - 1), fill="#26343a")
    draw.rectangle((2, 2, image.width - 3, PANEL_HEIGHT - 3), fill=color)
    draw.line((2, 2, image.width - 3, 2), fill="#e1d3b5")
    draw.line((2, PANEL_HEIGHT - 3, image.width - 3, PANEL_HEIGHT - 3), fill="#192c30")
    # Keep the actual store name. Long names on a one-tile frontage are
    # compressed to fit instead of being clipped or replaced.
    font = _font(23)
    bounds = font.getbbox(name)
    text = Image.new("RGBA", (max(1, bounds[2] - bounds[0] + 2), max(1, bounds[3] - bounds[1] + 2)))
    ImageDraw.Draw(text).text((1 - bounds[0], 1 - bounds[1]), name, font=font, fill=ink)
    ratio = min(1, (image.width - 8) / text.width, (PANEL_HEIGHT - 10) / text.height)
    text = text.resize(
        (max(1, round(text.width * ratio)), max(1, round(text.height * ratio))),
        Image.Resampling.LANCZOS,
    )
    image.alpha_composite(
        text, ((image.width - text.width) // 2, (PANEL_HEIGHT - text.height) // 2)
    )
    return image


def sprites(name, kind, direction, width):
    """128x256 full PZ tile frames. North and west use opposite slopes."""
    board = _board(name, kind, width)
    for position in range(width):
        segment = position if direction == "N" else width - position - 1
        face = board.crop((segment * 64, 0, (segment + 1) * 64, PANEL_HEIGHT))
        frame = Image.new("RGBA", (128, 256))
        x0 = 64 if direction == "N" else 0
        for column in range(64):
            y = 52 + (column // 2 if direction == "N" else (63 - column) // 2)
            frame.paste(face.crop((column, 0, column + 1, PANEL_HEIGHT)), (x0 + column, y))
        yield frame


def _i(*values):
    return struct.pack("<" + "i" * len(values), *values)


def _string(s):
    data = s.encode("ascii")
    return _i(len(data)) + data


def write_pack(path, sheets):
    """PZPK v1 pack; a page contains at most sixteen full frames."""
    frames = [
        (f"{sheet}_{index}", im)
        for sheet, (name, kind, direction, width) in sheets.items()
        for index, im in enumerate(sprites(name, kind, direction, width))
    ]
    with open(path, "wb") as file:
        file.write(b"PZPK" + _i(1, (len(frames) + 15) // 16))
        for start in range(0, len(frames), 16):
            page = frames[start : start + 16]
            atlas = Image.new("RGBA", (512, 1024))
            file.write(_string(f"{Path(path).stem}_{start // 16}") + _i(len(page), 0))
            for i, (name, image) in enumerate(page):
                x, y = i % 4 * 128, i // 4 * 256
                atlas.paste(image, (x, y))
                file.write(_string(name) + _i(x, y, 128, 256, 0, 0, 128, 256))
            png = io.BytesIO()
            atlas.save(png, format="PNG")
            file.write(_i(len(png.getvalue())) + png.getvalue())


def write_tiledefs(path, sheets):
    """B42 tdef v1 stream. Each sheet has only decorative attached sprites."""
    if len(sheets) > 512:
        raise ValueError("Too many unique indoor sign sheets in one map (512 maximum)")
    with open(path, "wb") as file:
        file.write(b"tdef" + _i(1, len(sheets)))
        for index, (sheet, (_, _, direction, width)) in enumerate(sheets.items()):
            file.write((sheet + "\n" + sheet + ".png\n").encode("ascii"))
            file.write(_i(width, 1, index + 1, width))
            properties = ("attached" + direction, "", "MaterialType", "Metal_Large")
            for _ in range(width):
                file.write(_i(len(properties) // 2))
                file.write(("\n".join(properties) + "\n").encode("ascii"))


def compiled_sign_ids(header_files):
    """Only sign sprites that actually occur in the supplied compiled cells."""
    import re

    found = set()
    for path in header_files:
        if str(path).endswith(".lotheader"):
            found.update(
                m.decode("ascii")
                for m in re.findall(rb"knoxsign_[0-9a-f]{20}_[0-9]+", Path(path).read_bytes())
            )
    return found


def package_signs(project_dir, mod_root, header_files):
    """Write the pack for signs referenced by compiled map cells."""
    found = compiled_sign_ids(header_files)
    media = Path(mod_root) / "common" / "media"
    pack_name = PACK + "_" + hashlib.sha256(Path(mod_root).name.encode("utf-8")).hexdigest()[:10]
    pack = media / "texturepacks" / (pack_name + ".pack")
    definitions = media / (pack_name + ".tiles")
    from .viewpoint_signs import write_model_pack
    if not found:
        write_model_pack(mod_root, {})
        for path in (pack, definitions):
            path.unlink(missing_ok=True)
        return ""
    sheets = survey_signs(project_dir, found)
    missing = found - {f"{sheet}_{i}" for sheet, (_, _, _, w) in sheets.items() for i in range(w)}
    missing -= {f"{sheet}_{i:03d}" for sheet, (_, _, _, w) in sheets.items() for i in range(w)}
    if missing:
        raise ValueError(
            f"{len(missing)} compiled indoor sign tiles do not have TBX metadata; rebuild the map"
        )
    sheets = dict(sorted(sheets.items()))
    pack.parent.mkdir(parents=True, exist_ok=True)
    write_pack(pack, sheets)
    write_tiledefs(definitions, sheets)
    write_model_pack(mod_root, sheets)
    default_id = DEFAULT_TILEDEF_MIN + int(pack_name[-10:], 16) % DEFAULT_TILEDEF_COUNT
    tiledef_id = int(os.getenv("KNOXMAP_SIGN_TILEDEF_ID", default_id))
    return f"pack={pack_name}\ntiledef={pack_name} {tiledef_id}\n"


def survey_signs(project_dir, found=None):
    """Read the artwork metadata stored next to each TBX furniture definition."""
    if found is not None and not found:
        return {}
    sheets = {}
    for path in sorted((Path(project_dir) / "buildings").glob("*.tbx")):
        data = path.read_bytes()
        if PREFIX.encode("ascii") not in data:
            continue
        for item in ET.fromstring(data).findall("furniture"):
            name = item.get("knoxmapSign")
            if name is None:
                continue
            kind = item.get("knoxmapKind")
            direction = item.get("knoxmapDirection")
            width = int(item.get("knoxmapWidth"))
            sheet = sheet_name(name, kind, direction, width)
            if found is None or any(f"{sheet}_{i}" in found or f"{sheet}_{i:03d}" in found
                                    for i in range(width)):
                sheets[sheet] = (name, kind, direction, width)
    return dict(sorted(sheets.items()))


def sign_image(spec):
    """Full tilesheet (also used by the local map preview)."""
    sheet = Image.new("RGBA", (128 * spec[3], 256))
    for i, frame in enumerate(sprites(*spec)):
        sheet.paste(frame, (i*128, 0))
    return sheet
