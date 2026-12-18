"""Controls for the independent member method, hosted inside the frame calculator."""

from __future__ import annotations

import hashlib
import streamlit as st

from decimal_inputs import has_errors, parse_number, display
from frame_models import model_json
from simple_analysis import build_plan, solve_plan, sections, cg_snapshot
from simple_config import (
    METHODS,
    STATIONS,
    SOURCES,
    DISTRIBUTIONS,
    ROLES,
    PINS,
    seat,
    new_config,
    suggest,
)
from simple_torsion import torsion_controls
from simple_analysis import station_label
from shipping_frame_calculator import ninput, bound_checkbox, choose

P = "sf_iso_"


def _clear(*prefixes):
    for k in list(st.session_state):
        if k.startswith(prefixes):
            del st.session_state[k]


def _num(q, field, label, key=P, minimum=None, step=0.25, **kw):
    q[field] = ninput(label, q.get(field), key + field, minimum=minimum, step=step, **kw)


def _pick(q, field, label, options, key=P, **kw):
    q[field] = choose(label, options, q[field], key + field, **kw)


def _flag(q, field, label, key=P):
    q[field] = bound_checkbox(label, q[field], key + field, persist_state="session")


def method_control(m):
    a = m["analysis"]
    current = METHODS[1 if a.get("method") == "simplified" else 0]
    choice = choose("Analysis method", METHODS, current, "sf_method")
    if choice != current:
        a["method"] = "simplified" if choice == METHODS[1] else "detailed"
        _clear("sf_solution", "sf_mesh_result", "sf_iso_result")
    if choice == METHODS[1]:
        if "simple" not in a:
            a["simple"] = new_config(m)
        st.caption(
            "Independent simply supported beams. Check the load allocation and effective support lines below."
        )
        return True
    return False


def _copy_cg():
    state = st.session_state
    rec = next(
        (r for r in state.suite_project["calculations"] if r["id"] == state[P + "cg_record"]), None
    )
    try:
        if rec is None:
            raise ValueError("Select a saved CG calculation.")
        weight, cg = cg_snapshot(rec["inputs"])
        m = state.sf_model
        m["loading"]["coil_weight"] = weight
        m["analysis"]["simple"]["cg"] = cg
        _clear("sf_load_W", P + "cg__")
        state.pop(P + "cg", None)
        state[P + "copied"] = True
    except (ValueError, ArithmeticError, TypeError, KeyError) as exc:
        state[P + "copy_error"] = str(exc)


