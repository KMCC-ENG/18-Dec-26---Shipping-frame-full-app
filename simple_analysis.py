"""Load ledger for the independent beam method. Coordinates are frame x unless labelled X.
Package weight and seat weights remain unfactored until applied to a member.
"""

from math import fsum, isclose, isfinite, pi
from simple_config import validate_config, STATIONS, SOURCES, DISTRIBUTIONS, PINS
from simple_torsion import assess_torsion


def number(v, label, *, zero=True, signed=False):
    if v is None or not isfinite(v):
        raise ValueError(f"Enter {label}.")
    if not signed and (v < 0 or (not zero and v == 0)):
        raise ValueError(f'{label.capitalize()} must be {"nonnegative" if zero else "positive"}.')
    return float(v)


def coordinate(v, label):
    return number(v, label, signed=True)


def station_label(i):
    return chr(65 + i) if i < 26 else str(i + 1)


def cg_snapshot(data):
    """Copy W and Xcg from a saved CG record only when the user requests it."""
    from tube_cg_calculator import solve_cg, Tube, Weight

    tube = Tube(data["cg_tube_length"], data["cg_tube_weight"])
    items = []
    for i in data["cg_weight_ids"]:
        p = f"cg_weight_{i}_"
        point = data[p + "kind"] == "Point weight"
        start, end = (
            (data[p + "position"], None)
            if point
            else ((0.0, tube.length) if data[p + "full"] else (data[p + "start"], data[p + "end"]))
        )
        items.append(
            Weight(data[p + "name"], "point" if point else "uniform", data[p + "magnitude"], start, end)
        )
    sol = solve_cg(tube, items)
    if sol.cg is None:
        raise ValueError("Choose a CG record with positive total weight.")
    return sol.total_weight, sol.cg


def station_weights(m, s, notes, warnings):
    load = m["loading"]
    if s["distribution"] == DISTRIBUTIONS[2]:
        notes.append(
            "One frame with known seat reactions. Package W, station sharing, water and relative weights are bypassed."
        )
        return [("A", None, 0.0)]
    W = number(load["coil_weight"], "package weight in Loading")
    cg = s["cg"]
    if s["include_water"]:
        water = number(s["water"], "water weight", zero=False)
        wx = coordinate(s["water_cg"], "water CG")
        moment = W * coordinate(cg, "dry package CG") + water * wx
        notes.append(
            f"Flooded W = {W:g} + {water:g} = {W+water:.8g} lbf. Xcg = ({W:g} × {cg:g} + {water:g} × {wx:g}) / {W+water:g} = {moment/(W+water):.8g} in."
        )
        W, cg = W + water, moment / (W + water)
    else:
        notes.append(f"Package W = {W:.9g} lbf from Loading. No separate water added.")
    n = int(load["frames"])
    coords = s["coordinates"][:n]
    if s["stations"] == STATIONS[0]:
        share = 1 / n if load["equal_frames"] else number(load["frame_share"], "the package share")
        if share > 1:
            raise ValueError("Frame share cannot exceed 100%.")
        if n > 2 and load["equal_frames"]:
            raise ValueError(
                "For more than two frames, enter the distribution under Specified shares or assign this frame its known share in Loading."
            )
        notes.append(
            f"One carrying frame evaluated. Assigned {W:.8g} × {share:.9g} = {W*share:.8g} lbf. Outside this frame = {W*(1-share):.8g} lbf."
        )
        if cg is not None and n > 1:
            warnings.append(
                "A single share does not verify longitudinal moment balance. Use station coordinates to check the package CG."
            )
        if cg is not None and n == 1 and coords[0]["X"] is not None:
            residual = W * (share * coords[0]["X"] - cg)
            if abs(residual) > 1e-6:
                warnings.append(
                    f"Single-frame moment residual about X = 0 is {residual:.6g} lbf·in. Check other supports."
                )
        return [("A", coords[0]["X"] if n == 1 else None, W * share)]
    if s["weight_source"] == SOURCES[3]:
        raise ValueError(
            "For a longitudinal station solution, keep frame weight separate from package W."
        )
    if s["stations"] == STATIONS[1] and n != 2:
        raise ValueError("Set Number of shipping frames to 2 in Loading for the CG equilibrium method.")
    loc = [coordinate(q["X"], f"frame {station_label(i)} location X") for i, q in enumerate(coords)]
    if any(b <= a for a, b in zip(loc, loc[1:])):
        raise ValueError("Enter station locations in increasing X order.")
    if s["stations"] == STATIONS[1]:
        cg = coordinate(cg, "package Xcg")
        a, b = loc
        if not a <= cg <= b:
            raise ValueError(
                "Package CG lies outside the two stations. A lift-only reaction would be negative."
            )
        right = W * (cg - a) / (b - a)
        loads = [W - right, right]
        notes.append(
            f"RB = {W:.9g} × ({cg:.9g} − {a:.9g}) / ({b:.9g} − {a:.9g}) = {right:.8f} lbf. RA = W − RB = {W-right:.8f} lbf."
        )
    else:
        shares = [number(q["share"], "each frame share (0 to 1)") for q in coords]
        if not isclose(fsum(shares), 1.0, rel_tol=1e-8):
            raise ValueError("Specified frame shares must add to 1.00.")
        loads = [W * v for v in shares]
        notes.append("Entered frame fractions × W = " + ", ".join(f"{v:.6f}" for v in loads) + " lbf.")
    if cg is not None:
        err = fsum(x * r for x, r in zip(loc, loads)) - W * cg
        notes.append(f"Longitudinal moment residual ΣRX − W·Xcg = {err:.6g} lbf·in.")
        if abs(err) > max(1e-6, abs(W * cg) * 1.0e-8):
            warnings.append(
                "Entered frame shares do not balance the package CG. Review the support distribution."
            )
    else:
        warnings.append("No package Xcg supplied. Longitudinal moment balance is unverified.")
    return [(station_label(i), x, v) for i, (x, v) in enumerate(zip(loc, loads))]


