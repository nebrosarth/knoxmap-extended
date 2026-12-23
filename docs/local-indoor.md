# Local indoor plans

Set `KNOXMAP_LOCAL_INDOOR` to a directory of WGS84 GeoJSON files before rendering
or running `python -m knoxbuild output/<project>`. The directory can contain
multiple buildings. A single file works when it contains all the features.
For a persistent setting, add `local_indoor` with the directory or file path
to the existing `knoxmap_config.json`. The default is `local_indoor/` beside
the app. Both the config and this directory are ignored by Git. Supply survey
files separately and check the source's redistribution terms before publishing
a map derived from them. KnoxMap loads the local files and does not fetch Yandex
data on its own.

Each FeatureCollection needs a stable string in `properties.plan`. The main
collection must have a list in `properties.floors`. Auxiliary collections
share the same plan key and can contain point features. File names and OSM
way IDs have no special meaning. Use longitude, latitude order for every
geometry, including the walls. The importer can correct a constant wall
translation when shared polygon vertices corroborate it.

| Input | Meaning |
| --- | --- |
| Polygon or MultiPolygon, `ft_type_name=indoor-level` | Storey outline, including detached ground pavilions |
| Polygon, `ft_type_name=indoor-level-underground` | Basement outline |
| Polygon, `ft_type_name=indoor-area-void` | Gallery opening with a railing on upper floors |
| Polygon, `kind=corridor`, `service`, or a shop rubric | Circulation, storage, or a furnished shop. `org_ft_type_name` also supplies a rubric. |
| LineString, `kind=wall` | Barrier used to rank opening positions between rooms |
| Point, `kind=stairs`, `fire-stairs`, `escalator`, `elevator` | Vertical anchors. Reuse coordinates on consecutive served floors. |
| Point, `kind=entrance`, `toilet`, `office`, `arcade` | Facade entry or interior fixture. Toilet labels can also use `category=urban-service-toilet`. |

Use `properties.level` on each feature. Level 1 becomes game storey 0.
Supply an outline and at least one area for each consecutive positive level.
The building with the highest intersection-over-union covering at least 55%
of the ground plan wins. Ordinary OSM rooms keep their zero-based convention.
The renderer embeds the plan in the project's building GeoJSON. A build refreshes
matching local data in memory and can reuse the embedded plan if the external
files are temporarily unavailable. A fresh export without a local source uses
the ordinary OSM input.

The map footprint and storey limit still apply. The adapter fits one integer
translation, clips geometry to the lot and rasterises rooms at tile centres.
The upper floor keeps its largest connected component. Escalator anchors
use walkable vanilla escalator tiles when there is room for their landings and
glass sides. Matching stops on adjacent floors can be offset where the survey
marks opposite ends of a flight. Lift doors are vanilla tiles. Riding them requires
a compatible lift mod. Surveyed level -1 reserves a basement and can use a
separate stairwell when the above-ground stairs do not reach it. A survey
without level -1 does not receive a procedural basement. Oversized split
buildings use the stock planner. Missing floor space or incompatible stair openings trigger a
warning and procedural fallback.

Run `python -m unittest tests.test_local_indoor tests.test_indoor_signs` without
any data files. With surveys configured, `python tools/smoke_local_indoor.py`
checks that each plan attaches to its own footprint. For an actual plan, rebuild and inspect the per-building audit
in `build_cache.json` and the compiled map.


Named points from the same plan with a retail or foodservice `category` and
`name` are associated with the corresponding room on the same level. Surveyed
shops can get glazed gallery frontages, fixtures facing the correct public
entrance, and a wall-mounted fascia. The text is painted into generated tile
sprites, including Cyrillic; the colors are illustrative shop designs.

The normal Install step (`tools/make_map_mod.py`) includes the generated
texture pack and tile definitions based on the actual compiled tile names.
The local `tools/render_lots.py` preview also understands these sprites.
`KNOXMAP_SIGN_TILEDEF_ID` can override the default mod-specific tile-definition
number if it overlaps another installed tile mod. Use a different ID for each
installed map if a collision occurs.


## Release and Workshop packaging

KnoxMap ships the generators `knoxbuild/indoor_signs.py` and
`knoxbuild/viewpoint_signs.py`. Sign artwork and models are created on demand
from the map's TBX metadata using Pillow and an installed bold font (Arial or
DejaVu Sans). The generated OBJ meshes are simple wall panels and have no
dependency on third-party meshes or game artwork.

Every generated map with signs receives these files in its own mod folder:

- `common/media/texturepacks/knoxmap_indoor_signs_*.pack`
- `common/media/knoxmap_indoor_signs_*.tiles` and matching `mod.info` entries
- `common/media/knoxmap-viewpoint-signs/package.properties` and its OBJ, MTL
  and PNG files
- `common/media/lua/client/KnoxMap_ViewpointSigns.lua`

The Lua registration activates when Viewpoint is installed. There is no
mandatory Viewpoint dependency. Restart the game to register updated models.
Publish the complete map mod through the normal Workshop export
(`tools/make_map_workshop.py`), which copies all four sets of files.
The models and textures live with the map that uses their sprite IDs, so a
separate general-purpose model mod is unnecessary. Generated assets belong in
the map output and its Workshop package; the KnoxMap repository contains their
source generators and tests.
