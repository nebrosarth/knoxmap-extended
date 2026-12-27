# Automatic district difficulty

Enable **Gameplay → Automatic district difficulty**. Expand the advanced gameplay
settings to adjust the seven percentages. All are independent. Zero disables an
effect. The master switch defaults to off. This feature adds no external mod
dependencies, quests, item definitions or overlays.

Run **Build → Compile → Install** and use a fresh test world with the same map
on server and clients. Use the KnoxLots compiler for underground buildings.
Recount can redraw the density layer from an existing build. It cannot change
buildings, roll rewards or update the shipped Lua. An installed Workshop map
does not contain the generator project needed for a rebuild.

| Setting | Default | Effect at maximum danger |
|---|---:|---|
| Approach density | 65 | Add up to 5.2 people per spawn pixel before the existing conversion, zone multiplier and cap. Water is still excluded. |
| Sprinters | 5 | 5% chance to upgrade a standing zombie. Existing sprinters stay sprinters. |
| Acute hearing | 20 | 20% chance to sample pinpoint hearing on the AI client or in single player. |
| Tough zombies | 25 | 25% chance for 1.5 times current health on first observation. |
| Container balance | 80 | Keep up to five arms rooms and ten rooms per other supply category. Roll limited bonuses with up to 80% probability. |
| Corpse supplies | 6 | 6% chance of one bandage, battery or lighter. |
| Hidden caches | 15 | 15% chance of one cache when a site qualifies and has a free reward slot. |

## How a build works

The generator records each floor's occupied tiles and rates it from 0 to 100
using the building use, room categories and number of repeated stores before
thinning. Depth has no bonus. Exterior pressure uses the highest nearby value
with quadratic falloff over 18 + peak tiles from the above-ground bounds.
Interior checks use the level and the actual occupied rectangles. Ordinary
ground-floor rooms of high-value sites have reduced danger. Hand-built presets
retain their original furniture and use bounding boxes and building use only.

The same code runs for whole and stitched maps. The local coordinates in
`<map>_districts.json` are shifted once at packaging using the project origin.
The JSON is an authoring diagnostic and lists spoilers. The mod only needs the
generated Lua files, bundled by Install. Players who inspect mod source can
also see the locations.

Supply limits apply to one generated building and its own basement. Distinct
lots in a compound count separately. The room quota is floor(400 / strength)
for arms and floor(800 / strength) for other supply categories. Surplus stores
become halls. Remaining specialist rooms keep up to floor(300 / strength)
recognized storage pieces. In oversized complexes, bedrooms and offices keep
up to floor(100 / strength) of those pieces. Ordinary items still come from
the game's loot tables. This limits opportunities, not the exact item count.

There are at most floor(peak / 30) extra reward slots. The existing guaranteed
rifle reserves one if selected. A qualifying site with peak at least 50 and
stockable furniture can reserve one for a cache. Remaining slots are rolled
per floor and category and need a matching nonempty container. The save-wide
ledger prevents a second award after refilling. Extra items are direct additions
and do not individually use the sandbox rarity curves. No player equipment is
removed. A-Life's own looting rules can still take items.

A cache is either a vanilla ToolsCache1 stash on an annotated paper map or a
reserved supply in a matching container. A SheetPaper2 in another building
can point to the second kind. Bearing and approximate distance are measured
from the desk, cabinet or counter where the paper appeared. X/Y are a point
inside the surface building and Z is the supply floor. Notes do not create or
unlock items. PZ decides if an annotated map appears and when its stash is
created. No public marker, reading event or custom inventory UI is added.

## Validation and known limits

Run `python -m pytest -o addopts="" tests/test_districts.py tests/test_chunked_build.py`.
Install lupa for the Lua 5.1 tests. They exercise generated code with simulated
engine events, including four clients. Packaging tests use placeholder cell
files. Neither test runs the game.

The server samples loaded zombies every 15 ticks. First observation is an
approximation to spawn. Traits use actor mod data and are requested by online
ID. Never recalculate from the current district on a client. Persisting the
actor data through unloading, server restart or ID reuse depends on B42.
The server changes health and handles drops. Sprinter assignment uses
`doSprinter`. Hearing uses a temporary local ZombieLore.Hearing override around
`DoZombieStats`, restoring the previous value and health even on a failed
stats call. The dedicated server skips that override. B42 may re-roll other
traits or overwrite client changes. Set hearing to zero to avoid this path.

Before using a long-lived B42.23 save, check the following on a four-player server.

1. Try each slider individually. Compare the same seed with the master off,
   then with Viewpoint and A-Life present. Verify NPCs and their corpses are unaffected.
2. Wound a sprinter, lead it upstairs and outdoors, change AI owner, reconnect,
   unload the area and restart. Check speed, hearing, health and a single death drop.
3. Reopen and respawn containers after storing player gear. Check award counts
   across clients with A-Life PickedOver both on and off.
4. Read, pass and reread the physical papers. Check map bounds, earlier visits,
   personal discovery and underground supplies. Confirm the engine creates
   each annotated stash at most once.
