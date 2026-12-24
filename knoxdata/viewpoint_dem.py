"""Copernicus elevation data for Viewpoint's native terrain fitting pass.

The project cache is local coordinates. Only packaging attaches a world
origin, so moving a map never leaves its elevation at the old location.
"""
from __future__ import annotations

import json
import math
import os
import struct
from pathlib import Path

import numpy as np

from . import cache
from generator.rendering.projection import Projector

STEP = 8
GROUND_STEP = 4
PROJECT_FILE = "knoxmap-elevation.npz"
MAP_FILE = "knoxmap-heights.bin"
BAKED_FILE = "knoxmap-relief.bin"
MAGIC = b"KMH1"
BASE = "https://copernicus-dem-30m.s3.amazonaws.com"
ATTRIBUTION = ("Copernicus DEM GLO-30, © DLR e.V. 2010–2014 and © Airbus Defence and "
               "Space GmbH 2014–2018, provided under the Copernicus DEM licence. "
               "https://registry.opendata.aws/copernicus-dem/")


def project_geometry(project: Path):
    info = json.loads((project / f"{project.name}_info.json").read_text(encoding="utf-8"))
    bbox = info["bbox"]
    proj = Projector.build(bbox["south"], bbox["west"], bbox["north"], bbox["east"],
                           info["meters_per_tile"], info.get("rotation", 0))
    if (proj.width, proj.height) != (info["width_tiles"], info["height_tiles"]):
        raise ValueError("The saved map dimensions do not match its projection.")
    signature = json.dumps([bbox, info["meters_per_tile"], info.get("rotation", 0),
                            proj.width, proj.height, STEP], sort_keys=True)
    return proj, signature


def tile_name(lat: int, lon: int) -> str:
    return (f"Copernicus_DSM_COG_10_{'N' if lat >= 0 else 'S'}{abs(lat):02d}_00_"
            f"{'E' if lon >= 0 else 'W'}{abs(lon):03d}_00_DEM")


def fetch_tiles(proj, root: Path):
    # Include the last sampled node, which can run up to seven tiles beyond
    # a project's rounded edge, and one source pixel for interpolation.
    reach = STEP + 40 / proj.meters_per_tile
    corners = [proj.to_latlon(x, y) for x in (-reach, proj.width + reach)
               for y in (-reach, proj.height + reach)]
    lats, lons = zip(*corners)
    for lat in range(math.floor(min(lats)), math.floor(max(lats)) + 1):
        for lon in range(math.floor(min(lons)), math.floor(max(lons)) + 1):
            name = tile_name(lat, lon)
            path = root / (name + ".tif")
            if not path.is_file():
                cache.download(f"{BASE}/{name}/{name}.tif", path)


def sample(proj, dem_dir: Path, step: int = STEP):
    import rasterio
    from affine import Affine
    from rasterio.warp import reproject, Resampling, transform_bounds

    if step <= 0:
        raise ValueError("step must be positive")
    width = math.ceil(proj.width / step) + 1
    height = math.ceil(proj.height / step) + 1

    def utm(x, y):
        lat, lon = proj.to_latlon(x, y)
        return proj._transformer.transform(lon, lat)

    # GDAL's pixel centres are the nodes of the rotated tile grid.
    corner = utm(-step / 2, -step / 2)
    east = utm(step / 2, -step / 2)
    south = utm(-step / 2, step / 2)
    transform = Affine(east[0] - corner[0], south[0] - corner[0], corner[0],
                       east[1] - corner[1], south[1] - corner[1], corner[1])
    corners = [transform * p for p in ((0, 0), (width, 0), (0, height), (width, height))]
    bounds = (min(x for x, _ in corners), min(y for _, y in corners),
              max(x for x, _ in corners), max(y for _, y in corners))
    crs = proj._transformer.target_crs
    values = np.full((height, width), np.nan, dtype=np.float32)
    used = []
    for path in sorted(dem_dir.glob("*.tif")):
        with rasterio.open(path) as src:
            left, bottom, right, top = transform_bounds(src.crs, crs, *src.bounds)
            if right < bounds[0] or left > bounds[2] or top < bounds[1] or bottom > bounds[3]:
                continue
            part = np.full_like(values, np.nan)
            reproject(rasterio.band(src, 1), part, src_nodata=src.nodata,
                      dst_transform=transform, dst_crs=crs, dst_nodata=np.nan,
                      resampling=Resampling.bilinear)
            finite = np.isfinite(part)
            if finite.any():
                values[finite] = part[finite]
                used.append(path.name)
    missing = int(np.count_nonzero(~np.isfinite(values)))
    if missing:
        raise ValueError(f"DEM coverage is incomplete: {missing} of {values.size} nodes missing.")
    return values, used


