"""Generate danger from the actual plans, before WorldEd flattens the population layer.

All coordinates here are local tiles. The mod packager applies the world origin.
"""
from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

import knoxfiles

EFFECTS = ("density", "speed", "hearing", "toughness", "loot", "corpses", "caches")
GROUPS = {
    "arms": (82, "armystorage policestorage policegunstorage armory gunstore gunstorestorage armysurplus hunting"),
    "medical": (65, "medical clinic pharmacy pharmacystorage medicalstorage hospitalroom surgery"),
    "tools": (51, "warehouse mechanic toolstore firestorage firegarage"),
    "food": (39, "grocery grocerystore supermarket grocerystorage restaurantkitchen"),
    "general": (24, "storage officestorage"),
}
ROOMS = {room.lower(): group for group, (_, names) in GROUPS.items() for room in names.split()}
USES = {"military": 76, "police": 63, "hospital": 60, "medical": 55,
        "industrial": 39, "warehouse": 43, "mall": 49, "school": 32,
        "apartment": 23, "office": 25, "commercial": 30}
STORAGE = frozenset(("metal_rack", "crate", "shelf", "filing_cabinet", "locker",
                     "counter", "bookshelf", "metal_shelf", "fridge", "cabinet",
                     "gun_rack", "display_case", "tool_cabinet", "gun_locker",
                     "shop_shelf", "shop_shelf_white", "shop_counter", "shop_case",
                     "shop_fridge_double", "wall_cabinet", "wardrobe", "wardrobe2",
                     "dresser", "nightstand"))


def options(settings):
    if not getattr(settings, "district_difficulty", 0):
        return {}
    values = {k: getattr(settings, "district_" + k) for k in EFFECTS}
    return values if any(values.values()) else {}


def _boxes(grid):
    """Cover occupied tiles exactly, including courtyards and setbacks."""
    active = {}
    boxes = []
    for y, row in enumerate(grid):
        start = None
        current = {}
        for x, v in enumerate([*row, 0]):
            if v and start is None:
                start = x
            elif not v and start is not None:
                key = start, x
                if key in active:
                    rect = active[key]
                    rect[3] += 1
                else:
                    rect = [start, y, x - start, 1]
                    boxes.append(rect)
                current[key] = rect
                start = None
        active = current
    return boxes


def floor_score(counts, use):
    """Only room contents and use affect danger, never the sign of z."""
    scores = [USES.get(use, 10)]
    for group, (base, _) in GROUPS.items():
        n = sum(q for name, q in counts.items() if ROOMS.get(name) == group)
        if n:
            scores.append(base + min(18, 3 * (n.bit_length() - 1)))
    return max(scores)


def _storage(role):
    return (role in STORAGE or role.startswith(("shelf_", "counter_", "shop_shelf_",
                                               "filing_cabinet_", "wardrobe_", "dresser_")))


def _thin(storeys, strength, seed):
    # A finite quota per category shared across storeys AND basement. Spread
    # rooms round-robin across floors, with a seeded choice within each floor.
    groups = defaultdict(lambda: defaultdict(list))
    for z, st in storeys.items():
        for i, room in enumerate(st.rooms, 1):
            group = ROOMS.get(room.kind)
            if group:
                groups[group][z].append(i)
    rng = np.random.default_rng(int(seed) % (2 ** 64))
    removed = 0
    limits = {}
    for group, floors in groups.items():
        for indices in floors.values():
            rng.shuffle(indices)
        ordered = [(z, ids[i]) for i in range(max(map(len, floors.values())))
                   for z, ids in sorted(floors.items()) if i < len(ids)]
        quota = (4 if group == "arms" else 8) * 100 // strength
        for index, key in enumerate(ordered):
            z, i = key
            if index >= quota:
                storeys[z].rooms[i - 1].kind = "hall"
                removed += 1
            limits[key] = 0 if index >= quota else 3 * 100 // strength
    # In a complex large enough to have converted stores, curtail repeated
    # incidental supplies too. Beds, chairs, desks, plumbing and doors stay.
    if removed:
        for z, st in storeys.items():
            for i, room in enumerate(st.rooms, 1):
                if room.kind in ("bedroom", "office"):
                    limits[z, i] = 100 // strength
    for z, st in storeys.items():
        kept = []
        bases = set()
        for obj in st.furniture:
            role, x, y, _ = obj
            # A second crate shares the base crate's tile. Never leave a
            # floating top behind or let a stack bypass the container limit.
            if not (0 <= y < len(st.grid) and 0 <= x < len(st.grid[y])):
                kept.append(obj)
                continue
            if role == "crate_top" and (x, y) not in bases:
                continue
            if _storage(role) or role == "crate_top":
                key = z, st.grid[y][x]
                if key in limits:
                    if limits[key] == 0:
                        continue
                    limits[key] -= 1
            if role == "crate":
                bases.add((x, y))
            kept.append(obj)
        st.furniture[:] = kept
    return removed


