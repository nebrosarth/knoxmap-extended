"""Synthetic indoor plans, independent of any installed map data."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
from shapely.geometry import box, mapping, Polygon, Point, LineString

from generator.local_indoor import attach_plans
from knoxbuild.audit import audit
from knoxbuild.footprint import Footprint
from knoxbuild.layout import build_building
from knoxbuild.layout.indoor import project_survey
from knoxbuild.street_context import plan_storey_floors


def feature(geom, **properties):
    return {"type": "Feature", "properties": properties, "geometry": mapping(geom)}


def write_plan(folder, name, features, **meta):
    data = {"type": "FeatureCollection", "features": features, "properties": meta}
    (folder / (name + ".geojson")).write_text(json.dumps(data), encoding="utf-8")


class Projection:
    @staticmethod
    def to_px(lat, lon):
        return lon, lat


class LocalIndoor(unittest.TestCase):
    def test_portable_source_resolution(self):
        from generator.local_indoor import _resolve_source
        from knoxpaths import BASE_DIR

        with patch.dict(os.environ, {"KNOXMAP_LOCAL_INDOOR": "explicit.geojson"}), \
                patch("knoxpaths.load_config", return_value={"local_indoor": "configured"}):
            self.assertEqual(_resolve_source(), "explicit.geojson")
        with patch.dict(os.environ, {"KNOXMAP_LOCAL_INDOOR": ""}), \
                patch("knoxpaths.load_config", return_value={"local_indoor": "configured"}):
            self.assertEqual(_resolve_source(), "configured")
        with patch.dict(os.environ, {"KNOXMAP_LOCAL_INDOOR": ""}), \
                patch("knoxpaths.load_config", return_value={}):
            self.assertEqual(_resolve_source(), str(BASE_DIR / "local_indoor"))

    def test_osm_numbering_never_opts_in(self):
        self.assertIsNone(plan_storey_floors([{"level": "1"}, {"level": "2"}]))

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.site = feature(box(0, 0, 36, 28), rooms=[{"level": "0", "room": "office"}])
        self.neighbour = feature(box(0, 0, 7, 7))
        self.areas = []
        self.points = [
            feature(Point(0, 20), kind="entrance", level=1),
            feature(Point(36, 20), kind="entrance", level=1),
        ]
        for level in (1, 2, 3):
            shape = box(0, 0, 36 if level < 3 else 24, 28)
            self.areas.append(feature(shape, ft_type_name="indoor-level", level=level))
            self.areas.append(feature(shape, kind="corridor", level=level))
            self.points.append(feature(Point(16, 16), kind="stairs", level=level))
            self.points.append(feature(Point(18, 8), kind="elevator", level=level))
            if level < 3:
                self.points.append(feature(Point(30, 8), kind="elevator", level=level))
        shop = Polygon([(1, 1), (12, 1), (12, 6), (6, 6), (6, 12), (1, 12)])
        self.areas.append(feature(shop, kind="urban-med-pharmacy", level="1"))
        self.areas.append(feature(box(8, 18, 12, 22), ft_type_name="indoor-area-void", level=2))
        self.points.append(feature(Point(23, 22), category="urban-service-toilet", level=1))
        self.points.append(feature(Point(3, 2), name="Аптека Тест",
                                   category="urban-med-pharmacy", level=1))
        self.points.append(feature(Point(3, 2), name="Другой этаж",
                                   category="urban-med-pharmacy", level=2))
        self.areas.append(
            feature(LineString([(5, 5), (41, 5), (41, 33), (5, 33), (5, 5)]), kind="wall", level=1)
        )
        write_plan(self.folder, "rooms", self.areas, floors=["1", "2", "3"], plan="sample")
        write_plan(self.folder, "points", self.points, plan="sample")
        write_plan(
            self.folder, "other", [feature(Point(5, 3), kind="toilet", level=1)], plan="other"
        )

    def test_whole_plan_attachment_and_refresh(self):
        for _ in range(2):
            attach_plans([self.neighbour, self.site], self.folder)
        self.assertNotIn("rooms", self.neighbour["properties"])
        props = self.site["properties"]
        self.assertEqual(len(props["rooms"]), 5)
        self.assertEqual(props["rooms"][0]["level"], "0")
        details = props["indoor_details"]
        self.assertEqual(sum(r["role"] == "toilet" for r in details), 1)
        self.assertEqual(next(r["ring"][0] for r in details if r["role"] == "wall"), [0, 0])

    def test_rasterisation_stairs_void_lifts_and_furnishing(self):
        attach_plans([self.site], self.folder)
        props = self.site["properties"]
        floors, count = plan_storey_floors(props["rooms"])
        self.assertEqual(set(floors), {0, 1, 2})
        fp = Footprint(0, 0, np.ones((28, 36), dtype=bool), 0, 28, 36)
        survey = project_survey(props["rooms"], props["indoor_details"], fp, Projection(), count)
        building = build_building(36, 28, levels=count, kind="mall", mapped=survey, seed=18)
        ground, second, top = building.storeys
        self.assertEqual(ground.rooms[ground.grid[10][3] - 1].kind, "pharmacy")
        self.assertNotEqual(ground.grid[10][9], ground.grid[10][3])
        self.assertIn("toilet", {role for role, *_ in ground.furniture})
        self.assertEqual([sign.name for sign in ground.indoor_signs], ["Аптека Тест"])
        self.assertFalse(any(room.tenant == "Другой этаж" for room in second.rooms))
        from knoxbuild.tbx import render_tbx
        import xml.etree.ElementTree as ET
        tree = ET.fromstring(render_tbx(building, "Synthetic mall"))
        signs = [f for f in tree.findall("furniture") if f.get("knoxmapSign")]
        self.assertEqual([f.get("knoxmapSign") for f in signs], ["Аптека Тест"])
        self.assertEqual(signs[0].get("layer"), "WallFurniture")
        self.assertEqual(len(second.void), 16)
        self.assertFalse(second.grid[19][9])
        self.assertTrue(second.railing)
        self.assertFalse(top.grid[10][30])
        self.assertEqual([len(s.shafts) for s in building.storeys], [2, 2, 1])
        self.assertEqual(len(building.stairs), 2)
        self.assertTrue({0, 36} <= {x for x, y, d in ground.doors if d == "W"})
        self.assertFalse(
            {
                key: value
                for key, value in audit(building, "mall").items()
                if value and not key.startswith("stat:")
            }
        )
        second.shafts.pop()
        self.assertTrue(audit(building, "mall")["lift shaft moves between floors"])

    def test_shelving_cannot_seal_off_floor_behind_an_open_storefront(self):
        from knoxbuild.layout.core import Plan, Room
        from knoxbuild.layout.furnishing import _clear_blocked_routes

        plan = Plan(10, 4, indoor_survey=True)
        plan.rooms = [Room(0, 0, 2, 3), Room(3, 0, 9, 3, kind="generalstore")]
        plan.grid = [[1]*3 + [2]*7 for _ in range(4)]
        plan.open_edge.add((3, 2, "W"))
        plan.furniture = [("shop_shelf", 6, y, "W") for y in range(4)]
        _clear_blocked_routes(plan, {(0, 2)})
        self.assertEqual(len(plan.furniture), 3)

    def test_surveyed_basement_signs(self):
        from knoxbuild.basements import BasementSpec, render_basement
        from knoxbuild.layout.indoor import surveyed_basement
        import xml.etree.ElementTree as ET

        attach_plans([self.site], self.folder)
        props = self.site["properties"]
        mask = np.ones((28, 36), dtype=bool)
        fp = Footprint(0, 0, mask, 0, 28, 36)
        survey = project_survey(props["rooms"], props["indoor_details"], fp, Projection(), 3)
        survey.floors[-1] = survey.floors[0]
        survey.tenants[-1] = [("Подземная аптека", "pharmacy", "urban-med-pharmacy", (3, 2))]
        building = build_building(36, 28, levels=3, kind="mall", mapped=survey, seed=18)
        basement = surveyed_basement(building, BasementSpec("large", "basement_mall", 1, 0, 0, mask), survey, 18)
        self.assertIsNotNone(basement)
        self.assertEqual([sign.name for sign in basement.building.storeys[0].indoor_signs],
                         ["Подземная аптека"])
        tree = ET.fromstring(render_basement(basement, "Synthetic basement", None))
        self.assertEqual([f.get("knoxmapSign") for f in tree.findall("furniture") if f.get("knoxmapSign")],
                         ["Подземная аптека"])

    def test_surveyed_escalators_connect_their_own_storeys(self):
        from knoxbuild import catalog as C
        from knoxbuild.basements import BasementSpec, render_basement
        from knoxbuild.buildtiles import parse_tbx, level_tiles
        from knoxbuild.layout.access import stair_tiles
        from knoxbuild.layout.indoor import Survey, surveyed_basement
        from knoxbuild.tbx import render_tbx

        outline = [(0, 0), (36, 0), (36, 28), (0, 28), (0, 0)]
        shared = [("outline", "hall", outline, []), ("stairs", "hall", [(7, 7)], [])]
        upstairs = ("escalator", "hall", [(22, 18)], [])
        downstairs = ("escalator", "hall", [(30, 8)], [])
        survey = Survey({-1: shared + [downstairs], 0: shared + [upstairs, downstairs],
                         1: shared + [upstairs]})
        mask = np.ones((28, 36), dtype=bool)
        building = build_building(36, 28, levels=2, kind="mall", mapped=survey, seed=18)
        ground = building.storeys[0]
        self.assertEqual(len(ground.escalator_steps), 1)
        self.assertEqual(len(building.stairs_at(0)), 2)
        basement = surveyed_basement(building, BasementSpec("large", "basement_mall", 1, 0, 0, mask), survey, 18)
        lower = basement.building.storeys[0]
        self.assertEqual(len(lower.escalator_steps), 1)
        basement_flight = next(iter(lower.escalator_steps))
        self.assertTrue(set(stair_tiles(basement_flight)[2:-1]) <= ground.holes)

        above_tbx = parse_tbx(render_tbx(building, "Escalator test"))
        below_tbx = parse_tbx(render_basement(basement, "Escalator basement", None))
        levels = {-1: level_tiles(below_tbx, 0), 0: level_tiles(above_tbx, 0),
                  1: level_tiles(above_tbx, 1)}
        for z, flight in ((0, next(iter(ground.escalator_steps))), (-1, basement_flight)):
            steps = (2, 1, 0) if flight[2] == "W" else (10, 9, 8)
            for pos, number in zip(stair_tiles(flight)[2:-1], steps):
                self.assertIn(f"fixtures_escalators_01_{number}", levels[z][pos])
                self.assertFalse(any(t.startswith("floors_interior") for t in levels[z + 1].get(pos, ())))
            for x, y, delta, number in C.escalator_parts(flight):
                self.assertIn(f"fixtures_escalators_01_{number}", levels[z + delta][x, y])

    def test_escalator_markers_are_paired_once_across_floors(self):
        from knoxbuild.layout.indoor import Survey, _escalator_matches

        def markers(*points):
            return [("escalator", "hall", [p], []) for p in points]

        survey = Survey({-1: markers((38, 20)), 0: markers((28, 20), (20, 20)),
                         1: markers((20, 20), (12, 20)), 2: markers((12, 20))})
        self.assertEqual(dict(_escalator_matches(survey)),
                         {0: [(20, 20)], 1: [(12, 20)], -1: [(33, 20)]})

    def test_large_unnamed_shop_gets_stocked_aisles(self):
        from knoxbuild.layout.indoor import Survey
        from knoxbuild.layout.furnishing import _cells_for

        outline = [(0, 0), (50, 0), (50, 35), (0, 35), (0, 0)]
        shop = [(2, 2), (43, 2), (43, 28), (2, 28), (2, 2)]
        survey = Survey({0: [("outline", "hall", outline, []),
                             ("area", "generalstore", shop, [])]})
        building = build_building(50, 35, levels=1, kind="mall", mapped=survey, seed=18)
        ground = building.storeys[0]
        shop_index = ground.grid[10][10]
        self.assertEqual(ground.rooms[shop_index - 1].kind, "generalstore")
        self.assertFalse(ground.rooms[shop_index - 1].tenant)
        shelves = [p for f in ground.furniture if f[0] == "shop_aisle" for p in _cells_for(*f)
                   if ground.grid[p[1]][p[0]] == shop_index and 6 < p[0] < 38 and 6 < p[1] < 23]
        self.assertGreater(len(shelves), 60)

        survey.floors[0][1] = ("area", "bookstore", shop, [])
        building = build_building(50, 35, levels=1, kind="mall", mapped=survey, seed=18)
        self.assertIn("bookshelf", {f[0] for f in building.storeys[0].furniture})

    def test_basement_can_have_a_separate_stairwell(self):
        from knoxbuild.basements import BasementSpec
        from knoxbuild.layout.access import stair_tiles
        from knoxbuild.layout.indoor import Survey, surveyed_basement

        ground = [(0, 0), (36, 0), (36, 28), (0, 28), (0, 0)]
        below = [(24, 0), (36, 0), (36, 28), (24, 28), (24, 0)]
        above = [("outline", "hall", ground, []), ("stairs", "hall", [(7, 7)], [])]
        survey = Survey({-1: [("outline", "hall", below, []), ("stairs", "hall", [(30, 7)], [])],
                         0: above, 1: above})
        mask = np.ones((28, 36), dtype=bool)
        building = build_building(36, 28, levels=2, kind="terminal", mapped=survey, seed=18)
        basement = surveyed_basement(building, BasementSpec("large", "terminal", 1, 0, 0, mask), survey, 18)
        self.assertIsNotNone(basement)
        flight = basement.building.stairs[0]
        self.assertNotIn(flight, building.stairs_at(0))
        self.assertTrue(set(stair_tiles(flight)[2:-1]) <= building.storeys[0].holes)

    def test_incomplete_plan_leaves_ordinary_building_alone(self):
        write_plan(
            self.folder,
            "rooms",
            [r for r in self.areas if r["properties"]["level"] != 2],
            floors=[1, 2, 3],
            plan="sample",
        )
        attach_plans([self.site], self.folder)
        self.assertEqual(self.site["properties"]["rooms"], [{"level": "0", "room": "office"}])
