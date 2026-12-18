"""Separate eccentric-load assessment. All forces passed here already include the load factor.

Torque is positive for downward load times a positive offset. Positive internal T balances
a positive torque on the part to the right of a cut. Pure vertical reactions are assumed
to pass through the shear centre in the one-end torsional restraint cases.
"""

from __future__ import annotations

import math

_MODELS = ("Unverified", "Open angle", "Closed cell")
_RESTRAINTS = ("Unspecified", "Left end only", "Right end only", "Supplied torque")
_NUMBERS = ("torque", "t", "J", "b", "Am", "limit")


def default_torsion():
    return dict(
        model=_MODELS[0], restraint=_RESTRAINTS[0], basis="", confirmed=False, **dict.fromkeys(_NUMBERS)
    )


def validate_torsion(config):
    """Allow incomplete drafts but reject data that cannot be edited faithfully."""
    defaults = default_torsion()
    if not isinstance(config, dict) or set(config) - defaults.keys():
        raise ValueError("Invalid torsion inputs.")
    cfg = {**defaults, **config}
    if cfg["model"] not in _MODELS or cfg["restraint"] not in _RESTRAINTS:
        raise ValueError("Unknown torsion model or restraint.")
    if type(cfg["confirmed"]) is not bool:
        raise ValueError("Invalid torsion confirmation.")
    if (
        not isinstance(cfg["basis"], str)
        or len(cfg["basis"]) > 300
        or any(not ch.isprintable() for ch in cfg["basis"])
    ):
        raise ValueError("Use up to 300 printable characters for the torsional restraint.")
    for field in _NUMBERS:
        x = cfg[field]
        if x is None:
            continue
        if (
            type(x) not in (int, float)
            or abs(x) > 1.0e14
            or not math.isfinite(x)
            or (field != "torque" and x < 1.0e-12)
        ):
            raise ValueError(f"Invalid torsion value for {field}.")
    return cfg


def torsion_controls(config, key):
    """Render inside the selected beam's controls, isolated by its widget prefix."""
    import streamlit as st
    from shipping_frame_calculator import bound_checkbox, bound_text, choose, ninput

    for field, value in default_torsion().items():
        config.setdefault(field, value)

    def number(field, label, step=0.125):
        config[field] = ninput(
            label,
            config[field],
            key + "_tor_" + field,
            step=step,
            minimum=-1.0e14 if field == "torque" else 1.0e-12,
            maximum=1.0e14,
        )

    st.markdown("**Eccentric loading**")
    st.caption("Offsets are signed distances from the shear centre. Enter 0 for a centred load.")
    config["restraint"] = choose(
        "Torsional restraint", list(_RESTRAINTS), config["restraint"], key + "_tor_restraint"
    )
    if config["restraint"] == "Supplied torque":
        number("torque", "Internal torque T (lbf·in)", 10.0)
        config["basis"] = bound_text(
            "Restraint model and torque source", config["basis"], key + "_tor_basis", max_chars=300
        )
    elif config["restraint"] in _RESTRAINTS[1:3]:
        st.caption(
            "Full torque reaction at the physical beam end. Vertical reactions pass through the shear centre."
        )
    else:
        st.caption("Applied torque only. Internal torque is unverified.")
        return
    config["model"] = choose("Torsion section model", list(_MODELS), config["model"], key + "_tor_model")
    if config["model"] == "Open angle":
        number("t", "Angle thickness t (in)")
        number("J", "Local torsion constant J (in⁴) · optional", 0.01)
        if config["J"] is None:
            number("b", "Total developed strip length Σb (in)")
            st.caption(
                "For equal thickness, J ≈ Σb × t³ / 3. Use the remaining legs at the section assessed."
            )
        st.caption("Sensitivity only. Short, thick or cut legs can make this estimate unreliable.")
    elif config["model"] == "Closed cell":
        number("Am", "Area inside the wall midline Aₘ (in²)")
        number("t", "Minimum wall thickness t (in)")
        number("limit", "Torsional shear limit (psi) · optional", 100.0)
        config["confirmed"] = bound_checkbox(
            "I verified one intact thin-walled closed cell and the governing wall dimensions.",
            config["confirmed"],
            key + "_tor_confirmed",
            persist_state="session",
        )


