"""Independent Euler–Bernoulli beam under prescribed loads.

All coordinates share the frame datum. Positive signs are downward applied
loads and displacements, upward reactions, and sagging internal moments.
Section forces at a jump are limits *inside* the adjacent open intervals.
No support force, pin load, dead weight or load factor is inferred here.
"""

from __future__ import annotations

from collections import defaultdict
from functools import lru_cache
from inspect import signature
import math

import numpy as np
from numpy.polynomial.chebyshev import chebint, chebval
from scipy.fft import dct
from scipy.optimize import brentq, minimize_scalar

from frame_geometry import ModelError, polygons


def _finite(*values):
    if not all(isinstance(v, (float, int)) and math.isfinite(v) for v in values):
        raise ModelError("Beam inputs and calculated quantities must be finite.")


def _equilibrium(a, b, points, uniforms):
    _finite(a, b)
    if b <= a:
        raise ModelError("The right support must be to the right of the left support.")
    force, moment = [], []
    for x, P in points:
        _finite(x, P)
        force.append(P)
        moment.append(P * (x - a))
    for start, end, total in uniforms:
        _finite(start, end, total)
        if end <= start:
            raise ModelError("A distributed load needs a positive loaded length.")
        force.append(total)
        moment.append(total * ((start - a) + (end - start) / 2))
    right = math.fsum(moment) / (b - a)
    left = math.fsum(force) - right
    df = math.fsum([left, right] + [-f for f in force])
    dm = math.fsum([right * (b - a)] + [-m for m in moment])
    scale = max(1.0, math.fsum(map(abs, force)))
    _finite(left, right, df, dm)
    if abs(df) > scale * 1.0e-10 or abs(dm) > max(1.0, math.fsum(map(abs, moment))) * 1.0e-10:
        raise ModelError("Force or moment balance failed. Check the loading and support spacing.")
    return left, right, df, dm


def reactions(a, b, points, uniforms=()):
    """Return left and right reactions from equilibrium about support a.

    points contains (x, P). uniforms contains (start, end, total force).
    Both use positive downward forces. The supports may have overhangs.
    """
    return _equilibrium(a, b, points, uniforms)[:2]


def _forces(stations, points, uniforms, a, b, left, right):
    """Sweep force jumps. The shear varies linearly on each open interval."""
    jumps = defaultdict(list)
    for x, P in points:
        jumps[x].append(-P)
    jumps[a].append(left)
    jumps[b].append(right)
    starts, stops = defaultdict(list), defaultdict(list)
    for i, (start, end, total) in enumerate(uniforms):
        starts[start].append((i, total / (end - start)))
        stops[end].append(i)
    active = {}
    M = V = 0.0
    for x, end in zip(stations, stations[1:]):
        for i in stops[x]:
            del active[i]
        active.update(starts[x])
        q = math.fsum(active.values())
        V = math.fsum([V] + jumps[x])
        length = end - x
        yield x, end, M, V, q
        M += length * (V - 0.5 * q * length)
        V -= q * length
    # Independent cut at the far end, including any point load on that end.
    V = math.fsum([V] + jumps[stations[-1]])
    tol = 1.0e-9 * max(1.0, abs(left) + abs(right) + math.fsum(abs(p[-1]) for p in (*points, *uniforms)))
    if abs(V) > tol or abs(M) > tol * (stations[-1] - stations[0]):
        raise ModelError("End forces did not close. Check the loads and station coordinates.")