def sections(m, bid, free=False):
    from simple_geometry import BeamSections

    s = m["analysis"]["simple"]
    cuts = {
        c["id"]: s["seats"][c["id"]]["radius"]
        for c in m["coils"]
        if s["seats"][c["id"]]["radius"] is not None
    }
    return BeamSections(m, bid, cuts=cuts, holes=s["beams"][bid]["holes"], free=free)


def geometry_weight(m, notes):
    from frame_geometry import Geometry
    from frame_engine import rod_geometry
    import numpy as np

    density = number(m["materials"]["frame"]["density"], "frame density", zero=False)
    # Smooth both square-root edges of a circular cut before integrating volume.
    t, w = np.polynomial.legendre.leggauss(20)
    nodes, weights = (3 * t - t**3) / 2, 1.5 * (1 - t * t) * w
    weights_by_part = []
    for b in m["beams"]:
        sec = sections(m, b["id"])
        limits = sorted(set([sec.x0, *sec.breaks, sec.x1]))
        volume = fsum(
            (z - a) / 2 * float(w) * sec.at((a + z) / 2 + (z - a) * float(u) / 2)[0].A
            for a, z in zip(limits, limits[1:])
            for u, w in zip(nodes, weights)
        )
        weights_by_part.append((b["id"], volume * density))
    if m["rods"]:
        g = Geometry(m)
        for r in m["rods"]:
            d = number(r["diameter"], "rod diameter", zero=False)
            if r.get("weld") not in g.beams or r.get("nut") not in g.beams or r.get("x") is None:
                raise ValueError(
                    "Complete rod attachments for weight calculation or enter total frame weight."
                )
            low, high, _ = rod_geometry(r, g)
            weights_by_part.append(
                (
                    r["id"],
                    pi
                    * d
                    * d
                    * (high - low)
                    * number(m["materials"]["rod"]["density"], "rod density", zero=False)
                    / 4,
                )
            )
    total = fsum(w for _, w in weights_by_part)
    notes.append(
        "Geometry weight in lbf, including attached blocks and unselected members, using density × volume. "
        + ", ".join(f"{label} = {w:.5g}" for label, w in weights_by_part)
        + f". Sum = {total:.8g} lbf. Add unmodelled hardware separately."
    )
    return total