def _station_inputs(m, s):
    n = m["loading"]["frames"]
    direct = s["distribution"] == DISTRIBUTIONS[2]
    if not direct:
        with st.expander("Package and frame stations", expanded=True):
            _pick(s, "stations", "Frame allocation", STATIONS)
            if s["stations"] == STATIONS[0]:
                st.caption("One carrying frame. Weight, frame count and fraction come from Loading.")
            else:
                st.caption(
                    f"{n} frame stations from Loading. The frame geometry repeats at each X. The share in Loading is bypassed."
                )
            saved = {
                q["id"]: q["name"]
                for q in st.session_state.get("suite_project", {}).get("calculations", [])
                if q["kind"] == "coil_cg"
            }
            if saved:
                with st.expander("Copy saved CG inputs"):
                    st.caption(
                        "This replaces the shared package weight in Loading and the Xcg below. No live link. Check the longitudinal datum and whether water is included."
                    )
                    choose(
                        "Saved CG record",
                        list(saved),
                        next(iter(saved)),
                        P + "cg_record",
                        format_func=saved.get,
                    )
                    st.button("Copy weight and Xcg", key=P + "copy", on_click=_copy_cg)
                if st.session_state.pop(P + "copied", False):
                    st.success("Copied. Check the weight and water basis.")
                if msg := st.session_state.pop(P + "copy_error", None):
                    st.error(msg)
            _flag(s, "include_water", "Add water separately")
            _num(s, "cg", "Dry package Xcg (in)" if s["include_water"] else "Package Xcg (in)", step=1.0)
            if s["include_water"]:
                st.caption(
                    "Use dry package weight in Loading. The water contributes weight and first moment."
                )
                _num(s, "water", "Water weight (lbf)", minimum=0.0, step=10.0)
                _num(s, "water_cg", "Water Xcg (in)")
            elif s["stations"] != STATIONS[1]:
                st.caption("Xcg is optional for entered shares. No extra water will be added.")
            for i, q in enumerate(s["coordinates"][:n]):
                if s["stations"] == STATIONS[0] and (n > 1 or s["cg"] is None):
                    break
                k = P + "station_" + str(i) + "_"
                _num(q, "X", f"Station {station_label(i)} · X (in)", k)
                if s["stations"] == STATIONS[2]:
                    _num(q, "share", f"{station_label(i)} · share (0–1)", k, 0.0, 0.05, maximum=1.0)
    else:
        st.caption(
            "One frame. Enter unscaled seat forces including the coil share. Loading package and water inputs are bypassed."
        )
    with st.expander("Frame weight and lift points", expanded=True):
        _pick(s, "weight_source", "Frame weight source", SOURCES[:3] + [SOURCES[4 if direct else 3]])
        if s["weight_source"] == SOURCES[0]:
            _num(s, "frame_weight", "Total weight per frame (lbf)", minimum=0.0, step=10.0)
            st.caption(
                "Include all members, rods and hardware. Enter 0 only for a deliberate exclusion."
            )
        elif s["weight_source"] == SOURCES[1]:
            st.caption(
                "All modeled beams, welded blocks and rods count toward weight. Add omitted hardware separately."
            )
        elif s["weight_source"] == SOURCES[2]:
            st.caption(
                "Loads marked Frame weight are pooled and shared at seats, replacing their original positions."
            )
        st.caption("The self-weight checkbox under Loading applies only to Detailed Frame Analysis.")
        if m["loads"]:
            st.warning("Check for duplicate weight. Classify every beam load before solving.")
        for item in m["loads"]:
            k = P + "extra_" + item["id"] + "_"
            row = s["extra"][item["id"]]
            _pick(row, "role", item["id"] + " · " + item["name"], ROLES, k)
            if row["role"] == "Additional":
                _num(row, "offset", "Signed offset e (in)", k)
        _pick(s, "pins", "Physical lifting reactions", PINS)
        if s["pins"] == PINS[1]:
            _num(s, "left_pin", "Left lift line x (in)")
            _num(s, "right_pin", "Right lift line x (in)")
        st.caption(
            "Two physical lift lines give the whole-frame reactions by equilibrium. They may differ from the beam supports."
        )


def _holes(q, k):
    with st.expander("Local web holes · " + str(len(q["holes"]))):
        st.caption(
            "Through-web net section. Use frame x, y above beam datum, and section z at mid-thickness. A lift marker alone removes no steel."
        )
        if st.button("＋ Add web hole", key=k + "add_hole", disabled=len(q["holes"]) >= 300):
            q["holes"].append(dict.fromkeys(("x", "y", "z", "diameter", "t")))
        for i, h in enumerate(q["holes"]):
            prefix = k + "hole_" + str(i) + "_"
            st.markdown(f"**Hole {i+1}**")
            _num(h, "x", "Hole centre x (in)", prefix)
            _num(h, "y", "Height y (in)", prefix)
            _num(h, "z", "Web centre z (in)", prefix)
            _num(h, "diameter", "Hole diameter (in)", prefix, 0.000001, 0.0625)
            _num(h, "t", "Web thickness (in)", prefix, 0.000001, 0.0625)

            def remove(i=i):
                q["holes"].pop(i)
                _clear(k + "hole_")

            def duplicate(i=i):
                q["holes"].append(q["holes"][i].copy())

            a, b = st.columns(2)
            a.button(
                "Duplicate", key=prefix + "copy", on_click=duplicate, disabled=len(q["holes"]) >= 300
            )
            b.button("Remove", key=prefix + "delete", on_click=remove)


