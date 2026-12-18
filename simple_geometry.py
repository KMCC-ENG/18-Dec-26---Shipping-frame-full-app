"""One primary member of the simplified beam analysis, in frame coordinates.

Keep the detailed solver's profiles, cut and continuity rules. Explicit through-
web holes are a separate local net-section approximation. Their transverse
slices may separate the upper and lower ligaments. This exception is applied
only to material removed by those holes, never to the underlying gross member.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from functools import lru_cache
import math

from shapely.affinity import translate
from shapely.geometry import box
from shapely.ops import unary_union

from frame_geometry import (
    Geometry,
    ModelError,
    Section,
    _pad_profile,
    _validate_manual,
    polygons,
    section_properties,
)


def _number(v, name, positive=False):
    if type(v) not in (int, float) or not math.isfinite(v) or (positive and v <= 0):
        raise ModelError(f"Enter a {'positive ' if positive else ''}finite value for {name}.")
    return float(v)


def _manual(b, free):
    """Euler–Bernoulli needs no shear area. A and I alone do not imply a width."""
    p = b["manual"]
    for k in ("A", "I", "ctop", "cbottom"):
        _number(p.get(k), f"manual {k}", True)
    h = p["ctop"] + p["cbottom"]
    if p["I"] > p["A"] * p["ctop"] * p["cbottom"] * (1 + 1.0e-9):
        raise ModelError("The manual inertia exceeds the bound from the given area and extreme fibres.")
    width = p.get("width")
    if width is not None:
        _number(width, "manual section width", True)
    if free:
        for k in ("Iyy", "cleft", "cright", "Izy"):
            _number(p.get(k), f"manual {k} for free lateral bending", k != "Izy")
        width = p["cleft"] + p["cright"]
    if width is not None:
        # Run the existing envelope checks, excluding unused shear area data.
        params = dict(p, As=p["A"], width=width)
        _validate_manual(dict(b, manual=params), dict(coupled_bending=free, timoshenko=False))
    left, right = (p["cleft"], p["cright"]) if free else ((width or 0.0) / 2,) * 2
    return Section(
        p["A"],
        b["y"] + p["cbottom"],
        0.0,
        p["I"],
        p["Iyy"] if free else 0.0,
        p["Izy"] if free else 0.0,
        b["y"],
        b["y"] + h,
        -left,
        right,
    )


def _cuts(model, b, overrides):
    if not b.get("auto_cut", True):
        return []
    coils = model.get("coils", [])
    if set(overrides) - {c["id"] for c in coils}:
        raise ModelError("A cut radius refers to a missing coil. Review the scallops.")
    result = []
    for c in coils:
        override = overrides.get(c["id"])
        r = _number(c.get("r") if override is None else override, f"{c['id']} steel cut radius")
        if r < 0:
            raise ModelError(f"{c['id']} steel cut radius cannot be negative.")
        if r == 0:
            continue
        for k in ("x", "y"):
            _number(c.get(k), f"{c['id']} cut {k}")
        result.append(dict(c, r=r))
    return result


def _hole(b, hole):
    x, y, z, d, t = (
        _number(hole.get(k), f"web hole {k}", k in ("diameter", "t"))
        for k in ("x", "y", "z", "diameter", "t")
    )
    if x - d / 2 < b["x"] or x + d / 2 > b["x"] + b["length"]:
        raise ModelError("A web hole extends beyond the beam ends. Review the hole locations.")
    return (x, b["y"] + y, d / 2, z - t / 2, z + t / 2)


def _chord(hole, x):
    xc, yc, r, z0, z1 = hole
    dx = abs(x - xc)
    if dx >= r:
        return None
    dy = math.sqrt((r - dx) * (r + dx))
    return box(z0, yc - dy, z1, yc + dy)


def _check_holes(holes, coils):
    for i, (x, y, r, z0, z1) in enumerate(holes):
        for u, v, rad, a, b in holes[:i]:
            if min(z1, b) > max(z0, a) and math.hypot(u - x, v - y) < r + rad:
                raise ModelError("Two local web holes overlap. Check for a duplicate hole.")
        for c in coils:
            if math.hypot(c["x"] - x, c["y"] - y) < r + c["r"]:
                raise ModelError("A local web hole intersects a scallop. Review the cut geometry.")


def _crossings(coils):
    """Longitudinal switches in the envelope of two circular cuts."""
    for i, c in enumerate(coils):
        x, y, r = c["x"], c["y"], c["r"]
        for q in coils[:i]:
            dx, dy, other = q["x"] - x, q["y"] - y, q["r"]
            d = math.hypot(dx, dy)
            if d == 0 or d > r + other or d < abs(r - other):
                continue
            along = (r * r - other * other + d * d) / (2 * d)
            side = math.sqrt(max(0.0, r * r - along * along))
            for offset in (-side, side):
                yield x + (along * dx - offset * dy) / d


def _step_edges(edges, x0, x1):
    """Merge only roundoff from e.g. x0 + start + length vs x0 + length."""
    stations = [x0]
    eps = 4 * math.ulp(max(1.0, abs(x0), abs(x1)))
    for x in sorted(edges):
        if x - stations[-1] > eps and x < x1 - eps:
            stations.append(x)
    stations.append(x1)
    return stations


def _segments(b, blocks, geo, holes, events):
    """Precompute exact one-sided gross material and pad outlines at steps."""
    x0 = b["x"]
    edges = {x0, x0 + b["length"]}
    parts, pads = [], []
    for c, p in zip(b["components"], geo._profiles[b["id"]]):
        a = x0 + c.get("start", 0.0)
        end = a + c.get("length", b["length"])
        parts.append((a, end, translate(p, yoff=b["y"])))
        edges.update([a, end])
    for q in blocks:
        a, end = q["x"] - q["length"] / 2, q["x"] + q["length"] / 2
        pads.append((a, end, _pad_profile(q)))
        edges.update([a, end])
    edges = _step_edges(edges, x0, x0 + b["length"])
    events.update(edges)
    segments = []
    coils = geo.model["coils"]
    for left, right in zip(edges, edges[1:]):
        midpoint = (left + right) / 2
        gross = unary_union([p for a, e, p in parts if a < midpoint < e])
        if gross.is_empty:
            raise ModelError(f"No component spans x={left:g} to {right:g} in.")
        active_pads = [p for a, e, p in pads if a < midpoint < e]
        # All profile vertex crossings, including inner walls and curve chords.
        levels = {
            y for p in polygons(gross) for ring in [p.exterior, *p.interiors] for _, y in ring.coords
        }
        active_cuts = []
        for c in coils:
            x, y, r = c["x"], c["y"], c["r"]
            if (
                math.hypot(
                    max(0.0, left - x, x - right), max(0.0, gross.bounds[1] - y, y - gross.bounds[3])
                )
                >= r
            ):
                continue
            active_cuts.append(c)
            events.update((x - r, x, x + r))
            for h in levels:
                if abs(h - y) < r:
                    dx = math.sqrt(max(0.0, r * r - (h - y) ** 2))
                    events.update(t for t in (x - dx, x + dx) if left < t < right)
        events.update(t for t in _crossings(active_cuts) if left < t < right)
        local_holes = []
        for hole in holes:
            # The widest chord on this segment must fit entirely inside steel.
            # All narrower chords are subsets, and coil overlap is checked above.
            chord = _chord(hole, min(right, max(left, hole[0])))
            if chord is None:
                continue
            if chord.difference(gross).area > 1.0e-8 * chord.area:
                raise ModelError(
                    f"Web hole at x={hole[0]:g} in does not fit the steel. "
                    "Check the vertical datum, web midplane z and thickness."
                )
            local_holes.append(hole)
        segments.append((gross, active_pads, active_cuts, local_holes))
    return edges, segments


class BeamSections:
    """Station evaluator for one beam.

    cuts maps coil IDs to steel radius overrides, zero to omit a cut. The
    original Design controls whether this beam takes any coil cuts. holes is
    a list of {x, y, diameter, z, t} with x in the frame datum, y above the
    beam origin and z at the mid-thickness of the wall in section coordinates.
    """

    def __init__(self, model, bid, *, cuts=None, holes=None, free=False):
        found = [b for b in model["beams"] if b["id"] == bid]
        if len(found) != 1:
            raise ModelError(f"Missing or duplicate beam {bid}.")
        b = found[0]
        self.x0 = _number(b.get("x"), f"{bid} start x")
        self.x1 = self.x0 + _number(b.get("length"), f"{bid} length", True)
        _number(b.get("y"), f"{bid} elevation")
        if not self.x0 < self.x1 or not math.isfinite(self.x1):
            raise ModelError("Beam endpoints must be finite and distinct.")
        self.manual = b.get("section_type") == "Custom properties"
        self.free = free
        blocks = [q for q in model.get("blocks", []) if q["beam"] == bid]
        coils = _cuts(model, b, cuts or {})
        if self.manual:
            if holes or blocks or coils:
                raise ModelError(
                    f"{bid} needs a section outline to resolve local holes, cuts or blocks."
                )
            self.breaks = [self.x0, self.x1]
            self._manual = _manual(b, free)
            return
        if not b.get("section_type") or not b.get("components"):
            raise ModelError(f"Choose a section for {bid}.")
        if b["section_type"] == "Section + flat bar" and b.get("bar_placement", "") is None:
            raise ModelError(f"Choose the flat bar placement for {bid}.")
        for c in b["components"]:
            if not c.get("shape"):
                raise ModelError(f"Choose a component shape for {bid}.")
            if c["shape"] != "Custom draw":
                for field in ("h", "w") if c["shape"] == "Flat bar" else ("h", "w", "t"):
                    _number(c.get(field), f"{bid} component {field}", True)
            for field in ("dy", "dz", "rotation"):
                _number(c.get(field, 0.0), f"{bid} component {field}")
            start = _number(c.get("start", 0.0), f"{bid} component start")
            length = _number(c.get("length", b["length"]), f"{bid} component length", True)
            if start < 0 or start + length > b["length"] + 1.0e-9:
                raise ModelError(f"Component extent outside {bid}.")
        for q in blocks:
            for k in ("x", "y", "z", "length", "depth", "height"):
                _number(q.get(k), f"{bid} pad {k}", k in ("length", "depth", "height"))
            if (
                q["x"] - q["length"] / 2 < self.x0 - 1.0e-9
                or q["x"] + q["length"] / 2 > self.x1 + 1.0e-9
            ):
                raise ModelError(f"Welded block extends outside {bid}.")
            for coil in model.get("coils", []):
                if any(coil.get(k) is None for k in ("x", "y", "r")):
                    raise ModelError("Complete coil positions and radii to check the welded blocks.")
                dx = max(0.0, abs(q["x"] - coil["x"]) - q["length"] / 2)
                dy = max(0.0, q["y"] - coil["y"], coil["y"] - q["y"] - q["height"])
                if math.hypot(dx, dy) < coil["r"] - 1.0e-8:
                    raise ModelError(f"Welded block {q['id']} overlaps coil {coil['id']}.")
        geo = Geometry(dict(beams=[b], coils=coils, blocks=blocks, analysis=model.get("analysis", {})))
        geo.validate_continuity()
        holes = [_hole(b, h) for h in holes or ()]
        _check_holes(holes, coils)
        events = {u for x, y, r, z0, z1 in holes for u in (x - r, x, x + r)}
        self._edges, segments = _segments(b, blocks, geo, holes, events)
        self.breaks = sorted(u for u in events if self.x0 <= u <= self.x1)

        @lru_cache(maxsize=4096)
        def sample(index, x):
            gross, pads, local_cuts, local_holes = segments[index]
            parent = geo._cut(gross, x) if local_cuts else gross
            net = unary_union([parent, *pads]) if pads else parent
            if len(polygons(parent)) != 1 or len(polygons(net)) != 1:
                raise ModelError(f"{bid}: disconnected or removed material at x={x:g} in.")
            split_ok = False
            for hole in local_holes:
                mask = _chord(hole, x)
                if mask is not None:
                    net = net.difference(mask)
                    split_ok = True
            props = section_properties(net, allow_sliver=split_ok)
            if props.A <= 1.0e-10 or props.I <= 1.0e-12 or min(props.ctop, props.cbottom) <= 0:
                raise ModelError(f"{bid}: invalid remaining section at x={x:g} in.")
            if free and (
                props.Iyy <= 0 or props.I * props.Iyy - props.Izy**2 <= 1.0e-13 * props.I * props.Iyy
            ):
                raise ModelError(
                    f"{bid}: singular section inertia for free lateral bending at x={x:g} in."
                )
            return props, net

        self._sample = sample

    def at(self, x, side=0):
        """Return (Section, material geometry or None). At steps, -1 is the left face."""
        x = float(x)
        if not self.x0 - 1.0e-9 <= x <= self.x1 + 1.0e-9:
            raise ModelError(f"Section x={x:g} in lies outside the selected beam.")
        if self.manual:
            return self._manual, None
        x = max(self.x0, min(self.x1, x))
        index = (bisect_left if side < 0 else bisect_right)(self._edges, x) - 1
        return self._sample(min(max(0, index), len(self._edges) - 2), x)