def enabled(project: Path) -> bool:
    try:
        return json.loads((project / "settings.json").read_text(encoding="utf-8")).get("elevation") == "viewpoint"
    except (OSError, ValueError, AttributeError):
        return False


def prepare(project: Path, dem_dir: Path | None = None):
    proj, signature = project_geometry(project)
    dest = project / PROJECT_FILE
    if dest.is_file():
        try:
            with np.load(dest) as saved:
                if str(saved["signature"]) == signature:
                    values = saved["elevation"]
                    if values.shape == (math.ceil(proj.height / STEP) + 1, math.ceil(proj.width / STEP) + 1) and np.isfinite(values).all():
                        return {"nodes": list(values.shape[::-1]), "span_m": [float(values.min()), float(values.max())]}
        except (OSError, KeyError, ValueError):
            pass
    root = dem_dir or cache.dataset_dir("copernicus_dem")
    if dem_dir is None:
        fetch_tiles(proj, root)
    values, used = sample(proj, root)
    temp = dest.with_suffix(".part")
    with temp.open("wb") as handle:
        np.savez_compressed(handle, elevation=values, signature=signature, sources=np.array(used))
    os.replace(temp, dest)
    return {"nodes": list(values.shape[::-1]), "span_m": [float(values.min()), float(values.max())]}


