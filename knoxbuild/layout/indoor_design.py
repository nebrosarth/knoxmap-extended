"""Retail frontage and public-space fittings for surveyed buildings."""

from collections import defaultdict
from dataclasses import dataclass
from math import hypot

from .. import catalog as C
from .access import door_sides, stair_tiles
from .furnishing import _blocks, _cells_for, _door_tiles, _facing, _is_wall_piece, _wall_edge
from .malls import GLAZED_UNITS
from .openings import _boundary_edges, _outside_runs, _room_at

PUBLIC = {"concourse", "hall", "lobby", "terminal"}
RETAIL = GLAZED_UNITS | {"clothingstore", "restaurantdining", "bank"}


@dataclass(frozen=True)
class Sign:
    name: str
    kind: str
    edges: tuple[tuple[int, int, str], ...]


def _edge_runs(edges):
    groups = defaultdict(list)
    for x, y, d in edges:
        groups[d, y if d == "N" else x].append(x if d == "N" else y)
    for (d, fixed), along in sorted(groups.items()):
        run = []
        for pos in sorted(set(along)):
            edge = (pos, fixed, d) if d == "N" else (fixed, pos, d)
            if run and pos != (run[-1][0] if d == "N" else run[-1][1]) + 1:
                yield run
                run = []
            run.append(edge)
        if run:
            yield run


def _frontages(plan):
    """Room -> gallery walls. Each edge can belong to only one shop."""
    fronts = defaultdict(set)
    for (a, b), wall in _boundary_edges(plan).items():
        for shop, public in ((a, b), (b, a)):
            if (plan.rooms[shop - 1].kind in RETAIL or plan.rooms[shop - 1].tenant) and (
                plan.rooms[public - 1].kind in PUBLIC
            ):
                fronts[shop].update(wall)
    return fronts


def storefronts(floor):
    """Enlarge surveyed openings and place glazing on neighbouring straight wall runs."""
    from shapely.geometry import Point

    plan = floor.plan
    steps = set(floor.access)
    for wall in _frontages(plan).values():
        # Source-wall distances are measured at the middle of the grid edge.
        def gap(edge):
            x, y, d = edge
            return (
                0
                if floor.walls.is_empty
                else floor.walls.distance(Point(x + 0.5 * (d == "N"), y + 0.5 * (d == "W")))
            )

        existing = (set(plan.doors) | plan.open_edge) & wall
        if not existing:
            continue
        glass_candidates = []
        for run in _edge_runs(wall):
            if len(run) < 2:
                continue
            safe = [e for e in run if steps.isdisjoint(door_sides(e))]
            # Only widen where the measured wall actually has a gap. Keep
            # solid walls where Yandex drew one, using a clear display pane.
            for edge in safe:
                if gap(edge) > 0.85 and any(
                    hypot(edge[0] - e[0], edge[1] - e[1]) <= 2 for e in existing
                ):
                    plan.open_edge.add(edge)
            # Convert the middle of long uninterrupted frontage into glass.
            candidates = [e for e in safe if e not in plan.open_edge and e not in plan.doors]
            if len(candidates) >= 2:
                distance = min(
                    hypot(x - a, y - b) for x, y, _ in candidates for a, b, _ in existing
                )
                glass_candidates.append((distance, candidates))
        # Display windows near the shop entrance; keep service walls solid.
        remaining = 6
        for _, run in sorted(glass_candidates):
            selected = run[: min(4, remaining)]
            plan.indoor_glass.update(selected)
            remaining -= len(selected)
            if remaining <= 1:
                break
        plan.doors = [d for d in plan.doors if d not in plan.open_edge]


