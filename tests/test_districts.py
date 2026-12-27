"""Districts use ordinary plans and only add runtime files to opted-in builds."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from knoxbuild import districts, population
from knoxbuild.basements import BasementSpec, plan_basement, render_basement
from knoxbuild.district_mod import package
from knoxbuild.layout import build_building
from knoxbuild.settings import Settings
from knoxbuild.tbx import render_tbx

try:
    from lupa.lua51 import LuaRuntime
except ImportError:
    LuaRuntime = None


def floor(z, risk, group):
    return dict(z=z, risk=risk, boxes=[[0, 0, 10, 10]], groups=[group])


def record(x=100):
    return ("test.tbx", x, 100, 10, 10, 1, "office",
            dict(converted=0, floors=[floor(0, 20, "general"), floor(-1, 100, "arms")]))


class DistrictTests(unittest.TestCase):
    def test_settings_and_cleanup(self):
        self.assertEqual(districts.options(Settings()), {})
        on = Settings.from_dict(dict(district_difficulty=2, district_speed=110, district_loot=-1))
        self.assertEqual(districts.options(on)["speed"], 100)
        self.assertEqual(districts.options(on)["loot"], 0)
        self.assertEqual(districts.options(Settings.from_dict(dict(district_difficulty=1, **{
            "district_" + k: 0 for k in districts.EFFECTS}))), {})
        with tempfile.TemporaryDirectory() as tmp:
            districts.write(tmp, "map", [record()], on, None, 300, 300)
            self.assertEqual(package(tmp, tmp, "test", "Town", (0, 0)), 1)
            districts.write(tmp, "map", [], Settings(), None, 300, 300)
            self.assertEqual(package(tmp, tmp, "test", "Town", (0, 0)), 0)
            self.assertFalse(list(Path(tmp).rglob("*.lua")))

    def test_build_cache_recount_and_package(self):
        from generator import renderer
        from generator.osm import OSMFeature
        from knoxbuild.build import build
        from tools.make_map_mod import package as package_mod

        with tempfile.TemporaryDirectory() as tmp:
            ring = [(40.001, 20.001), (40.001, 20.0013), (40.0012, 20.0013),
                    (40.0012, 20.001), (40.001, 20.001)]
            features = [OSMFeature(1, "way", {"building": "yes", "amenity": "police"}, ring)]
            renderer.render(features, 40, 20, 40.002, 20.002, meters_per_tile=1.0,
                            output_dir=tmp, map_name="town")
            cfg = Settings(district_difficulty=1, seed=4)
            self.assertEqual(build(tmp, settings=cfg), 0)
            sidecar = Path(tmp, "town_districts.json")
            first = sidecar.read_bytes()
            site, = json.loads(first)["sites"]
            self.assertGreaterEqual(site["peak"], 60)
            self.assertEqual(build(tmp, settings=cfg), 0)
            self.assertEqual(first, sidecar.read_bytes())
            spawn = Path(tmp, "town_ZombieSpawnMap.bmp")
            pixels = spawn.read_bytes()
            population.recount(tmp, cfg)
            self.assertEqual(pixels, spawn.read_bytes())
            # Only exercise packaging here. Generating actual lots needs the compiler.
            Path(tmp, "lots").mkdir(exist_ok=True)
            Path(tmp, "lots", "0_0.lotpack").touch()
            Path(tmp, "lots", "0_0.lotheader").touch()
            root, _, _ = package_mod(tmp, "Town", "sample", mods_dir=str(Path(tmp, "mods")))
            self.assertTrue(list(Path(root).rglob("KnoxDistricts_sample.lua")))
            self.assertEqual(build(tmp, settings=Settings(seed=4)), 0)
            self.assertFalse(sidecar.exists())
            package_mod(tmp, "Town", "sample", mods_dir=str(Path(tmp, "mods")))
            self.assertFalse(list(Path(root).rglob("KnoxDistricts_sample.lua")))

    def test_actual_military_plan_renders_and_keeps_stairs(self):
        settings = Settings(district_difficulty=1, district_loot=100)
        parent = build_building(20, 14, kind="military", seed=5)
        spec = BasementSpec("installation", "military", 4, -10, -8, np.ones((30, 40), bool))
        b = plan_basement(parent, spec, 5, settings)
        p = districts.profile(parent, b, "military", settings, 5)
        self.assertGreater(p["converted"], 0)
        self.assertEqual([f["z"] for f in p["floors"]], [-4, -3, -2, -1, 0])
        self.assertLess(min(r[0] for r in p["floors"][0]["boxes"]), 0)
        for s in parent.storeys + b.building.storeys:
            bases = {(x, y) for role, x, y, _ in s.furniture if role == "crate"}
            for role, x, y, _ in s.furniture:
                if role == "crate_top":
                    self.assertIn((x, y), bases)
        xml = render_tbx(parent, "test", None) + render_basement(b, "basement", None)
        self.assertLessEqual(xml.count('Name="armystorage"'), 8)  # Name and InternalName
        self.assertIn('type="stairs"', xml)

    def test_shared_quota_and_cellar(self):
        def level(n):
            return SimpleNamespace(rooms=[SimpleNamespace(kind="armystorage") for _ in range(n)],
                                   furniture=[("crate", i, 0, "W") for i in range(n)],
                                   grid=[list(range(1, n+1))])
        ground = SimpleNamespace(storeys=[level(1)])
        basement = SimpleNamespace(building=SimpleNamespace(storeys=[level(112), level(117)]),
                                   dx=-3, dy=0, levels=2)
        p = districts.profile(ground, basement, "office", Settings(district_difficulty=1), 10)
        self.assertEqual(p["converted"], 225)
        self.assertEqual(sum(len(s.furniture) for s in ground.storeys+basement.building.storeys), 5)
        self.assertEqual(districts.floor_score({"storage": 2}, None), 27)
        self.assertEqual(districts._boxes([[1, 0, 1], [1, 0, 1]]), [[0, 0, 1, 2], [2, 0, 1, 2]])

    def test_cap_zeros_water_and_smooth_risk(self):
        cfg = Settings(district_difficulty=1, district_density=100, spawn_density=3)
        sites = districts.compile_sites([record()], districts.options(cfg), 0, None)
        self.assertEqual(sites[0]["floors"][0]["risk"], 50)
        a = districts.field(sites, (30, 30), 10)
        self.assertGreater(a[10, 10], a[10, 14])
        self.assertGreater(a[10, 14], a[10, 20])
        self.assertEqual(a[10, 29], 0)
        water = np.zeros_like(a)
        water[10, 11] = 1
        with patch.object(population, "_ground_shares", return_value=(np.zeros_like(a), water)):
            img, _ = population.build_spawn_map([], 300, 300, 1, __file__, cfg, sites=sites)
            self.assertEqual(img.getpixel((11, 10))[0], 0)
            self.assertEqual(img.getpixel((10, 10))[0], 3)
        for setting in ("spawn_density", "zombies_per_resident", "district_density"):
            cfg = Settings(district_difficulty=1, **{setting: 0})
            img, _ = population.build_spawn_map([], 300, 300, 1, None, cfg, sites=sites)
            self.assertFalse(np.asarray(img).any())

    def test_independent_effects(self):
        for name in districts.EFFECTS:
            cfg = {k: 100 if k == name else 0 for k in districts.EFFECTS}
            site, = districts.compile_sites([record()], cfg, 1, None)
            self.assertEqual(bool(site["cache"]), name == "caches")
            if name != "caches":
                self.assertEqual(bool(site["awards"]), name == "loot")

    def test_rifle_cache_and_awards_share_budget(self):
        cfg = districts.options(Settings(district_difficulty=1, district_caches=100, district_loot=100))
        site, = districts.compile_sites([record()], cfg, 1, "test.tbx")
        self.assertTrue(site["cache"])
        self.assertLessEqual(len(site["awards"]) + int(site["cache"] == "map"), 2)
        cfg.update(loot=0, caches=0)
        site, = districts.compile_sites([record()], cfg, 1, None)
        self.assertEqual((site["awards"], site["cache"]), ([], ""))


@unittest.skipUnless(LuaRuntime, "install lupa to exercise packaged Lua")
class RuntimeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg = Settings.from_dict(dict(district_difficulty=1, **{
            "district_" + k: 100 for k in districts.EFFECTS}))
        sites = districts.write(tmp.name, "test", [record(), record(200)], cfg, None, 300, 300)
        sites[0].update(cache="note", awards=[[-1, "arms"]])
        sites[1].update(cache="map", awards=[])
        path = Path(tmp.name, "test_districts.json")
        data = json.loads(path.read_text())
        data["sites"] = sites
        path.write_text(json.dumps(data))
        package(tmp.name, tmp.name, "test", "Город", (21000, 300))
        self.lua = LuaRuntime()
        self.lua.execute(Path(__file__).with_name("district_stub.lua").read_text())
        self.script = next(Path(tmp.name).rglob("KnoxDistricts_*.lua")).read_text()
        self.maps = next(Path(tmp.name).rglob("KnoxDistrictMaps_*.lua")).read_text()

    def test_single_player(self):
        self.lua.execute(self.script)
        self.lua.execute(self.maps)
        self.lua.execute("""
            assert(stash.buildingX==21205 and stash.buildingY==405 and LootMaps.Init[stash.id])
            tick()
            assert(z.hp==1.5 and z.fast==1 and hearing==3 and z.heard==1)
            z.hp=0.4
            sq.level=0
            tick()
            assert(z.hp==0.4 and z.fast==1)
            OnZombieDead(z)
            OnZombieDead(z)
            assert(#items==1)
            sq.level=-1
            OnFillContainer("armystorage","crate",c)
            OnFillContainer("armystorage","crate",c)
            assert(#items==2 and items[2]=="Base.556Box")
            sq.level=0
            sq.x=21202
            OnFillContainer("office","desk",c)
            assert(#items==3 and items[3].body=="W ~97m  /  X 21105   Y 405   Z -1")
        """)

    def test_ordinary_bonus_needs_real_loot_and_is_shared(self):
        # Drop the note marker from the generated first site, leaving its
        # award in place as a normal room bonus.
        script = self.script.replace(',["note"]={21105,405}', '')
        self.assertNotEqual(script, self.script)
        self.lua.execute(script)
        self.lua.execute("""
            OnFillContainer("armystorage","militarycrate",c)
            assert(#items==0)
            items[1]="existing gear"
            OnFillContainer("office","desk",c)
            assert(#items==1)
            for i=1,4 do OnFillContainer("armystorage","militarycrate",c) end
            assert(#items==2 and items[1]=="existing gear" and items[2]=="Base.556Box")
        """)

    def test_error_restores_hearing_and_health(self):
        self.lua.execute(self.script)
        self.lua.execute("""
            function z:DoZombieStats() self.hp=5 error("engine") end
            tick()
            assert(hearing==3 and z.hp==1.5)
        """)

    def test_npc_exclusion_and_late_death_marker(self):
        self.lua.execute(self.script)
        self.lua.execute("""
            z.data.ProjectALifeUID="x"
            tick()
            assert(z.hp==1 and not z.fast)
            z.data.ProjectALifeUID=nil
            tick()
            z.data.ProjectALifeCorpseOf="actor"
            OnZombieDead(z)
            assert(#items==0)
        """)

    def test_server_and_four_clients(self):
        self.lua.execute("server=true")
        self.lua.execute(self.script)
        self.lua.execute("""
            for i=1,4 do OnClientCommand("KnoxDistricts_test","traits",i,{["7"]=true}) end
            tick()
            assert(z.hp==1.5 and not z.fast and #replies==4)
            z.hp=0.3
            sq.level=0
            OnClientCommand("KnoxDistricts_test","traits",1,{["7"]=true})
            tick()
            assert(z.hp==0.3 and replies[1]["7"]==3)
        """)
        for _ in range(4):
            client = LuaRuntime()
            client.execute(Path(__file__).with_name("district_stub.lua").read_text())
            client.execute("client=true")
            client.execute(self.script)
            client.execute("""
                tick()
                assert(request["7"] and not OnZombieDead and not OnFillContainer)
                OnServerCommand("KnoxDistricts_test","traits",{["7"]=3})
                OnServerCommand("KnoxDistricts_test","traits",{["7"]=3})
                assert(z.hp==1 and z.fast==1 and z.heard==1)
            """)