def _extras(m, s, notes):
    extra = []
    bom = 0.0
    for q in m["loads"]:
        ident = q["id"]
        cfg = s["extra"][ident]
        role = cfg["role"]
        value = -coordinate(q["value"], f"{ident} load")
        if role == "Review":
            raise ValueError(
                f"Review {ident} in Analysis and choose whether it is additional or already counted."
            )
        notes.append(f'{ident} · {q["name"]} ({value:.8g} lbf, downward positive) — {role}.')
        if role == "Already counted":
            if s["weight_source"] == SOURCES[0] and not s["frame_weight"]:
                raise ValueError(
                    f"{ident} is marked already counted. Identify a nonzero frame weight or choose the correct weight source."
                )
            continue
        if role == "Frame weight":
            if s["weight_source"] != SOURCES[2]:
                raise ValueError(
                    "Potential duplicate frame weight. Select From beam loads or mark the redundant loads Already counted."
                )
            bom += number(value, "frame weight from beam loads")
            continue
        if q["kind"] not in ("Point", "Uniform"):
            raise ValueError(f"Select a load type for {ident}.")
        end = coordinate(q.get("end"), f"{ident} end") if q["kind"] == "Uniform" else None
        extra.append(
            (
                q["beam"],
                dict(
                    id=ident,
                    x=coordinate(q["x"], f"{ident} position"),
                    end=end,
                    force=value,
                    offset=cfg["offset"],
                ),
            )
        )
    return extra, bom


def _frame_weight(m, s, bom, notes):
    source = s["weight_source"]
    direct = s["distribution"] == DISTRIBUTIONS[2]
    if source == SOURCES[0]:
        w = number(
            s["frame_weight"], "total weight per frame, including rods and retainers, or 0 if excluded"
        )
    elif source == SOURCES[1]:
        w = geometry_weight(m, notes)
    elif source == SOURCES[2]:
        w = number(bom, "frame weight from beam loads", zero=False)
    else:
        if direct != (source == SOURCES[4]):
            raise ValueError("Match the frame weight source to the selected seat force method.")
        if not direct and not m["loading"]["coil_weight"]:
            raise ValueError("Enter the combined weight in Loading.")
        w = 0.0
    notes.append(
        f"Frame weight source — {source}. Added {w:.8g} lbf per frame, shared over all carrying seats. The detailed self-weight switch is bypassed."
    )
    return w


def _seat_rows(m, s, notes):
    rows = []
    coils = {q["id"]: q for q in m["coils"]}
    used = set()
    for ident, q in s["seats"].items():
        if not q["active"]:
            notes.append(
                f"{ident} excluded as a non-carrying seat. Any defined steel cut still applies."
            )
            continue
        target = q["beam"]
        if not target:
            raise ValueError(f"Assign seat {ident} to a primary beam.")
        c = coils.get(ident, q)
        x = coordinate(c["x"], f"seat {ident} position")
        key = (target, round(x, 10))
        if key in used:
            raise ValueError(
                f"Duplicate seats on {target} at x = {x:g} in. Combine coincident seat forces."
            )
        used.add(key)
        share = (
            number(c["share"], f"{ident} relative share")
            if s["distribution"] == DISTRIBUTIONS[1]
            else 1.0
        )
        direct = number(q["force"], f"{ident} force") if s["distribution"] == DISTRIBUTIONS[2] else 0.0
        rows.append((ident, target, x, share, direct, q["offset"]))
    return rows


def _forces(spec):
    return (
        [(q["x"], q["force"]) for q in spec["forces"] if q["end"] is None],
        [(q["x"], q["end"], q["force"]) for q in spec["forces"] if q["end"] is not None],
    )


def _pins(m, s, warnings):
    if s["pins"] == PINS[2]:
        warnings.append("Physical pin reactions unverified. Only effective beam supports are used.")
        return None
    if s["pins"] == PINS[1]:
        a, b = coordinate(s["left_pin"], "left pin x"), coordinate(s["right_pin"], "right pin x")
    else:
        if len(m["pins"]) != 2:
            raise ValueError(
                "Provide two physical lift positions, enter separate lift lines or select Unverified."
            )
        a, b = sorted(coordinate(q["x"], "each pin x") for q in m["pins"])
    if b <= a:
        raise ValueError("Separate the two physical lift lines, with left x < right x.")
    return a, b


