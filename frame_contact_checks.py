"""Admissibility checks for the vertical-contact shipping-frame model.

These screens do not add springs, resolve three-dimensional load sharing, or
assess lifting capacity. They reject arrangements the solver cannot represent.
"""
from itertools import combinations
from math import hypot

import numpy as np
from scipy import sparse

from frame_geometry import ModelError, component_profile, polygons


_GEOMETRY_TOL = 1e-7  # in, consistent with initial seat and overlap checks
_SOLVED_TOL = 1e-5    # in, same as the unilateral-contact penetration tolerance
# Guardrails against gross violations of linear kinematics, not allowable limits.
_MOVEMENT_RATIO = 0.10
_ROTATION = 0.10


def _overlaps_circle(c, x0, x1, y0, y1):
    """Exact circle/rectangle check, including beam ends away from coil centre."""
    dx = max(x0 - c['x'], c['x'] - x1, 0.)
    dy = max(y0 - c['y'], c['y'] - y1, 0.)
    return hypot(dx, dy) < c['r'] - _GEOMETRY_TOL


def _uncut_rectangles(b, g):
    """Project each unmachined extruded region onto the frame elevation."""
    if b['section_type'] == 'Custom properties':
        _, bottom, _, top = g.bounds(b['id'])
        yield b['x'], b['x'] + b['length'], bottom, top
    elif not b.get('auto_cut', True):
        for part in b['components']:
            start = b['x'] + part.get('start', 0.)
            end = start + part.get('length', b['length'])
            for region in polygons(component_profile(part, g.resolution)):
                _, bottom, _, top = region.bounds
                yield start, end, b['y'] + bottom, b['y'] + top


def _bearing_faces(c, g):
    """Signed separations on each side, positive for an initial air gap."""
    for bid, b in g.beams.items():
        if not b['x'] - 1e-8 <= c['x'] <= b['x'] + b['length'] + 1e-8:
            continue
        for bottom, top in g.levels_at(bid, c['x']):
            lower = c['y'] - c['r'] - top
            upper = bottom - c['y'] - c['r']
            if lower >= -_GEOMETRY_TOL:
                yield 'lower', bid, lower
            elif upper >= -_GEOMETRY_TOL:
                yield 'upper', bid, upper
            else:
                raise ModelError(f"{c['id']} intersects {bid}. Check its seat and cutout.")


def _check_manual_pairs(g, nodes=None, u=None):
    """A manual section has vertical limits but no transverse contact outline.

    Check clearance independent of its schematic width. Do not silently omit a
    potentially load-bearing connection, or introduce a solid rectangular pad.
    """
    for a, b in combinations(g.beams.values(), 2):
        if not any(q['section_type'] == 'Custom properties' for q in (a, b)):
            continue
        start = max(a['x'], b['x'])
        end = min(a['x'] + a['length'], b['x'] + b['length'])
        if end <= start:
            continue
        if nodes is None:
            xs = {start, end, *(x for x in g.critical_x() if start <= x <= end)}
        else:
            xs = np.intersect1d(nodes[a['id']]['x'], nodes[b['id']]['x'])
        for x in xs:
            _, lo_a, _, hi_a = g.bounds(a['id'], x, cut=True)
            _, lo_b, _, hi_b = g.bounds(b['id'], x, cut=True)
            space = max(lo_b - hi_a, lo_a - hi_b)
            if nodes is not None:
                va, vb = (_at(nodes, u, q['id'], x) for q in (a, b))
                space += (vb - va) if lo_b >= hi_a else (va - vb)
            if space <= (_GEOMETRY_TOL if nodes is None else _SOLVED_TOL):
                raise ModelError(
                    f"{a['id']} and {b['id']} may touch at x={x:g} in. "
                    "Manual section properties cannot define beam-to-beam bearing. "
                    "Use a drawn or preset outline for both members, or provide clearance.")