def place_signs(plan):
    """Assign one physical fascia to each named unit, on a supported wall."""
    used = set()
    fronts = _frontages(plan)
    obstacles = set(plan.doors) | plan.open_edge | plan.railing | set(plan.windows)
    # Glass shop panels support the high-mounted sign, alongside the doorway.
    for index, room in enumerate(plan.rooms, 1):
        if not room.tenant:
            continue
        wall = fronts.get(index, set())
        if not wall:
            wall = {
                e
                for _, run in _outside_runs(plan, index)
                for e in run
                if not any(p in plan.void for p in door_sides(e))
            }
        valid = wall - obstacles - used
        if not valid:
            # Closed interior units can have a fascia above a framed door or
            # on an adjacent solid partition even if no gallery wall remains.
            wall = {
                e for pair, edges in _boundary_edges(plan).items() if index in pair for e in edges
            }
            valid = wall - obstacles - used
        if not valid:
            valid = (set(plan.doors) & wall) - used
        if not valid:
            continue
        entrances = (set(plan.doors) | plan.open_edge) & wall
        candidates = []
        for run in _edge_runs(valid):
            width = min(len(run), 3, max(1, (len(room.tenant) + 5) // 7))
            for start in range(len(run) - width + 1):
                edges = tuple(run[start : start + width])
                x, y, _ = edges[width // 2]
                # Prefer the visible face of the shop on the public side.
                positive = _room_at(plan, x, y) != index
                distance = min((hypot(x - a, y - b) for a, b, _ in entrances), default=0)
                candidates.append((-width * 2 + distance - 0.8 * positive, edges))
        if candidates:
            _, edges = min(candidates)
            used.update(edges)
            plan.indoor_signs.append(Sign(room.tenant, room.kind, edges))


def dress_concourse(floor, rng):
    """Seating and planters in wide gallery bays; keep shop approaches free."""
    plan = floor.plan
    public = {(x, y) for x, y in floor.cells if plan.rooms[plan.grid[y][x] - 1].kind == "concourse"}
    if not public:
        return
    # The generic mall produce bin is visually a crate of fruit. It belongs
    # inside the grocer, not in the gallery of a shopping centre.
    plan.furniture = [
        f for f in plan.furniture if not (f[0] == "shop_bin" and (f[1], f[2]) in public)
    ]
    # If a sign or glass occupies the storefront, its wall must be clear.
    plan.furniture = [
        f
        for f in plan.furniture
        if not (
            _is_wall_piece(f[0])
            and f[0] != "switch"
            and _wall_edge(f[1], f[2], f[3]) in plan.indoor_glass
        )
    ]
    taken = {p for f in plan.furniture for p in _cells_for(*f)}
    no_go = floor.access | _door_tiles(plan)
    no_go |= {p for flight in floor.flights for p in stair_tiles(flight)}
    # An island needs a full 5x5 gallery patch; one extra tile of circulation
    # around a 3-tile row keeps it out of narrow passages and stair landings.
    placed = []
    candidates = sorted(public)
    rng.shuffle(candidates)
    for x, y in candidates:
        if len(placed) >= min(6, max(1, len(public) // 100)):
            break
        patch = {(a, b) for a in range(x - 2, x + 3) for b in range(y - 2, y + 3)}
        if not patch <= public or patch & (taken | no_go):
            continue
        if any(hypot(x - a, y - b) < 7 for a, b in placed):
            continue
        for role, ax, ay, direction in (
            ("plant", x - 1, y, "S"),
            ("chair", x, y, "S"),
            ("chair", x + 1, y, "S"),
        ):
            if direction in C.FURNITURE.get(role, {}):
                plan.furniture.append((role, ax, ay, direction))
                taken.update(_cells_for(role, ax, ay, direction))
        placed.append((x, y))


def furnish_surveyed_shops(floor, rng):
    """Complete fixtures in irregular sales floors that defeated the rectangular planner."""
    from ..interiors import STORES
    plan = floor.plan
    no_go = floor.access | _door_tiles(plan)
    by_room = defaultdict(set)
    for x, y in floor.cells:
        by_room[plan.grid[y][x]].add((x, y))
    for index, room in enumerate(plan.rooms, 1):
        cells = by_room[index]
        if room.kind not in STORES or (not room.tenant and len(cells) < 70):
            continue
        fixtures = [f for f in plan.furniture if (f[1], f[2]) in cells]
        taken = {p for f in fixtures if _blocks(f[0]) for p in _cells_for(*f)}
        doors = {p for edge in plan.doors + list(plan.open_edge)
                 for p in door_sides(edge) if p in cells}
        if not doors:
            continue
        if not any(f[0] == "register" for f in fixtures):
            counters = [f for f in fixtures if f[0] in ("shop_counter", "shop_counter_red")]
            if counters:
                _, x, y, d = min(counters, key=lambda f: min(
                    hypot(f[1]-a,f[2]-b) for a,b in doors))
                plan.furniture.append(("register",x,y,_facing("register",d)))
            else:
                candidates = []
                for x,y in cells - taken - no_go:
                    for d, (dx,dy) in (("N",(1,0)),("W",(0,1))):
                        run = {(x,y),(x+dx,y+dy)}
                        ring = {(a+ox,b+oy) for a,b in run for ox in (-1,0,1) for oy in (-1,0,1)}
                        if ring <= cells and not ring & (taken | no_go):
                            candidates.append((min(hypot(x-a,y-b) for a,b in doors), x,y,d,dx,dy))
                if candidates:
                    _,x,y,d,dx,dy = min(candidates)
                    plan.furniture.extend([("shop_counter",x,y,d),
                                           ("shop_counter",x+dx,y+dy,d), ("register",x,y,d)])
                    taken.update(((x,y),(x+dx,y+dy)))
        if len(cells) < 70:
            continue
        large = len(cells) >= 200
        role = (STORES[room.kind]["rows"] if large else
                "shop_shelf_white" if room.kind == "giftstore" else
                "shop_aisle" if room.kind == "grocery" else "shop_display")
        if role == "bookcases":
            role = "bookshelf"
        target = round(len(cells) * .23)
        variants = [d for d in ("N","W") if d in C.FURNITURE[role]]
        # Wide stores need coherent rows of their own retail fixtures. Leave
        # circulation around each row, and keep mapped doors and stairs clear.
        reserved = set(taken) | no_go
        spots = sorted(cells)
        if large and len(variants) == 2:
            width = max(x for x, _ in cells) - min(x for x, _ in cells)
            height = max(y for _, y in cells) - min(y for _, y in cells)
            variants = ["N" if width >= height else "W"]
            if variants == ["N"]:
                spots.sort(key=lambda p: (p[1], p[0]))
        elif not large:
            rng.shuffle(spots)
        for x,y in spots:
            if len(taken) >= target:
                break
            for d in variants:
                shape = set(_cells_for(role,x,y,d))
                ring = {(a+ox,b+oy) for a,b in shape for ox in (-1,0,1) for oy in (-1,0,1)}
                if not ring <= cells or ring & reserved:
                    continue
                plan.furniture.append((role,x,y,d))
                taken.update(shape)
                reserved.update(ring)
                break