def _beam_specs(m, s, loads, factor, warnings):
    from simple_beam import reactions

    beams = []
    for b in m["beams"]:
        bid = b["id"]
        cfg = s["beams"][bid]
        selected = cfg["selected"]
        forces = [dict(q, force=q["force"] * factor) for target, q in loads if target == bid]
        if not selected and not forces:
            continue
        x0 = coordinate(b["x"], f"{bid} start")
        x1 = x0 + number(b["length"], f"{bid} length", zero=False)
        for q in forces:
            if not x0 <= q["x"] <= x1 or q["end"] is not None and not q["x"] < q["end"] <= x1:
                raise ValueError(f'{q["id"]} lies outside {bid} or has an invalid load interval.')
        spec = dict(
            id=bid,
            name=b["name"],
            selected=selected,
            x0=x0,
            x1=x1,
            a=None,
            b=None,
            left=None,
            right=None,
            forces=forces,
            manual=b["section_type"] == "Custom properties",
        )
        if selected:
            a, z = coordinate(cfg["a"], f"{bid} left support"), coordinate(
                cfg["b"], f"{bid} right support"
            )
            if not x0 <= a < z <= x1:
                raise ValueError(f"{bid} requires two ordered supports within the beam extent.")
            left, right = reactions(a, z, *_forces(spec))
            spec.update(a=a, b=z, left=left, right=right)
            if min(left, right) < -1e-7:
                warnings.append(
                    f"{bid} requires a downward restraint. Check hold-down capacity before using this support model."
                )
            if not any(q["force"] for q in forces):
                warnings.append(f"{bid} has no applied member load. Check seat assignments.")
        else:
            warnings.append(
                f'{bid} outside the selected analysis retains {fsum(q["force"] for q in forces):.8g} lbf. Its load remains in the frame balance.'
            )
        beams.append(spec)
    return beams


