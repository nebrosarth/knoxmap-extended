"""Rotated relief export, packaging origin and game ground classifications."""
import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image

try:
    import rasterio
    from rasterio.transform import from_origin
except ImportError:
    rasterio = None

from generator import pz_colors as C
from generator.rendering.projection import Projector
from knoxbuild.settings import Settings
from knoxdata import viewpoint_dem as dem


@unittest.skipUnless(rasterio, "rasterio is not installed")
class ViewpointTerrain(unittest.TestCase):
    def test_auto_selects_regional_data_and_retries_incomplete_us_coverage(self):
        us = Projector.build(37.95, -85.98, 37.954, -85.976, 1, 25)
        ru = Projector.build(61.002, 69.017, 61.004, 69.020, 1, 25)
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(dem.cache, "dataset_dir", return_value=Path(folder)), \
                patch("knoxdata.elevation_3dep.Elevation3DEP._fetch_all", return_value=["us"]) as usgs, \
                patch.object(dem, "fetch_tiles", return_value=["global"]) as global_dem, \
                patch.object(dem, "sample", side_effect=[("us", []), ValueError("coverage gap"),
                                                        ("fallback", []), ("ru", [])]):
            self.assertEqual(dem.automatic_dem(us)[0], "us")
            global_dem.assert_not_called()
            self.assertEqual(dem.automatic_dem(us)[0], "fallback")
            self.assertEqual(dem.automatic_dem(ru)[0], "ru")
            self.assertEqual(usgs.call_count, 2)
            self.assertEqual(global_dem.call_count, 2)

    def test_project_cache_and_payload_follow_map_origin(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            project = root / "testmap"
            project.mkdir()
            source = root / "dem"
            source.mkdir()
            bbox = dict(south=61.000, west=69.000, north=61.002, east=69.004)
            proj = Projector.build(**bbox, meters_per_tile=1, rotation=35)
            info = dict(bbox=bbox, meters_per_tile=1, rotation=35, width_tiles=proj.width, height_tiles=proj.height)
            (project / "testmap_info.json").write_text(json.dumps(info), encoding="utf-8")
            (project / "settings.json").write_text(json.dumps({"elevation": "viewpoint"}), encoding="utf-8")
            self.assertTrue(dem.enabled(project))
            self.assertEqual(Settings.from_dict({"elevation": "viewpoint"}).elevation, "viewpoint")

            # A broad tilted plane avoids a seam or zero-only grid hiding an
            # incorrect inverse rotation. The sample covers both project axes.
            x, y = np.meshgrid(np.arange(100, dtype=np.float32), np.arange(100, dtype=np.float32))
            values = 50 + x * 2 + y
            with rasterio.open(source / "terrain.tif", "w", driver="GTiff", width=100, height=100,
                               count=1, dtype="float32", crs="EPSG:4326",
                               transform=from_origin(68.98, 61.03, .0005, .0005)) as dst:
                dst.write(values, 1)
            stats = dem.prepare(project, source)
            self.assertGreater(stats["span_m"][1] - stats["span_m"][0], 5)

            image = Image.new("RGB", (proj.width, proj.height), C.MEDIUM_GRASS)
            image.paste(C.WATER, (0, 0, 8, 8))
            image.paste(C.DARK_ASPHALT, (8, 0, 16, 8))
            image.save(project / "testmap.bmp")
            payload = root / "viewpoint-heights.bin"
            with patch.object(dem, "fetch_tiles", side_effect=AssertionError("cache should be used")):
                with patch("knoxbuild.placement.project_origin", return_value=(7, 2)):
                    dem.package_payload(project, payload)
                first = payload.read_bytes()
                with patch("knoxbuild.placement.project_origin", return_value=(9, 3)):
                    dem.package_payload(project, payload)
                second = payload.read_bytes()
            magic, ox, oy, width, height, step, nx, ny, gx, gy = struct.unpack_from(">4s9i", first)
            self.assertEqual((magic, ox, oy, width, height, step), (dem.MAGIC, 2100, 600, proj.width, proj.height, 8))
            self.assertEqual(struct.unpack_from(">2i", second, 4), (2700, 900))
            self.assertEqual(first[12:], second[12:])
            heights = np.frombuffer(first, dtype=">f4", count=nx*ny, offset=40)
            self.assertTrue(np.isfinite(heights).all())
            ground = np.frombuffer(first, dtype="uint8", offset=40 + nx*ny*4).reshape(gy, gx)
            self.assertTrue((ground[:2, :2] == 1).all())
            self.assertTrue((ground[:2, 2:4] == 2).all())
            self.assertEqual(ground[3, 3], 0)