def _peak_internal(terms, beam, left_fixed):
    """Sweep piecewise-linear T. Co-located jumps act together and uniform loads integrate once."""
    start = beam["x"]
    end = start + beam["length"]
    if not end > start:
        raise ValueError("Invalid beam extent for the torsion calculation.")
    events = {start: [0.0, 0.0], end: [0.0, 0.0]}
    for x, x2, torque in terms:
        if not start <= x <= end or (x2 is not None and not x < x2 <= end):
            raise ValueError("Eccentric load falls outside the beam or has an invalid length.")
        at_x = events.setdefault(x, [0.0, 0.0])
        if x2 is None:
            at_x[0] += torque
        else:
            rate = torque / (x2 - x)
            at_x[1] += rate
            events.setdefault(x2, [0.0, 0.0])[1] -= rate
    # Walk from the torque-free end towards the fixed end. At the fixed end
    # itself the reaction closes the diagram. No section lies beyond the end.
    sign = 1.0 if left_fixed else -1.0
    prev = end if left_fixed else start
    fixed = start if left_fixed else end
    carried = rate = 0.0
    peak, location, side = 0.0, start, "right"
    for x in sorted(events, reverse=left_fixed):
        jump, change = events[x]
        carried += rate * abs(x - prev)
        if abs(carried) > abs(peak):
            peak, location, side = carried, x, "right" if left_fixed else "left"
        if x != fixed:
            carried += sign * jump
            if abs(carried) > abs(peak):
                peak, location, side = carried, x, "left" if left_fixed else "right"
        rate -= change
        prev = x
    return peak, location, side


def _single_cell(sections):
    """A single supplied denominator cannot cover interrupted or changing cells."""
    from frame_geometry import polygons

    if sections.manual:
        return True  # User confirmation is required when the outline is unavailable.
    stations = sections.breaks
    sample = [*stations, *((u + v) / 2 for u, v in zip(stations, stations[1:]))]
    reference = None
    for x in sample:
        props, geom = sections.at(x)
        parts = polygons(geom)
        if len(parts) != 1 or len(parts[0].interiors) != 1:
            return False
        if reference is None:
            reference = props.A
        if not math.isclose(reference, props.A, rel_tol=1.0e-9):
            return False
    return True