def build_plan(m):
    """Prepare the preview independently of the contact analysis and beam integration."""
    from simple_beam import reactions

    validate_config(m)
    s = m["analysis"]["simple"]
    mat = m["materials"]["frame"]
    fy = number(mat["Fy"], "frame yield strength", zero=False)
    factor = number(m["loading"]["factor"], "load multiplier", zero=False)
    E = number(mat["E"], "elastic modulus", zero=False)
    divisor = number(s["factor_y"], "design factor", zero=False)
    bending = (
        number(s["bending"], "bending limit", zero=False) if s["bending"] is not None else fy / divisor
    )
    limits = dict(
        bending=bending,
        shear=number(s["shear"], "average shear comparison limit", zero=False),
        deflection=(
            None if s["deflection"] is None else number(s["deflection"], "deflection limit", zero=False)
        ),
    )
    notes, warnings = [], []
    if any(q.get("beam") not in s["beams"] for q in m["blocks"]):
        raise ValueError("A welded block refers to a missing beam.")
    for i, c in enumerate(m["coils"]):
        for other in m["coils"][:i]:
            if (
                c["x"] is not None
                and c["y"] is not None
                and (c["x"], c["y"]) == (other["x"], other["y"])
            ):
                raise ValueError(
                    f'Duplicate coil coordinates for {other["id"]} and {c["id"]}. Reposition the copy.'
                )
    if not any(v["selected"] for v in s["beams"].values()):
        raise ValueError("Select at least one primary beam in Analysis.")
    excluded = [k for k, v in s["beams"].items() if not v["selected"]]
    if excluded:
        notes.append("Members omitted from bending analysis — " + ", ".join(excluded) + ".")
    stations = station_weights(m, s, notes, warnings)
    pinloc = _pins(m, s, warnings)
    extras, bom = _extras(m, s, notes)
    frame = _frame_weight(m, s, bom, notes)
    if frame == 0 and s["weight_source"] == SOURCES[0]:
        warnings.append(
            "Frame weight entered as zero. Confirm all required dead loads are included before using results."
        )
    rows = _seat_rows(m, s, notes)
    total_share = fsum(q[3] for q in rows)
    direct = s["distribution"] == DISTRIBUTIONS[2]
    if direct and not rows:
        raise ValueError("Enter the direct seat forces.")
    notes.append(
        f'{s["distribution"]}. {len(rows)} carrying seats. Sum of shares = {total_share:.8g}. Load multiplier = {factor:g}, applied once to all loads.'
    )
    notes.append(
        f"Bending limit = "
        + (
            f"{fy:g} / {divisor:g} = {bending:.8g} psi."
            if s["bending"] is None
            else f"{bending:.8g} psi (override)."
        )
        + f' Average shear comparison = {limits["shear"]:g} psi.'
    )
    if s["weight_source"] == SOURCES[3]:
        notes.append(
            "The package figure already contains frame weight. The coil share column therefore includes that weight."
        )
    if s["weight_source"] == SOURCES[4]:
        notes.append(
            "Seat forces already include the frame. No separate package or frame weight is applied."
        )
    for bid, cfg in s["beams"].items():
        for i, h in enumerate(cfg["holes"], 1):
            values = (h["x"], h["y"], h["z"], h["diameter"], h["t"])
            if all(v is not None for v in values):
                notes.append(
                    f'{bid} · local web hole {i} (in). Frame x = {h["x"]:g}, height above beam datum = {h["y"]:g}, z = {h["z"]:g}, diameter = {h["diameter"]:g}, wall = {h["t"]:g}. Net area uses the circular chord through this wall.'
                )
    for c in m["coils"]:
        radius = s["seats"][c["id"]]["radius"]
        if radius is not None:
            notes.append(
                f'{c["id"]} steel cut radius override = {radius:g} in. Contact radius remains unchanged.'
            )
    if direct:
        notes.append(
            "Entered seat forces include the assigned package load. Any separate frame weight is added equally."
        )
    out = []
    for name, X, coil in stations:
        if (coil + frame > 0 or rows) and not total_share:
            raise ValueError("Assign at least one positive seat share to carry the weight.")
        loads = list(extras)
        if total_share:
            notes.append(
                f"{name} · Pᵢ = ({coil:.8g} + {frame:.8g}) × sᵢ / {total_share:.8g} lbf"
                + (" plus direct force" if direct else "")
                + ", before multiplying."
            )
        for ident, target, x, share, force, e in rows:
            loads.append(
                (
                    target,
                    dict(
                        id=ident,
                        x=x,
                        end=None,
                        force=force + (coil + frame) * share / total_share,
                        offset=e,
                        share=share,
                        direct=force if direct else None,
                    ),
                )
            )
        if any(bid not in s["beams"] for bid, _ in loads):
            raise ValueError("Assign every additional load to an existing beam.")
        beams = _beam_specs(m, s, loads, factor, warnings)
        points, uniforms = [], []
        for spec in beams:
            p, u = _forces(spec)
            points.extend(p)
            uniforms.extend(u)
        total = fsum(p[-1] for p in points + uniforms)
        expected = (
            coil + frame + fsum(q[4] for q in rows) + fsum(q["force"] for _, q in extras)
        ) * factor
        if not isfinite(total) or not isclose(total, expected, rel_tol=1e-9, abs_tol=1e-6):
            raise ValueError("Applied force balance failed. Check seat and load assignments.")
        pins = None
        if pinloc:
            left, right = reactions(*pinloc, points, uniforms)
            if min(left, right) < -1e-7:
                raise ValueError(
                    f"Frame {name} would require a negative reaction at a lift-only pin. Review the lift lines."
                )
            pins = dict(a=pinloc[0], b=pinloc[1], left=left, right=right)
        out.append(dict(id=name, X=X, coil=coil, frame=frame, total=total, pins=pins, beams=beams))
    if not any(
        q["force"] for station in out for b in station["beams"] if b["selected"] for q in b["forces"]
    ):
        raise ValueError("No selected beam carries a load. Check assignments and frame weight.")
    return dict(
        notes=notes,
        warnings=list(dict.fromkeys(warnings)),
        limits=limits,
        E=E,
        Fy=fy,
        factor=factor,
        stations=out,
    )


def solve_plan(m, plan):
    from simple_beam import solve_beam

    s = m["analysis"]["simple"]
    solutions = []
    members = {b["id"]: b for b in m["beams"]}
    for bid, cfg in s["beams"].items():
        if not cfg["selected"]:
            continue
        for free in ([False, True] if s["free"] else [False]):
            sec = sections(m, bid, free)
            for station in plan["stations"]:
                spec = next(b for b in station["beams"] if b["id"] == bid)
                result = solve_beam(
                    spec["x0"],
                    spec["x1"],
                    spec["a"],
                    spec["b"],
                    plan["E"],
                    *_forces(spec),
                    section=sec.at,
                    breaks=sec.breaks,
                    free=free,
                    refinement=2 if s["refine"] else 1,
                )
                torsion = assess_torsion(cfg["torsion"], spec["forces"], members[bid], sections=sec)
                result.update(
                    station=station["id"],
                    beam=bid,
                    mode="Free lateral" if free else "Planar",
                    torsion=torsion,
                )
                solutions.append(result)
    return solutions