def validate_contact_geometry(model, g):
    """Check initial interference and the single bearing per side assumption."""
    _check_manual_pairs(g)
    if not model['coils']:
        return
    for b in model['beams']:
        for rect in _uncut_rectangles(b, g):
            for c in model['coils']:
                if _overlaps_circle(c, *rect):
                    raise ModelError(
                        f"{c['id']} intersects uncut beam {b['id']}. Check the coil location "
                        "and dimensions or enable cutouts on a drawn or preset section.")
    for pad in model['blocks']:
        for c in model['coils']:
            if _overlaps_circle(c, pad['x'] - pad['length']/2, pad['x'] + pad['length']/2,
                                pad['y'], pad['y'] + pad['height']):
                raise ModelError(f"{pad['id']} overlaps {c['id']}. Set the pad face tangent to the coil.")
    for c in model['coils']:
        faces = list(_bearing_faces(c, g))
        loading = model['loading']
        frame_loaded = loading['equal_frames'] or loading['frame_share'] > 0
        if (c.get('lower') == 'None' and c.get('share', 1.) > 0 and
                loading['coil_weight'] > 0 and frame_loaded):
            raise ModelError(f"{c['id']} needs a lower bearing for its weight.")
        for side in ('lower', 'upper'):
            candidates = [(bid, space) for s, bid, space in faces if s == side]
            if not candidates:
                continue
            nearest = min(space for bid, space in candidates)
            seats = {bid for bid, space in candidates if space <= nearest + _GEOMETRY_TOL}
            selected = c.get(side, 'Auto')
            if selected == 'None':
                continue
            if len(seats) > 1:
                raise ModelError(
                    f"{c['id']} has ambiguous {side} bearing on {', '.join(sorted(seats))}. "
                    "The model supports only one bearing per side. Separate the seats "
                    "or use a model that resolves load sharing.")
            if selected != 'Auto' and selected not in seats:
                raise ModelError(
                    f"{c['id']} cannot reach the selected {side} bearing {selected}. "
                    f"Check the nearer face on {next(iter(seats))} and the bearing selection.")


def _at(nodes, u, bid, x):
    nb = nodes[bid]
    return np.interp(x, nb['x'], u[nb['dofs'][:, 0]])


def _bearing_restraints(meta, gap, active):
    """Identify closed pairs that prevent rocking about a loaded seat.

    A relative vertical rigid motion is affine in x. If it vanishes at a
    pressure-carrying station and cannot be negative on either side, its slope
    must vanish too. One touching flank alone still allows rocking away from it.
    This is a kinematic test only. It adds no forces to the equilibrium solve.
    """
    pairs = {}
    for i, row in enumerate(meta):
        if row['kind'] == 'beam_contact' and abs(gap[i]) <= 1e-10:
            pair = (row['lower'], row['upper'])
            pairs.setdefault(pair, []).append((row['x'], i))
    restraint = active.copy()
    for stations in pairs.values():
        if len(stations) < 3:
            continue
        left, il = min(stations)
        right, ir = max(stations)
        if any(active[i] and left + _GEOMETRY_TOL < x < right - _GEOMETRY_TOL
               for x, i in stations):
            restraint[il] = restraint[ir] = True
    return restraint