def _primary(m, s):
    st.markdown("**Primary beams**")
    st.caption(
        "Review suggested assignments. Effective supports start at the beam ends. Use the frame x datum for all positions."
    )
    if not m["beams"]:
        st.caption("Add beams under Design.")
    for b in m["beams"]:
        bid = b["id"]
        q = s["beams"][bid]
        k = P + "beam_" + bid + "_"
        _flag(q, "selected", f'{bid} · {b["name"]}', k)
        if q["selected"]:
            with st.expander(f"{bid} · Supports, holes and torsion"):
                _num(q, "a", "Left support x (in)", k)
                _num(q, "b", "Right support x (in)", k)

                def ends(q=q, k=k, b=b):
                    q.update(a=b["x"], b=b["x"] + b["length"])
                    _clear(k + "a", k + "b")

                st.button(
                    "Use beam ends",
                    key=k + "ends",
                    on_click=ends,
                    disabled=None in (b["x"], b["length"]),
                )
                _holes(q, k)
                torsion_controls(q["torsion"], k)
        elif q["holes"]:
            with st.expander(f"{bid} · Weight geometry"):
                _holes(q, k)


def _add_manual():
    state = st.session_state
    s = state.sf_model["analysis"]["simple"]
    raw = state.get(P + "positions", "").strip()
    try:
        xs = [parse_number(x) for x in raw.replace("\n", ",").split(",")] if raw else [None]
        if len(s["seats"]) + len(xs) > 600:
            raise ValueError("Maximum of 600 seats per design.")
    except ValueError as exc:
        state[P + "message"] = str(exc)
        return
    for x in xs:
        ident = next("M" + str(i) for i in range(1, 602) if "M" + str(i) not in s["seats"])
        s["seats"][ident] = seat(state.get(P + "new_target"), x)
    state[P + "positions"] = ""


def _seats(m, s):
    names = {b["id"]: b["name"] for b in m["beams"]}
    labels = lambda v: f'{v} · {names.get(v,"")}'
    coils = {q["id"]: q for q in m["coils"]}
    st.markdown("**Seat assignments**")
    st.caption(
        "Unchecking a beam retains its loads in the frame balance. Exclude a seat only when it carries no weight."
    )
    if any(s["seats"][ident]["active"] and s["seats"][ident]["beam"] is None for ident in coils):

        def fill_missing():
            for ident, c in coils.items():
                row = s["seats"][ident]
                if row["active"] and row["beam"] is None:
                    row["beam"] = suggest(m, c)
                    _clear(P + "seat_" + ident + "_beam")

        st.button("Suggest missing beam assignments", key=P + "suggest", on_click=fill_missing)
    with st.expander("Add seats without coil geometry"):
        st.caption("Use for known point positions. Manual seats do not cut the steel.")
        choose(
            "Default beam",
            list(names),
            next((k for k, q in s["beams"].items() if q["selected"]), None),
            P + "new_target",
            format_func=labels,
        )
        st.text_input(
            "Seat x positions (in), comma separated", key=P + "positions", placeholder="8.5, 18, 27-1/2"
        )
        st.button("＋ Add seat positions", key=P + "add_seats", on_click=_add_manual, disabled=not names)
        if msg := st.session_state.pop(P + "message", None):
            st.error(msg)
    for ident, q in list(s["seats"].items()):
        c = coils.get(ident)
        x = c["x"] if c else q["x"]
        k = P + "seat_" + ident + "_"
        summary = (q["beam"] or "Assign beam") if q["active"] else "Non-carrying"
        with st.expander(f'{ident} · x = {display(x) or "?"} in · {summary}'):
            _flag(q, "active", "Load-carrying seat", k)
            if c is None:
                _num(q, "x", "Seat x (in)", k)

                def remove(ident=ident, k=k):
                    del s["seats"][ident]
                    _clear(k)

                st.button("Remove seat", key=k + "delete", on_click=remove)
            else:
                st.caption(
                    f'{c["name"]} · position from Design. Leave the cut radius blank for the design radius, or enter 0 for no cut.'
                )
                _num(q, "radius", "Steel cut radius (in)", k, 0.0, 0.125)
            if not q["active"]:
                continue
            _pick(q, "beam", "Carrying beam", list(names), k, format_func=labels)
            if s["distribution"] == DISTRIBUTIONS[1]:
                if c:
                    st.caption("Relative share from Loading · " + display(c.get("share")))
                else:
                    _num(q, "share", "Relative share", k, 0.0)
            if s["distribution"] == DISTRIBUTIONS[2]:
                _num(q, "force", "Seat force (lbf)", k, 0.0, 10.0)
            _num(q, "offset", "Signed offset from shear centre (in)", k, step=0.125)


