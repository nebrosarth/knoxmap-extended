"""Road bridges. Work in along-road distances so split ways and bends share a span."""
import math
import re

from shapely.geometry import LineString


def clearance(tags, wet_m):
    # OSM maxheight is the vehicle limit ON the road. Only the underside
    # clearance describes the height of the deck above the river.
    for key in ("bridge:clearance", "maxheight:below", "min_height"):
        match = re.fullmatch(r"([0-9]+(?:[.,][0-9]+)?)\s*m?", str(tags.get(key, "")).strip())
        if match:
            value = float(match[1].replace(",", "."))
            if 0 < value <= 100:
                return value
    return min(18, max(2, round(wet_m / 45)))


def _node(line, s, offset):
    a = line.interpolate(max(0, s - 2))
    b = line.interpolate(min(line.length, s + 2))
    centre = line.interpolate(s)
    scale = offset / max(0.001, a.distance(b))
    return (math.floor(centre.x - (b.y - a.y) * scale),
            math.floor(centre.y + (b.x - a.x) * scale))


def _piece(plan, start, end, z, colour, kind, index=0):
    dx, dy = (b - a for a, b in zip(start, end))
    if kind == "b":
        # A tie is drawn from both sides to its exact, often half-tile midpoint.
        sheet = f"knoxbridge_{colour}b{dx+32:02x}{dy+32:02x}"
    elif max(abs(dx), abs(dy)) > 7:
        return  # hairpin turn outside the modular panel range
    else:
        sheet = f"knoxbridge_{colour}{kind}{dx+7:x}{dy+7:x}"
    layer = {"r": "Furniture2", "t": "Furniture3", "v": "Furniture3",
             "b": "WallFurniture"}[kind]
    plan.put(*start, z, layer, f"{sheet}_{index:03d}")


def _tie(plan, a, b, z, colour, offset):
    if abs(b[0]-a[0]) + abs(b[1]-a[1]) <= 27:
        _piece(plan, a, b, z, colour, "b", offset)
        _piece(plan, b, a, z, colour, "b", offset)


def plan_span(plan, run, deck, parts, water, width, mpt, proj):
    if run.length < 36 or width < 5 or run.length * mpt < 45:
        return
    ways = [p for p in parts if p[1].intersection(run).length > 0]
    if not ways or not any(p[0].tags.get("bridge") not in (None, "no") for p in ways):
        return
    wet = run.intersection(water)
    channel = max(getattr(wet, "geoms", [wet]), key=lambda g: g.length, default=None)
    if channel is None or channel.length * mpt < 18:
        return
    tags = {}
    for part in ways:
        tags.update(part[0].tags)
    line = run
    if deck is not None:
        x, y, u, v = deck.bounds
        if u - x > v - y:
            line = LineString([(x, (y+v)/2), (u, (y+v)/2)])
        else:
            line = LineString([((x+u)/2, y), ((x+u)/2, v)])
        width = min(u - x, v - y)
    wet_m = channel.length * mpt
    centre = line.project(channel.interpolate(0.5, normalized=True))
    ox, oy = getattr(proj, "offset_x", 0), getattr(proj, "offset_y", 0)
    coords = [[round(x + ox, 3), round(y + oy, 3)] for x, y in line.coords]
    height = min(clearance(tags, wet_m), line.length * mpt / 28)
    # Keep every river crossing under the asphalt, including split channels.
    # Express them along the final deck so the mask survives chunk translation.
    channels = []
    for part in getattr(wet, "geoms", [wet]):
        if part.geom_type == "LineString" and part.length > 0:
            channels.append(sorted(line.project(part.interpolate(s)) for s in (0, part.length)))
    plan.spans.append(dict(id=str(sorted(p[0].osm_id for p in ways)), coords=coords,
                           channels=channels,
                           width=width, clearance=round(height, 2), centre=round(centre, 2)))
    plan.bridges += 1

    structure = tags.get("bridge:structure", tags.get("bridge", "yes"))
    arch = structure in ("arch", "tied_arch", "through_arch", "bowstring")
    infer = structure == "yes" and tags.get("bridge:movable", "no") == "no"
    arch = arch or (infer and wet_m >= 180 and width * mpt >= 7)
    truss = arch or structure == "truss" or (infer and wet_m >= 75)
    paint = tags.get("bridge:colour", tags.get("colour", ""))
    colour = {"blue": "b", "green": "g", "red": "r", "#ff0000": "r"}.get(
        paint.lower(), "r" if arch and not paint else "s")
    # Keep one taller central opening, with smaller, low lattice side spans.
    opening = min(240 / mpt, max(36, channel.length * 0.36),
                  1.8 * min(centre, line.length - centre))
    rise = min(18, int(opening * 0.10)) if arch else 0
    count = max(1, round((line.length - 6) / 4))
    lit = tags.get("lit") in ("yes", "automatic", "24/7")
    # PZ paints squares back to front. Anchor the kerb on the nearer
    # square so that the following road tile cannot cover the bottom half.
    reverse = sum(line.coords[0]) < sum(line.coords[-1])
    last = None
    for i in range(count + 1):
        s = 3 + (line.length - 6) * i / count
        pair = [_node(line, s, side * (width / 2 - 0.85)) for side in (-1, 1)]
        distance = abs(s - centre)
        lattice = truss and distance <= max(opening / 2, channel.length * 0.48)
        # Half-metre increments avoid a stair-stepped crown on long arches.
        base = round(2 * rise * max(0, 1 - (2 * distance / max(1, opening)) ** 2))
        if last:
            old_pair, old_base, old_lattice = last
            for a, b in zip(old_pair, pair):
                near, far = (b, a) if reverse else (a, b)
                _piece(plan, near, far, 0, colour, "r")
                if lattice and old_lattice:
                    level, rem = divmod(old_base, 6)
                    for z in range(level):
                        _piece(plan, a, a, z, colour, "v")
                    delta = base - old_base
                    _piece(plan, a, b, level, colour, "t", rem * 9 + delta + 4)
            if old_lattice and not lattice:
                for a in old_pair:
                    _piece(plan, a, a, 0, colour, "v")
        if lattice and base >= 8 and i % 3 == 0:
            level, rem = divmod(base, 6)
            _tie(plan, *pair, level, colour, rem)
        if lit and i % 8 == 3 and width >= 8:
            # Halfway between the truss posts and inside the collision rail.
            # A street lamp sharing a square with a fence is culled by PZ.
            for side, (a, b) in zip((-1, 1), (pair, pair[::-1])):
                dx, dy = b[0] - a[0], b[1] - a[1]
                lamp = (9 if dx > 0 else 11) if abs(dx) > abs(dy) else (10 if dy > 0 else 8)
                pos = _node(line, s - 2, side * (width / 2 - 1.65))
                plan.put(*pos, 0, "FloorFurniture", f"lighting_outdoor_01_{lamp}")
        last = pair, base, lattice