def _check_loaded_modes(a, gap, lam):
    """Remove beam strain modes analytically and test vertical rigid motions.

    One translation and one scaled slope per beam plus one translation per
    spacer remain. A positive bearing force or taut rod fixes relative motion;
    closed faces straddling a loaded seat can also prevent relative rotation.
    Ignore free modes confined to unused, unloaded reference bodies.
    """
    nbeam = len(a['nodes'])
    ncol = 2*nbeam + len(a['coils'])
    n = len(a['f'])
    # Vertical displacements are all that the joint and support rows use.
    mapping = sparse.lil_matrix((n, ncol))
    bodies = []
    for i, (bid, nb) in enumerate(a['nodes'].items()):
        dofs = nb['dofs'][:, 0]
        xs = nb['x']
        mapping[dofs, 2*i] = 1.
        mapping[dofs, 2*i+1] = ((xs-xs[0]) / (xs[-1]-xs[0])).reshape(-1, 1)
        bodies.append((bid, slice(2*i, 2*i+2), nb['dofs'].ravel()))
    for i, c in enumerate(a['coils']):
        dof = n - len(a['coils']) + i
        mapping[dof, 2*nbeam+i] = 1.
        bodies.append((c['id'], slice(2*nbeam+i, 2*nbeam+i+1), [dof]))
    mapping = mapping.tocsr()
    active = lam > max(1e-7, abs(a['total']) * 1e-10)
    links = a['B'][_bearing_restraints(a['meta'], gap, active)]
    constraints = sparse.vstack([mapping[a['vertical_fixed']], links @ mapping]).toarray()
    # Request the complete right basis for wide matrices without materializing
    # a full left basis when there are many contact stations.
    _, singular, vt = np.linalg.svd(constraints, full_matrices=len(constraints) < ncol)
    rank = np.count_nonzero(singular > singular[0] * max(constraints.shape) * np.finfo(float).eps)
    if rank == ncol:
        return
    loaded = (a['f'] != 0) | (a['prescribed'] != 0)
    loaded[links.indices] = True
    for name, cols, dofs in bodies:
        if loaded[dofs].any() and np.linalg.norm(vt[rank:, cols]) > 1e-7:
            raise ModelError(
                f"{name} has an unsupported vertical mechanism. Loaded members need "
                "restraint against both translation and rotation. Check spaced supports, "
                "taut ties and compression contacts. A single centre tie cannot fix rotation.")


def validate_contact_solution(a, u, gap, lam):
    """Reject unsupported mechanisms, large motions and omitted collisions."""
    if not all(np.isfinite(v).all() for v in (u, gap, lam)):
        raise ModelError("Non-finite contact solution. Review supports, stiffness and geometry.")
    g, nodes = a['g'], a['nodes']
    for bid, nb in nodes.items():
        state = u[nb['dofs']]
        movement = np.max(np.linalg.norm(state[:, ::2], axis=1))
        rotation = np.max(np.linalg.norm(state[:, 1::2], axis=1))
        if movement > _MOVEMENT_RATIO * g.beams[bid]['length'] or rotation > _ROTATION:
            raise ModelError(
                f"{bid} exceeds the small-displacement model screen "
                f"({movement:.5g} in movement, {rotation:.5g} rad rotation). "
                "Check for an unsupported mechanism or a large gap. The screen is "
                "10% of member length or 0.1 rad rotation, not a design allowable.")
    _check_manual_pairs(g, nodes, u)
    displaced = []
    for i, c in enumerate(a['coils']):
        motion = u[len(u)-len(a['coils'])+i]
        if abs(motion) > _MOVEMENT_RATIO * a['span']:
            raise ModelError(
                f"{c['id']} moves {abs(motion):.5g} in, beyond the 10% frame-span "
                "small-displacement screen. Check the bearing selection and initial gap. "
                "This is a model screen, not a design allowable.")
        displaced.append((c, c['y'] + motion))
        for side, bid, space in _bearing_faces(c, g):
            relative = motion - _at(nodes, u, bid, c['x'])
            clearance = space + (relative if side == 'lower' else -relative)
            if clearance < -_SOLVED_TOL:
                raise ModelError(
                    f"{c['id']} penetrates {bid} after displacement. Review the "
                    f"{side} bearing assignment and provide a physical load path.")
    for (c, y), (d, z) in combinations(displaced, 2):
        # Check the entire linear path as well as the final configuration:
        # a coil cannot pass through a neighbour and exit on the opposite side.
        initial = c['y'] - d['y']
        final = y - z
        dy = 0. if initial*final <= 0 else min(abs(initial), abs(final))
        if hypot(c['x'] - d['x'], dy) < c['r'] + d['r'] - _SOLVED_TOL:
            raise ModelError(
                f"{c['id']} and {d['id']} overlap after displacement. Coil-to-coil "
                "bearing is unsupported. Provide separate physical seats for stacked coils.")
    _check_loaded_modes(a, gap, lam)