@lru_cache(maxsize=2048)
def _limits(s, outline, free):
    """Return inertia, tilt k, and centroid-relative governing fibres.

    The stress is linear in the two coordinates, so all extrema are on
    exterior boundary vertices. A manual section supplies an envelope only.
    """
    _finite(s.A, s.I, s.ctop, s.cbottom, s.yc, s.zc)
    if min(s.A, s.I, s.ctop, s.cbottom) <= 0:
        raise ModelError("Remaining area, inertia and both extreme fibre distances must be positive.")
    if not free:
        # Any material point on the extreme fibre governs equally. Supply
        # actual vertex coordinates to the CSV even for an angle or channel.
        if outline is None:
            hi, lo = (s.ctop, 0.0), (-s.cbottom, 0.0)
        else:
            vertices = [(y - s.yc, z - s.zc) for p in polygons(outline) for z, y in p.exterior.coords]
            if not vertices:
                raise ModelError("Missing section boundary for planar bending.")
            hi, lo = max(vertices), min(vertices)
        return s.I, 0.0, hi, lo, hi, lo
    _finite(s.Iyy, s.Izy, s.zmin, s.zmax)
    if s.Iyy <= 0 or s.zmin >= s.zmax:
        raise ModelError("Free lateral bending requires a positive lateral inertia and section width.")
    k = s.Izy / s.Iyy
    Ieff = s.I - k * s.Izy
    if Ieff <= 0:
        raise ModelError("Nonpositive effective bending inertia. Check I, Iyy and Izy.")
    if outline is None:
        coords = [(y, z) for y in (s.ctop, -s.cbottom) for z in (s.zmin - s.zc, s.zmax - s.zc)]
    else:
        coords = [(y - s.yc, z - s.zc) for p in polygons(outline) for z, y in p.exterior.coords]
    if not coords:
        raise ModelError("Missing section boundary for free lateral bending.")

    def depth(point):
        return point[0] - k * point[1]

    def extreme(y):
        return max(
            (p for p in coords if math.isclose(p[0], y, abs_tol=1.0e-10)), key=lambda p: abs(depth(p))
        )

    return (
        Ieff,
        k,
        max(coords, key=depth),
        min(coords, key=depth),
        extreme(s.ctop),
        extreme(-s.cbottom),
    )


def _roots(M, V, q, length):
    """Interior roots of M + V*x - q*x²/2, without subtractive cancellation."""
    if q == 0:
        candidates = [-M / V] if V else []
    else:
        D = V * V + 2 * q * M
        if D < 0:
            return []
        d = V + math.copysign(math.sqrt(D), V)
        candidates = [d / q, -2 * M / d] if d else []
    return [x for x in candidates if 0 < x < length]