def simplified_panel(m):
    s = m["analysis"]["simple"]
    before = s["distribution"]
    _pick(s, "distribution", "Seat loads", DISTRIBUTIONS)
    if before != s["distribution"]:
        if s["distribution"] == DISTRIBUTIONS[2] and s["weight_source"] == SOURCES[3]:
            s["weight_source"] = SOURCES[4]
        elif s["distribution"] != DISTRIBUTIONS[2] and s["weight_source"] == SOURCES[4]:
            s["weight_source"] = SOURCES[3]
        _clear(P + "weight_source")
    _station_inputs(m, s)
    _primary(m, s)
    _seats(m, s)
    with st.expander("Bending, limits and refinement"):
        st.caption(
            "Planar M/S suppresses lateral curvature. The optional comparison frees lateral bending under the same prescribed loads."
        )
        _flag(s, "free", "Also solve free lateral bending")
        _flag(s, "refine", "Use finer peak search and integration")
        _num(s, "factor_y", "Design factor on yield", minimum=0.000001, step=0.1)
        _num(s, "bending", "Bending limit override (psi)", minimum=0.000001, step=100.0)
        _num(s, "shear", "Average shear limit (psi)", minimum=0.000001, step=100.0)
        _num(s, "deflection", "Deflection limit (in) · optional", minimum=0.000001, step=0.01)
        st.caption(
            "Blank bending override uses material Fy divided by the design factor. The 9,093 psi shear value is a project comparison default. Confirm limits for this design."
        )


def render_simple(m, calculate):
    from simple_report import render_preview, render_results
    from shapely.errors import GEOSException

    st.caption("Simplified Beam Analysis · independent supports · static vertical loads · in, lbf, psi")
    state = st.session_state
    digest = hashlib.sha256(model_json(m).encode()).hexdigest()
    if digest != state.get(P + "result_hash") or calculate:
        _clear(P + "result")
    try:
        if P + "result_plan" not in state:
            state[P + "result_plan"] = build_plan(m)
            state[P + "result_hash"] = digest
        plan = state[P + "result_plan"]
        if P + "result_values" not in state:
            if not calculate:
                slot = st.empty()
                with slot.container():
                    render_preview(m, plan)
                    if not st.button("Calculate results", key="sf_iso_calculate", type="primary"):
                        return
                slot.empty()
            with st.spinner("Checking net sections and integrating the beam response…"):
                state[P + "result_values"] = solve_plan(m, plan)
        render_results(m, plan, state[P + "result_values"])
    except (ValueError, KeyError, TypeError, IndexError, ArithmeticError, GEOSException) as exc:
        if isinstance(exc, (KeyError, TypeError, IndexError)):
            st.warning(f"Complete the beam geometry and load assignments. Input detail: {exc}")
        else:
            (st.error if calculate else st.info)(str(exc))