def assess_torsion(config, forces, beam, sections=None):
    """Compute applied torque even when no internal-torque model is selected."""
    cfg = validate_torsion(config)
    notes = []
    result = dict(
        status="Unverified",
        applied=None,
        internal=None,
        stress=None,
        limit=None,
        utilization=None,
        notes=notes,
    )

    def stop(reason):
        notes.append(reason)
        return result

    terms, samples, missing = [], [], []
    for q in forces:
        p, e = q["force"], q.get("offset")
        if p == 0:
            continue
        if e is None:
            missing.append(str(q["id"]))
            continue
        if not math.isfinite(p) or not math.isfinite(e) or not math.isfinite(p * e):
            raise ValueError("Invalid force or shear-centre offset.")
        terms.append((q["x"], q.get("end"), p * e))
        samples.append(f"({p:.7g} × {e:.7g})")
    if missing:
        return stop("Missing signed shear-centre offsets for " + ", ".join(missing) + ".")
    total = math.fsum(t[2] for t in terms)
    result["applied"] = total
    equation = " + ".join(samples) if len(samples) <= 12 else f"sum of {len(samples)} load products"
    notes.append(f"Applied Σ(P e) = {equation or '0'} = {total:.8g} lbf·in.")
    restraint = cfg["restraint"]
    if restraint == "Unspecified":
        return stop("No torsional restraint specified. Internal torque and stress are unverified.")
    if restraint == "Supplied torque":
        if cfg["torque"] is None or not cfg["basis"].strip():
            return stop("Supply an internal torque and describe the restraint that produces it.")
        torque = cfg["torque"]
        notes.append(f"Supplied internal T = {torque:.8g} lbf·in. Restraint and source — {cfg['basis']}")
    else:
        torque, x, side = _peak_internal(terms, beam, restraint == "Left end only")
        notes.append(
            f"{restraint} restrains torsion. Reaction = {-total:.8g} lbf·in. "
            "Vertical reactions act through the shear centre. "
            f"Peak internal T = {torque:.8g} lbf·in at x = {x:.7g} in ({side} side). "
            "Positive T balances positive torque to the right."
        )
    result["internal"] = torque
    t, shape = cfg["t"], beam["section_type"]
    if cfg["model"] == "Unverified":
        return stop("No section model selected for torsional stress.")
    if cfg["model"] == "Open angle":
        if shape not in ("Angle", "Custom properties", "Custom draw"):
            return stop("Open-angle sensitivity requires an isolated angle.")
        notes.append(
            "Open-angle sensitivity only. Short, thick or cut legs, restrained warping and "
            "changing sections can invalidate this estimate. No capacity is established."
        )
        if t is None or (cfg["J"] is None and cfg["b"] is None):
            return stop("Enter the angle thickness and either J or the total developed strip length.")
        j = cfg["J"]
        if j is None:
            j = cfg["b"] * t**3 / 3
            notes.append(f"Thin-strip J ≈ {cfg['b']:.7g} × {t:.7g}³ / 3 = {j:.8g} in⁴.")
        stress = abs(torque) * t / j
        notes.append(f"|T| t / J = {abs(torque):.8g} × {t:.7g} / {j:.8g} ≈ {stress:.8g} psi.")
        result.update(stress=stress, status="Sensitivity only")
        return result
    if shape not in ("HSS", "Custom properties", "Custom draw") or not cfg["confirmed"]:
        return stop(
            "Confirm an intact thin-walled, single-cell closed section before using closed-cell shear flow."
        )
    area = cfg["Am"]
    if t is None or area is None:
        return stop("Enter the wall midline area and minimum thickness for the confirmed closed cell.")
    if sections is not None and not _single_cell(sections):
        return stop(
            "The section outline changes or lacks a continuous single closed cell. "
            "A constant closed-cell torsion check is unverified."
        )
    if shape == "HSS" and beam.get("components"):
        wall = beam["components"][0]
        if all(wall.get(k) is not None for k in ("w", "h", "t")):
            midline = (wall["w"] - wall["t"]) * (wall["h"] - wall["t"])
            if t > wall["t"] * (1 + 1.0e-9) or area > midline * (1 + 1.0e-9):
                return stop(
                    "The entered thickness or midline area exceeds the modeled HSS. Review the dimensions."
                )
    if shape == "Custom properties":
        notes.append(
            "No material outline is available. The closed-cell assumption is user-confirmed only."
        )
    stress = abs(torque) / (2 * area * t)
    notes.append(
        f"Confirmed single cell. |T| / (2 Aₘ t) = {abs(torque):.8g} / "
        f"(2 × {area:.7g} × {t:.7g}) = {stress:.8g} psi. "
        "Check the supplied wall dimensions at the governing section."
    )
    result.update(stress=stress, status="No limit", limit=cfg["limit"])
    if cfg["limit"] is not None:
        ratio = stress / cfg["limit"]
        result.update(status="FAIL" if ratio > 1 else "PASS", utilization=ratio)
        notes.append(f"Torsional shear / limit = {stress:.8g} / {cfg['limit']:.8g} = {ratio:.7g}.")
    return result
