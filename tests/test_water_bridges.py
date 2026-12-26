"""Bridges over water: the river shows beside the deck, and rails follow it.

A bridge that is not square to the tiles used to keep its ordinary road
painting, so its verges and pavements were laid as a street-wide band across
the river and it read as a road. Its rails were also placed across the ends,
where the deck meets the bank.
"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw
from shapely.geometry import LineString, Point, box

from generator import pz_colors as C
from generator import renderer
from generator import structures
from generator.osm import OSMFeature
from generator.rendering.projection import Projector

SOUTH, WEST, NORTH, EAST = 40.0, -85.0, 40.0018, -84.9978


def _proj():
    return Projector.build(SOUTH, WEST, NORTH, EAST, 1.0, 0.0)


def _ring(proj, points):
    return [proj.to_latlon(x, y) for x, y in points] + [proj.to_latlon(*points[0])]


def _render(features):
    with tempfile.TemporaryDirectory() as out:
        res = renderer.render(features, SOUTH, WEST, NORTH, EAST,
                              meters_per_tile=1.0, output_dir=out, map_name="wb")
        land = np.asarray(Image.open(res.landscape_path).convert("RGB"))
        with open(os.path.join(out, "wb_structures.json"), encoding="utf-8") as f:
            made = json.load(f)
    return land, made


def _rails(made):
    return [(x, y, z, tile) for x, y, z, layer, tile in made["tiles"]
            if layer == "Furniture" and z == 0
            and tile in (structures.RAIL_W, structures.RAIL_N, structures.RAIL_NW)]


def _river(proj, x0, x1):
    h = proj.height
    return OSMFeature(1, "way", {"natural": "water"},
                      _ring(proj, [(x0, 0), (x1, 0), (x1, h), (x0, h)]))


class SquaredBridge(unittest.TestCase):
    def setUp(self):
        self.proj = _proj()
        w, h = self.proj.width, self.proj.height
        river = _river(self.proj, w * 0.46, w * 0.54)
        # The bridge way is only the span between the banks, as OSM maps it.
        bridge = OSMFeature(2, "way", {"highway": "residential", "bridge": "yes"},
                            [self.proj.to_latlon(w * 0.40, h * 0.5),
                             self.proj.to_latlon(w * 0.60, h * 0.5)])
        self.land, self.made = _render([river, bridge])

    def test_the_river_shows_on_both_sides_of_the_deck(self):
        w, h = self.proj.width, self.proj.height
        mid = int(w * 0.5)
        self.assertNotEqual(tuple(self.land[int(h * 0.5), mid]), C.WATER)
        self.assertEqual(tuple(self.land[int(h * 0.5) - 6, mid]), C.WATER)
        self.assertEqual(tuple(self.land[int(h * 0.5) + 6, mid]), C.WATER)

    def test_rails_run_along_the_sides_and_not_across_the_ends(self):
        h = self.proj.height
        rails = _rails(self.made)
        self.assertTrue(rails)
        # Along x the sides are north and south edges: rail tiles carry "N".
        self.assertTrue(all(tile == structures.RAIL_N for _x, _y, _z, tile in rails))
        self.assertTrue(any(y < h * 0.5 for _x, y, _z, _t in rails))
        self.assertTrue(any(y > h * 0.5 for _x, y, _z, _t in rails))


class BridgeOverRoadAndRiver(unittest.TestCase):
    def test_it_is_railed_over_the_water(self):
        proj = _proj()
        w, h = proj.width, proj.height
        river = _river(proj, w * 0.46, w * 0.54)
        bridge = OSMFeature(2, "way", {"highway": "residential", "bridge": "yes"},
                            [proj.to_latlon(w * 0.30, h * 0.5), proj.to_latlon(w * 0.70, h * 0.5)])
        # A street passes under the bridge on the bank, away from its ends.
        street = OSMFeature(3, "way", {"highway": "residential"},
                            [proj.to_latlon(w * 0.36, h * 0.3), proj.to_latlon(w * 0.36, h * 0.7)])
        _land, made = _render([river, bridge, street])
        self.assertTrue(any(w * 0.46 <= x <= w * 0.54 for x, _y, _z, _t in _rails(made)))


class DiagonalBridge(unittest.TestCase):
    def setUp(self):
        self.proj = _proj()
        w, h = self.proj.width, self.proj.height
        river = _river(self.proj, w * 0.46, w * 0.54)
        # A 45-degree crossing: too far off square to be laid square.
        bridge = OSMFeature(2, "way", {"highway": "residential", "bridge": "yes"},
                            [self.proj.to_latlon(w * 0.40, h * 0.40),
                             self.proj.to_latlon(w * 0.60, h * 0.60)])
        self.land, self.made = _render([river, bridge])

    def test_the_river_survives_beside_the_diagonal_deck(self):
        w, h = self.proj.width, self.proj.height
        mid = (int(w * 0.5), int(h * 0.5))
        self.assertNotEqual(tuple(self.land[mid[1], mid[0]]), C.WATER)
        # Five tiles off the centre line is clear of the deck (three tiles
        # each way) and, before the fix, inside the verges and pavement band.
        self.assertEqual(tuple(self.land[mid[1] + 5, mid[0] - 5]), C.WATER)

    def test_rails_do_not_run_across_the_ends(self):
        rails = _rails(self.made)
        self.assertTrue(rails)
        for item in rails:
            self.assertIn(item[3], (structures.RAIL_N, structures.RAIL_W))


class LongSpans(unittest.TestCase):
    def crossing(self, **tags):
        proj = _proj()
        road = {"highway": "trunk", "width": "12", "bridge": "yes", **tags}
        pieces = [OSMFeature(i, "way", road.copy(),
                             [proj.to_latlon(*a), proj.to_latlon(*b)])
                  for i, a, b in [(2, (15, 110), (150, 150)), (3, (150, 150), (285, 190))]]
        return _render([_river(proj, 42, 258), *pieces])

    def test_curved_or_split_highway_has_one_open_deck(self):
        land, made = self.crossing(lit="yes", maxheight="4")
        self.assertEqual(made["bridges"], 1)
        self.assertEqual(made["spans"][0]["clearance"], 5)
        self.assertEqual(len(made["spans"][0]["channels"]), 1)
        tiles = made["tiles"]
        self.assertTrue(any(t.startswith("knoxbridge_rb") and z >= 1 for x, y, z, l, t in tiles))
        self.assertTrue(any(t.startswith("lighting_outdoor_") for x, y, z, l, t in tiles))
        self.assertFalse(any(layer == "Floor" for x, y, z, layer, t in tiles))
        axis = LineString(made["spans"][0]["coords"])
        for x, y, z, layer, tile in tiles:
            if z == 0:
                self.assertGreater(axis.distance(Point(x+.5, y+.5)), 3)
        for i in range(10, 260):
            point = axis.interpolate(i)
            self.assertNotEqual(tuple(land[int(point.y), int(point.x)]), C.WATER)

    def test_mapped_girder_and_unlit_override_the_large_river_default(self):
        _, made = self.crossing(**{"bridge:structure": "beam", "bridge:colour": "blue",
                                   "maxheight:below": "6,5 m", "lit": "no"})
        self.assertEqual(made["spans"][0]["clearance"], 6.5)
        self.assertTrue(all(z == 0 and t.startswith(("knoxbridge_br", "fencing_"))
                            for _, _, z, _, t in made["tiles"]))

    def test_isometric_lap_only_extends_longitudinal_beams(self):
        from knoxbuild.bridge_assets import _members, _projected_members

        for code in ("rt94", "rta4", "rt93", "rt4a"):
            beams = list(_members(code, 4))
            projected = list(_projected_members(code, 4))
            for (a, b, size, _), (start, end, _, _) in zip(beams, projected):
                length = np.linalg.norm(b - a)
                if size == .32:
                    self.assertGreater(np.linalg.norm(end - start), length)
                elif size == .16:
                    self.assertLess(np.linalg.norm(end - start), length)
                    self.assertGreaterEqual(min(start[2], end[2]), min(a[2], b[2]))
                    self.assertLessEqual(max(start[2], end[2]), max(a[2], b[2]))
                else:
                    np.testing.assert_array_equal(start, a)
                    np.testing.assert_array_equal(end, b)

    def test_distant_bridge_uses_world_origin_and_opaque_steel(self):
        import struct
        from knoxbuild.bridge_assets import write_distant_bridges, panel_art

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dest = root / "viewpoint-bridge-lod.bin"
            write_distant_bridges(root, dest)
            self.assertFalse(dest.exists())
            tiles = [[12, 34, 1, 0, "knoxbridge_rr36_0"]]
            (root / f"{root.name}_structures.json").write_text(json.dumps({"tiles": tiles}))
            with patch("knoxbuild.placement.project_origin", return_value=(2, 3)):
                write_distant_bridges(root, dest)
            data = dest.read_bytes()
            magic, count, code, u, v = struct.unpack_from(">4sB4sHH", data)
            self.assertEqual((magic, count, code), (b"KBL1", 1, b"rr36"))
            image, _, _ = panel_art("rr36", 0)
            self.assertGreaterEqual(image.getpixel((u, v))[3], 254)
            beams = list(struct.iter_unpack(">c7f", data[13:]))
            self.assertTrue(beams)
            for colour, x, y, z, *_ in beams:
                self.assertEqual(colour, b"r")
                self.assertAlmostEqual(x, 612.5, delta=10)
                self.assertAlmostEqual(y, 934.5, delta=10)
                self.assertGreaterEqual(z, 3)

    def test_package_and_remove_both_views(self):
        from knoxbuild.bridge_assets import package_bridges, FOLDER
        from tools.extract_tiles import PackReader
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            header = root / "0_0.lotheader"
            names = ["knoxbridge_rr36_0", "knoxbridge_rtb6_4", "knoxbridge_rb212e_1"]
            header.write_text("\n".join(names), encoding="ascii")
            info = package_bridges(root, [header])
            media = root / "common/media"
            pack = next((media / "texturepacks").glob("*.pack"))
            self.assertIn("pack=" + pack.stem, info)
            manifest = (media / FOLDER / "package.properties").read_text()
            reader = PackReader(str(pack))
            found = set()
            try:
                for _, entries, png in reader.pages():
                    found.update(e[0] for e in entries)
                    self.assertTrue(png().startswith(b"\x89PNG"))
            finally:
                reader.f.close()
            self.assertEqual(found, set(names))
            for name in names:
                self.assertIn(f"bind.{name}={name},", manifest)
                self.assertTrue((media / FOLDER / "models" / name / "steel.obj").exists())
            self.assertEqual(package_bridges(root, []), "")
            self.assertFalse(pack.exists())
            self.assertFalse((media / FOLDER).exists())

    def test_water_under_deck_respects_islands_and_banks(self):
        from knoxdata import viewpoint_dem as dem
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / f"{root.name}_structures.json"
            span = dict(coords=[[0, 100], [300, 100]], width=12)
            for legacy in (True, False):
                if not legacy:
                    span["channels"] = [[40, 100], [160, 260]]
                path.write_text(json.dumps({"spans": [span]}))
                mask = np.full((75, 75), 2, dtype=np.uint8)
                for rows in (slice(0, 24), slice(27, 75)):
                    mask[rows, 10:25] = mask[rows, 40:65] = 1
                dem._bridge_water(root, mask)
                self.assertEqual(mask[25, 16], 1)
                self.assertEqual(mask[25, 45], 1)
                self.assertEqual(mask[25, 32], 2)
                self.assertEqual(mask[25, 4], 2)

    def test_terrain_profile_uses_world_origin_and_tapers_at_both_ends(self):
        import struct
        from knoxdata import viewpoint_dem as dem
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile = dict(coords=[[20, 120], [280, 120]], width=12, clearance=8, centre=130)
            (root / f"{root.name}_structures.json").write_text(json.dumps({"spans": [profile]}))
            dest = root / dem.BRIDGE_FILE
            with patch.object(dem, "project_geometry", return_value=(_proj(), "")), \
                    patch("knoxbuild.placement.project_origin", return_value=(2, 3)):
                dem.bridge_profiles(root, dest)
            data = dest.read_bytes()
            self.assertEqual(data[:4], b"KMB1")
            samples = {(x*4 - 600, y*4 - 900): (weight, grade)
                       for x, y, weight, grade in struct.iter_unpack(">iiff", data[36:])}
            self.assertEqual(samples[148, 120], (1, 0))
            self.assertLess(samples[36, 120][1], -.9)
            self.assertGreater(samples[264, 120][1], .9)
            self.assertNotIn((148, 156), samples)


class RailCaps(unittest.TestCase):
    def test_no_rail_tile_falls_in_the_end_caps(self):
        img = Image.new("RGB", (60, 40), C.WATER)
        ImageDraw.Draw(img).rectangle([10, 10, 30, 15], fill=C.MEDIUM_ASPHALT)
        plan = structures.Plan()
        line = LineString([(10.5, 12.5), (30.5, 12.5)])
        plan.water_rails = [(box(10, 10, 31, 16), line, 6)]
        structures.rail_water(plan, img, C.WATER)
        made = plan.rows()
        self.assertTrue(made)
        # Along x, only the north and south sides are railed; every tile the
        # end caps would have produced is skipped.
        self.assertTrue(all(tile == structures.RAIL_N for _x, _y, _z, _l, tile in made))
        self.assertFalse(any(x <= 11 or x >= 30 for x, _y, _z, _l, _t in made))


class PierRails(unittest.TestCase):
    """A pier is railed by the same pass, and so must be handed the same three.

    plan_piers appended the shape on its own where every other producer
    appends (shape, line, width), so rail_water - which unpacks all three -
    threw `cannot unpack non-iterable Polygon object` and took the whole
    render down with it on any map that had a pier on it.
    """

    def _plan(self):
        from generator.rendering.widths import _way_width_m

        proj = _proj()
        w, h = proj.width, proj.height
        pier = OSMFeature(3, "way", {"man_made": "pier"},
                          [proj.to_latlon(w * 0.5, h * 0.3),
                           proj.to_latlon(w * 0.5, h * 0.7)])
        plan = structures.Plan()
        structures.plan_piers({"pier": [pier]}, proj, 1.0, _way_width_m, plan)
        return plan

    @staticmethod
    def _deck(img):
        # The renderer paints the deck before railing it; rails go round it.
        w, h = img.size
        ImageDraw.Draw(img).line([(w * 0.5, h * 0.3), (w * 0.5, h * 0.7)],
                                 fill=C.PALE_CONCRETE, width=3)
        return img

    def test_a_pier_is_planned_as_shape_line_and_width(self):
        plan = self._plan()
        self.assertTrue(plan.water_rails)
        for entry in plan.water_rails:
            shape, line, width, *_ = entry      # the unpacking that crashed
            self.assertTrue(hasattr(shape, "bounds"))
            self.assertGreater(line.length, 0)
            self.assertGreater(width, 0)

    def test_railing_a_pier_does_not_throw(self):
        plan = self._plan()
        img = self._deck(Image.new("RGB", (_proj().width, _proj().height), C.WATER))
        structures.rail_water(plan, img, C.WATER)   # used to raise TypeError
        self.assertTrue(plan.rows(), "a pier over water got no railing at all")

    def test_the_landward_end_is_open_and_the_seaward_end_railed(self):
        # The bank is the top half: the pier runs from it out into the water.
        plan = self._plan()
        proj = _proj()
        img = Image.new("RGB", (proj.width, proj.height), C.WATER)
        img.paste(C.MEDIUM_GRASS, (0, 0, proj.width, proj.height // 2))
        self._deck(img)
        structures.rail_water(plan, img, C.WATER)
        ys = [y for _x, y, _z, layer, _t in plan.rows() if layer == "Furniture"]
        self.assertTrue(ys)
        self.assertGreaterEqual(min(ys), proj.height // 2)        # nothing on the bank
        self.assertGreaterEqual(max(ys), int(proj.height * 0.7))  # the far end is railed


if __name__ == "__main__":
    unittest.main()