def profile(plan, below, kind, settings, seed):
    """Called in the layout worker. Return only JSON-safe data for the cache."""
    cfg = options(settings)
    if not cfg:
        return None
    storeys = dict(enumerate(plan.storeys))
    if below:
        storeys.update(enumerate(below.building.storeys, -below.levels))
    scores = {z: floor_score(Counter(r.kind for r in st.rooms), kind if z >= 0 else None)
              for z, st in storeys.items()}
    removed = _thin(storeys, cfg["loot"], seed) if cfg["loot"] else 0
    floors = []
    for z, st in sorted(storeys.items()):
        boxes = _boxes(st.grid)
        if not boxes:
            continue
        if z < 0:
            for rect in boxes:
                rect[0] += below.dx
                rect[1] += below.dy
        # A note needs a real stockable container on the specified floor.
        stock = {st.grid[y][x] for role, x, y, _ in st.furniture
                 if _storage(role) and 0 <= y < len(st.grid) and 0 <= x < len(st.grid[y])}
        groups = sorted({ROOMS[r.kind] for i, r in enumerate(st.rooms, 1)
                         if i in stock and r.kind in ROOMS}, key=lambda g: -GROUPS[g][0])
        floors.append(dict(z=z, risk=scores[z], boxes=boxes, groups=groups))
    return dict(floors=floors, converted=removed)


def _roll(key, channel):
    return int.from_bytes(hashlib.blake2s(f"{key}/{channel}".encode(), digest_size=4).digest(),
                          "big") % 10000


def compile_sites(records, cfg, seed, rifle):
    sites = []
    for file, x, y, w, h, levels, kind, plan in sorted(records, key=lambda row: row[0]):
        if plan is None:  # hand-built presets have no editable floor plan
            plan = dict(converted=0, floors=[
                dict(z=z, risk=USES.get(kind, 10), boxes=[[0, 0, w, h]], groups=[])
                for z in range(levels)])
        floors = [dict(f) for f in plan["floors"]]
        ground = next((f for f in floors if f["z"] == 0), None)
        if not ground:
            continue
        peak = max(f["risk"] for f in floors)
        if peak >= 60:
            ground["risk"] = max(ground["risk"], peak // 2)
        bx, by, bw, bh = max(ground["boxes"], key=lambda b: b[2] * b[3])
        key = f"{seed}/{x}/{y}"
        targets = sorted([(f["risk"], f["z"], g) for f in floors for g in f["groups"]],
                         reverse=True)
        budget = max(0, peak // 30 - int(file == rifle))
        cache = ""
        if peak >= 50 and targets and budget and _roll(key, "cache") < cfg["caches"] * peak:
            cache = "map" if _roll(key, "paper") < 5000 else "note"
            budget -= 1
        awards = []
        if cache == "note":
            awards.append(list(targets[0][1:]))
        for i, (risk, z, group) in enumerate(targets[len(awards):]):
            if budget and _roll(key, str(i)) < cfg["loot"] * risk:
                awards.append([z, group])
                budget -= 1
        sites.append(dict(file=file, x=x, y=y, w=w, h=h, floors=floors,
                          anchor=[x + bx + bw // 2, y + by + bh // 2],
                          peak=peak, radius=18 + peak, converted=plan["converted"],
                          awards=awards, cache=cache))
    return sites


def write(out_dir, name, records, settings, gun_cache, width, height):
    path = Path(out_dir) / f"{name}_districts.json"
    cfg = options(settings)
    if not cfg:
        path.unlink(missing_ok=True)
        return []
    sites = compile_sites(records, cfg, settings.seed, (gun_cache or {}).get("building"))
    knoxfiles.write(str(path), dict(settings=cfg, sites=sites, width=width, height=height))
    return sites


def field(sites, shape, step):
    """Smooth falloff from the surface building. Nearby uses never stack above 100%."""
    result = np.zeros(shape, dtype=np.float32)
    for site in sites:
        x, y, r = site["x"], site["y"], site["radius"]
        right, bottom = x + site["w"], y + site["h"]
        x0, y0 = max(0, (x - r) // step), max(0, (y - r) // step)
        x1 = min(shape[1], (right + r) // step + 1)
        y1 = min(shape[0], (bottom + r) // step + 1)
        if x1 <= x0 or y1 <= y0:
            continue
        xx = (np.arange(x0, x1) + 0.5) * step
        yy = (np.arange(y0, y1) + 0.5) * step
        dx = np.maximum(0, np.maximum(x - xx, xx - right))
        dy = np.maximum(0, np.maximum(y - yy, yy - bottom))
        falloff = np.maximum(0, 1 - np.hypot(dx, dy[:, None]) / r)
        area = result[y0:y1, x0:x1]
        np.maximum(area, site["peak"] * 0.01 * falloff ** 2, out=area)
    return result