def ground_mask(project: Path, width: int, height: int):
    """Viewpoint's road/water fitting classes, sampled from the final ground BMP."""
    from PIL import Image
    from generator import pz_colors as C

    # The bitmap is an exact palette, unlike the preview's hillshade and labels.
    paved = (C.DARK_ASPHALT, C.MEDIUM_ASPHALT, C.DARKEST_ASPHALT, C.PALE_CONCRETE,
             C.PAVING, C.DARK_POTHOLE, C.LIGHT_POTHOLE)
    gravel = (C.LIGHT_ASPHALT, C.GRAVEL_DIRT)
    def packed(colours):
        return [(r << 16) | (g << 8) | b for r, g, b in colours]

    Image.MAX_IMAGE_PIXELS = None
    out = np.zeros((math.ceil(height / GROUND_STEP), math.ceil(width / GROUND_STEP)), dtype=np.uint8)
    with Image.open(project / f"{project.name}.bmp") as image:
        if image.size != (width, height):
            raise ValueError("The terrain bitmap and elevation grid have different dimensions.")
        for y in range(0, height, 256):
            rows = min(256, height - y)
            pixels = np.asarray(image.crop((0, y, width, y + rows)).convert("RGB"), dtype=np.uint32)
            rgb = pixels[:, :, 0] << 16 | pixels[:, :, 1] << 8 | pixels[:, :, 2]
            # Pad only the final partial node, using its own edge colour.
            rgb = np.pad(rgb, ((0, -rows % GROUND_STEP), (0, -width % GROUND_STEP)), mode="edge")
            blocks = rgb.reshape(rgb.shape[0] // 4, 4, rgb.shape[1] // 4, 4)
            target = out[y // 4:y // 4 + blocks.shape[0]]
            target[np.isin(blocks, packed(gravel)).sum(axis=(1, 3)) >= 8] = 4
            target[np.isin(blocks, packed(paved)).sum(axis=(1, 3)) >= 8] = 2
            target[(blocks == packed((C.WATER,))[0]).sum(axis=(1, 3)) >= 8] = 1
    return out


def package_payload(project: Path, destination: Path):
    from knoxbuild.placement import project_origin

    stats = prepare(project)
    proj, _ = project_geometry(project)
    origin = project_origin(str(project), project.name)
    if origin is None:
        raise ValueError("Build the map before exporting its world-positioned relief.")
    ox, oy = (v * 300 for v in origin)
    with np.load(project / PROJECT_FILE) as saved:
        heights = saved["elevation"]
    # Viewpoint's fitted representation is unsigned centimetres. Preserve the
    # surveyed datum whenever it fits, otherwise rebase and, for extreme
    # alpine relief, compress only the range that exceeds the representation.
    low, high = float(heights.min()), float(heights.max())
    if low < 0 or high > 600:
        heights = heights - low
        if high - low > 600:
            heights *= 600 / (high - low)
    heights = heights.astype(">f4")
    ground = ground_mask(project, proj.width, proj.height)
    temp = destination.with_suffix(".part")
    with temp.open("wb") as handle:
        handle.write(struct.pack(">4s9i", MAGIC, ox, oy, proj.width, proj.height, STEP,
                                 heights.shape[1], heights.shape[0], ground.shape[1], ground.shape[0]))
        handle.write(heights.tobytes())
        handle.write(ground.tobytes())
    os.replace(temp, destination)
    return stats


def bake_map(map_dir: Path):
    """Run the installed Viewpoint fitter in an isolated JVM before the game starts."""
    import subprocess
    import tempfile
    import knoxpaths

    game = knoxpaths.pz_install_dir()
    if not game:
        raise FileNotFoundError("Viewpoint relief needs the Project Zomboid installation path.")
    game = Path(game)
    roots = [knoxpaths.zomboid_user_dir() / "mods" / "Viewpoint"]
    roots.extend(lib / "steamapps/workshop/content/108600/3809306528/mods/Viewpoint"
                 for lib in knoxpaths._steam_libraries())
    vp = next((root / "42/media/java/client/Viewpoint.jar" for root in roots
               if (root / "42/media/java/client/Viewpoint.jar").is_file()), None)
    if vp is None:
        raise FileNotFoundError("Install Project Viewpoint to precompute the map's real terrain.")
    jar = Path(__file__).resolve().parents[1] / "knoxbuild/data/KnoxMapViewpointTerrain.jar"
    java = game / "jre64/bin" / ("java.exe" if os.name == "nt" else "java")
    if not java.is_file():
        java = Path("java")
    classpath = os.pathsep.join(map(str, (jar, vp, game / "projectzomboid.jar", game / "ZombieBuddy.jar")))
    destination = map_dir / BAKED_FILE
    with tempfile.TemporaryDirectory(dir=map_dir, prefix=".terrain-") as scratch:
        part = Path(scratch) / BAKED_FILE
        result = subprocess.run([str(java), "-Xmx4g", "-cp", classpath, "knoxmap.terrain.Bake",
                                 str(map_dir.resolve()), str(part.resolve())],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode or not part.is_file():
            raise RuntimeError("Viewpoint terrain fitting failed: " + result.stdout[-1600:])
        os.replace(part, destination)
    return destination


def install_companion(mods_dir: Path):
    """Install the one shared Java mod alongside any generated terrain map."""
    import shutil

    name = "KnoxMapViewpointTerrain"
    root = mods_dir / name
    jar = Path(__file__).resolve().parents[1] / "knoxbuild" / "data" / (name + ".jar")
    if not jar.is_file():
        raise FileNotFoundError("KnoxMap terrain companion JAR is missing. Run tools/build_viewpoint_terrain.py.")
    info = ("name=KnoxMap Viewpoint Terrain\n"
            f"id={name}\n"
            "description=Real-world relief for generated KnoxMap maps using Viewpoint terrain.\n"
            "modversion=0.2.0\n"
            "versionMin=42.22\nversionMax=42.23\n"
            "require=\\ZombieBuddy,\\Viewpoint\n"
            "loadModAfter=Viewpoint,ViewpointRollingHills\n"
            "ZBVersionMin=2.3.0\n"
            f"javaJarFile=media/java/client/{name}.jar\n"
            "javaPkgName=knoxmap.terrain\n")
    java = root / "42" / "media" / "java" / "client"
    java.mkdir(parents=True, exist_ok=True)
    destination = java / jar.name
    if not destination.exists() or destination.read_bytes() != jar.read_bytes():
        temp = destination.with_suffix(".part")
        shutil.copyfile(jar, temp)
        os.replace(temp, destination)
    (root / "common").mkdir(exist_ok=True)
    for folder in (root, root / "42", root / "common"):
        (folder / "mod.info").write_text(info, encoding="utf-8")
    return root