@lru_cache(maxsize=20)
def _grid(n):
    # The map u = 1/2 + (3t - t³)/4 approaches both endpoints quadratically.
    # This removes square-root singularities in circular cut slopes. Retain
    # exact limits at the endpoints and high relative accuracy near them.
    t = -np.cos(np.arange(n + 1) * (np.pi / n))
    t[0], t[n // 2], t[-1] = -1.0, 0.0, 1.0
    u = (t + 1.0) ** 2 * (2.0 - t) / 4.0
    return u, 0.75 * (1.0 - t * t)


def _primitive(values):
    """Chebyshev interpolant of samples in ascending order, integrated from -1."""
    n = len(values) - 1
    c = dct(values[::-1], type=1, axis=0) / n
    c[[0, -1]] *= 0.5
    return chebint(c, lbnd=-1.0, axis=0)


def _integrate(row, start, end, E, refinement, depth=0):
    """Build two dense primitives of curvature on one smooth interval.

    Integrate kappa and (x - start)*kappa to propagate both slope and
    displacement. Resolve variable inertia independently of display sampling.
    Subdivide instead of accepting an unresolved ligament.
    """
    h = end - start
    n = 16 * refinement
    while True:
        u, jac = _grid(n)
        xs = [float(start + s * h) for s in u]
        xs[0], xs[-1] = start, end
        sampled = [row(x) for x in xs]
        inertia = np.array([s["Ieff"] for s in sampled])
        curvature = -np.array([s["M"] for s in sampled]) / (E * inertia)
        integrand = (h * jac * curvature)[:, None] * np.column_stack((np.ones(n + 1), u))
        primitive = _primitive(integrand)
        # With constant I, quadratic M gives degree <= 11 before integration.
        # Otherwise compare against the nested half-order primitive. Since
        # |T_j| <= 1 this bounds the difference everywhere, not just at x=end.
        if np.ptp(inertia) == 0.0:
            break
        prior = _primitive(integrand[::2])
        difference = primitive.copy()
        difference[: len(prior)] -= prior
        error = np.abs(difference).sum(axis=0).max()
        if error <= 1.0e-14 + 2.0e-8 * np.abs(primitive).sum(axis=0).max():
            break
        if n >= 64 * refinement:
            if depth >= 12 or h < 1.0e-9:
                raise ModelError(
                    f"Deflection integration did not converge near x={start:.8g} in. Check the cut geometry."
                )
            mid = start + h / 2
            yield from _integrate(row, start, mid, E, refinement, depth + 1)
            yield from _integrate(row, mid, end, E, refinement, depth + 1)
            return
        n *= 2
    yield start, end, primitive, xs


def _changes(primitive, h, s):
    """Slope change and displacement change beyond the initial rotation."""
    if s == 0:
        return 0.0, 0.0
    t = 1.0 if s >= h else 2.0 * math.sin(math.asin(2.0 * s / h - 1.0) / 3.0)
    turn, first = chebval(t, primitive)
    return float(turn), float(s * turn - h * first)


class _Interval:
    """One segment between consecutive geometry and load events."""

    def __init__(self, x, end, M, V, q, get_section, free, E, refinement):
        self.x, self.end, self.M, self.V, self.q = x, end, M, V, q
        self.get_section, self.free = get_section, free
        self.cache = {}
        self.selected = {x, end}
        if q and 0 < V / q < end - x:
            self.selected.add(x + V / q)  # moment extremum
        self.pieces = list(_integrate(self.row, x, end, E, refinement))
        for _, _, _, xs in self.pieces:
            self._search(xs)
            # Emit a moderate number of samples per smooth segment, plus
            # its independently refined critical sections and all jumps.
            self.selected.update(xs[:: max(1, (len(xs) - 1) // 16)])

    def row(self, x):
        if x in self.cache:
            return self.cache[x]
        side = 1 if x == self.x else -1 if x == self.end else 0
        s, outline = self.get_section(x, side)
        Ieff, k, hi, lo, top, bottom = _limits(s, outline, self.free)
        d = x - self.x
        V = self.V - self.q * d
        M = self.M + d * (self.V - 0.5 * self.q * d)

        def stress_at(p):
            return -M * (p[0] - k * p[1]) / Ieff

        fibre = max((hi, lo), key=lambda p: abs(stress_at(p)))
        sigma = stress_at(fibre)
        _finite(M, V, sigma, V / s.A, Ieff)
        result = dict(
            x=x,
            side={-1: "left", 1: "right", 0: "interior"}[side],
            M=M,
            V=V,
            **s.data(),
            k=k,
            Ieff=Ieff,
            critical_y=fibre[0],
            critical_z=fibre[1],
            stress_signed=sigma,
            stress=abs(sigma),
            stress_top=stress_at(top),
            stress_bottom=stress_at(bottom),
            shear=abs(V) / s.A,
        )
        self.cache[x] = result
        return result

    def _search(self, xs):
        """Refine each bracketed peak of |sigma| or average |V|/A."""
        for key in ("stress", "shear"):
            values = [self.row(x)[key] for x in xs]
            self.selected.add(xs[int(np.argmax(values))])
            for i in range(1, len(xs) - 1):
                l, m, r = values[i - 1 : i + 2]
                if m < max(l, r) or m == l == r:
                    continue
                a, b = xs[i - 1], xs[i + 1]
                if b <= a:
                    continue
                # Search a unit interval to keep accuracy when global x is large.
                fit = minimize_scalar(
                    lambda t: -self.row(a + t * (b - a))[key],
                    bounds=(0.0, 1.0),
                    method="bounded",
                    options={"xatol": 1.0e-10},
                )
                self.selected.add(float(a + fit.x * (b - a)) if fit.success and -fit.fun > m else xs[i])

    def propagate(self, v0, theta0, emit=False):
        """Enforce continuity. Between consecutive M zeros slope is monotone."""
        zeros = [self.x + r for r in _roots(self.M, self.V, self.q, self.end - self.x)]
        for start, end, primitive, _ in self.pieces:
            h = end - start
            if emit:

                def slope(x):
                    return theta0 + _changes(primitive, h, x - start)[0]

                divisions = [start] + sorted(r for r in zeros if start < r < end) + [end]
                for x0, x1 in zip(divisions, divisions[1:]):
                    if slope(x0) * slope(x1) < 0:
                        self.selected.add(float(brentq(slope, x0, x1, xtol=1.0e-11)))
                self.selected.update(divisions)
                for x in sorted(self.selected):
                    if start <= x <= end:
                        turn, dv = _changes(primitive, h, x - start)
                        v = v0 + theta0 * (x - start) + dv
                        _finite(v, theta0 + turn)
                        self.row(x).update(theta=theta0 + turn, v=v)
            turn, dv = _changes(primitive, h, h)
            v0, theta0 = v0 + theta0 * h + dv, theta0 + turn
        return v0, theta0


def solve_beam(x0, x1, a, b, E, points, uniforms, section, breaks=(), free=False, refinement=1):
    """Solve one isolated beam from x0 to x1 with supports at a and b.

    Pass positive-down (x, P) and (start, end, P_total) load tuples,
    and section(x, side=0) returning (frame_geometry.Section, outline).
    side = -1/+1 at left/right limits and 0 inside. Supply all cut,
    component and hole transitions in breaks. For a manual envelope use
    outline=None. A continuous single-argument section function also works.

    The returned dict includes left/right reactions, equilibrium residuals,
    rows (in x order) and peaks mapping V, M, stress, shear, v to complete
    rows at independent absolute maxima. V, M and v are signed. stress and
    shear are magnitudes. critical_y and critical_z are centroid-relative
    (z ignored in planar bending). Free lateral manual stresses are bounds.
    """
    _finite(x0, x1, E)
    if E <= 0:
        raise ModelError("A positive elastic modulus is required.")
    if type(refinement) is not int or not 1 <= refinement <= 8:
        raise ModelError("Use an integer beam refinement from 1 to 8.")
    points, uniforms = list(points), list(uniforms)
    anchors = {x0, x1, *breaks}
    events = {a, b, *anchors}
    events.update(x for x, _ in points)
    events.update(x for start, end, _ in uniforms for x in (start, end))
    _finite(*events)
    # A support at x=.3 and a computed seat at x=.1+.2 must have one
    # joint force jump. A spurious one-ulp interval would inflate peak V.
    atol = 8 * math.ulp(max(1.0, abs(x0), abs(x1), x1 - x0))
    groups = []
    for x in sorted(events):
        if not groups or x - groups[-1][0] > atol:
            groups.append([])
        groups[-1].append(x)
    canonical = {}
    for group in groups:
        # Preserve the exact one-sided coordinate of any geometric step.
        rep = min(group, key=lambda x: (x not in (x0, x1), x not in anchors, x not in (a, b)))
        canonical.update(dict.fromkeys(group, rep))
    a, b = canonical[a], canonical[b]
    points = [(canonical[x], p) for x, p in points]
    uniforms = [(canonical[x], canonical[y], p) for x, y, p in uniforms]
    if not x0 <= a < b <= x1:
        raise ModelError("Both supports must lie on the beam, with the left support first.")
    stations = sorted(set(canonical.values()))
    if stations[0] != x0 or stations[-1] != x1:
        raise ModelError("A load or section transition lies outside the beam.")
    left, right, df, dm = _equilibrium(a, b, points, uniforms)
    if "side" in signature(section).parameters:
        get_section = lambda x, side: section(x, side=side)
    else:
        get_section = lambda x, side: section(x)
    segments = []
    v, theta = 0.0, 0.0
    for span in _forces(stations, points, uniforms, a, b, left, right):
        segment = _Interval(*span, get_section, free, E, refinement)
        if segment.x == a:
            # Restart the provisional primitives at the first support.
            # A heavily loaded long overhang must not cause cancellation
            # when imposing displacement conditions on a short span.
            left_v, left_turn = v, theta
            v, theta = 0.0, 0.0
        if segment.x < b:
            v, theta = segment.propagate(v, theta)
        segments.append(segment)
    # Add the unique rigid line enforcing v(a) = v(b) = 0.
    slope_a = -v / (b - a)
    theta = slope_a - left_turn
    v = -left_v + theta * (x0 - a)
    rows = []
    for segment in segments:
        if segment.x == a:
            v, theta = 0.0, slope_a
        v, theta = segment.propagate(v, theta, emit=True)
        rows.extend(segment.row(x) for x in sorted(segment.selected))
    peaks = {k: max(rows, key=lambda row: abs(row[k])) for k in ("M", "V", "stress", "shear", "v")}
    return dict(left=left, right=right, force_error=df, moment_error=dm, rows=rows, peaks=peaks)
