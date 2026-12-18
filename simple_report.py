"""Preview, independent-beam worksheet, interactive results and offline exports."""

from __future__ import annotations

import csv
from html import escape
import io
from math import fsum, ulp

from frame_models import model_json
from simple_plots import chart, fbd, spark

SCOPE = (
    "Each selected beam rotates freely at two supports. Prescribed loads replace "
    "the detailed model’s contact, rod and gap solution. No axial frame action, "
    "restraint from other members or shear deformation is included. "
    "These checks do not assess buckling, connections, lugs, local bearing, fatigue, "
    "combined strength, code compliance or authorization to lift."
)
SIGN = (
    "X runs along the package. Transverse x uses the common frame datum. "
    "Applied forces are positive downward, reactions positive upward, "
    "moments positive in sagging and deflections positive downward."
)
HEAD = ("Station", "Beam", "Bending model", "Check", "Demand", "Limit", "Use", "Status")
SCOPE_UNITS = {"M": "lbf·in", "V": "lbf", "v": "in", "stress": "psi", "shear": "psi"}
METRICS = {
    "M": "Bending moment",
    "V": "Shear force",
    "v": "Vertical deflection",
    "stress": "Bending stress",
    "shear": "Average shear",
}


def _h(text):
    return escape(str(text), quote=True)


def _n(value, places=5):
    if value is None:
        return "—"
    if value == 0:
        return "0"
    if abs(value) < 10 ** -places or abs(value) >= 1e10:
        return f"{value:.6g}"
    return f"{value:,.{places}f}".rstrip("0").rstrip(".")


def _percent(ratio):
    if ratio is None:
        return "—"
    if ratio != 1 and round(100 * ratio, 2) == 100:
        return ">100.00%" if ratio > 1 else "<100.00%"
    if 0 < 100 * ratio < 0.005:
        return "<0.01%"
    return f"{100*ratio:,.2f}%"


def _table(head, rows):
    def cell(v):
        style = {"PASS": "good", "FAIL": "bad", "Unverified": "review"}.get(v, "")
        return f'<td class="{style}">{_h(v)}</td>'

    return (
        '<div class="sb-table"><table><thead><tr>'
        + "".join(f"<th>{_h(h)}</th>" for h in head)
        + "</tr></thead><tbody>"
        + "".join("<tr>" + "".join(cell(x) for x in row) + "</tr>" for row in rows)
        + "</tbody></table></div>"
    )


def _para(text, css=""):
    return f'<p class="{css}">{_h(text)}</p>'


def _step(text):
    return _para(text, "eq")


def _summary(plan, results):
    head = (
        "Station",
        "Beam",
        "Model",
        "M (lbf·in)",
        "|σ| (psi)",
        "xσ (in)",
        "Avg τ (psi)",
        "v (in)",
        "xᵥ (in)",
    )
    rows = []
    for r in results:
        peaks = r["peaks"]
        rows.append(
            [
                r["station"],
                r["beam"],
                r["mode"],
                _n(peaks["M"]["M"], 2),
                _n(peaks["stress"]["stress"], 2),
                _n(peaks["stress"]["x"]),
                _n(peaks["shear"]["shear"], 2),
                _n(peaks["v"]["v"], 7),
                _n(peaks["v"]["x"]),
            ]
        )
    return _table(head, rows)


def _checks(plan, r):
    for q, key, name in [
        ("stress", "bending", "Bending (psi)"),
        ("shear", "shear", "Average shear (psi)"),
        ("v", "deflection", "Deflection (in)"),
    ]:
        value = abs(r["peaks"][q][q])
        limit = plan["limits"][key]
        use = value / limit if limit else None
        outcome = ("PASS" if value <= limit else "FAIL") if limit else "No limit"
        yield_alert = " · above yield" if q == "stress" and value > plan["Fy"] else ""
        yield name, value, limit, use, outcome, yield_alert
    t = r["torsion"]
    yield "Torsion (psi)", t["stress"], t["limit"], t["utilization"], t["status"], ""


def _checks_table(plan, results):
    rows = []
    for r in results:
        for check, value, limit, use, status, alert in _checks(plan, r):
            rows.append(
                [
                    r["station"],
                    r["beam"],
                    r["mode"],
                    check + alert,
                    _n(value, 7 if "(in)" in check else 3),
                    _n(limit),
                    _percent(use),
                    status,
                ]
            )
    return _table(HEAD, rows)


def _warnings(plan, results=()):
    notes = [_para(line, "warn") for line in plan["warnings"]]
    exceed = [
        f'{r["station"]} / {r["beam"]} ({r["mode"]})'
        for r in results
        if r["peaks"]["stress"]["stress"] > plan["Fy"]
    ]
    if exceed:
        where = (
            "all calculated cases"
            if len(exceed) == len(results)
            else (
                ", ".join(exceed)
                if len(exceed) <= 4
                else f"{len(exceed)} of {len(results)} calculated cases"
            )
        )
        notes.append(
            _para(
                "Nominal bending stress exceeds the frame yield strength of "
                f'{_n(plan["Fy"])} psi for '
                + where
                + ". Results extrapolate linear elasticity beyond yield. "
                "Plastic redistribution is outside this model.",
                "warn",
            )
        )
    return "".join(notes)


def _distribution(plan):
    head = ("Station", "X (in)", "Package share (lbf)", "Frame added (lbf)", "Total applied (lbf)")
    rows = [
        [s["id"], _n(s["X"]), _n(s["coil"]), _n(s["frame"]), _n(s["total"])] for s in plan["stations"]
    ]
    return (
        "".join(_para(note) for note in plan["notes"])
        + _para(
            f"Package and added frame weights are before the load multiplier. "
            f'Totals include additional loads and the multiplier of {_n(plan["factor"])}.'
        )
        + _table(head, rows)
    )


def _selected(s, bid):
    return next(b for b in s["beams"] if b["id"] == bid)


def _station(plan, sid):
    return next(s for s in plan["stations"] if s["id"] == sid)


def _applied(beams):
    for b in beams:
        for p in b["forces"]:
            yield p["x"], p["end"] if p.get("end") is not None else p["x"], p["force"]


def _diagram(s, beam=None):
    beams = [beam] if beam is not None else s["beams"]
    support = s["pins"] if beam is None else beam
    reactions = [(support[x], support[f]) for x, f in (("a", "left"), ("b", "right"))] if support else []
    loads = list(_applied(beams))
    xs = [b[t] for b in beams for t in ("x0", "x1") if b.get(t) is not None] + [
        x for a, b, _ in loads for x in (a, b)
    ]
    if not xs:
        xs = [x for x, _ in reactions] or [0, 1]
    label = (
        f'{beam["id"]} · effective supports'
        if beam is not None
        else ("Whole frame · physical pins" if support else "Whole frame · applied loads only")
    )
    return fbd(f'Station {s["id"]}   /   {label}', min(xs), max(xs), loads, reactions)


def _load_table(s, beam=None):
    rows = []
    pairs = [(b, p) for b in ([beam] if beam else s["beams"]) for p in b["forces"]]
    has_uniform = any(p.get("end") is not None for b, p in pairs)
    has_direct = any(p.get("direct") is not None for b, p in pairs)
    heads = ["Beam", "Load", "x (in)"]
    if has_uniform:
        heads.extend(["End (in)", "q ↓ (lbf/in)"])
    heads += [
        "Direct input (lbf)" if has_direct else "Share sᵢ",
        "P ↓ (lbf)",
        "Offset e (in)",
        "Beam solved",
    ]
    for b, p in pairs:
        vals = [b["id"], p["id"], _n(p["x"])]
        if has_uniform:
            end = p.get("end")
            q = p["force"] / (end - p["x"]) if end is not None and end > p["x"] else None
            vals.extend([_n(end), _n(q)])
        vals.extend(
            [
                _n(p.get("direct" if has_direct else "share")),
                _n(p["force"]),
                _n(p.get("offset")),
                "Yes" if b["selected"] else "Excluded",
            ]
        )
        rows.append(vals)
    return _table(heads, rows)


def _free_body(s, beam=None):
    body = _diagram(s, beam)
    if beam is None:
        beams = s["beams"]
        support = s["pins"]
        body += _para(
            "Whole-frame pin reactions balance the external loads on all assigned "
            "members, including those outside the beam selection. "
            "They are separate from the effective beam reactions."
            if support
            else "Physical pin reactions are unverified. Only applied loads are shown."
        )
    else:
        beams = [beam]
        support = beam
        body += _para(
            f'{beam["name"]} · Member extends from x = {_n(beam["x0"])} '
            f'to {_n(beam["x1"])} in. Both supports have zero vertical displacement and free rotation.'
        )
    if support is not None:
        a, b = support["a"], support["b"]
        forces = list(_applied(beams))
        load = fsum(p for x, z, p in forces)
        moment = fsum(p * ((x - a) + (z - x) * 0.5) for x, z, p in forces)
        body += _step(f"L = b − a = {_n(b)} − ({_n(a)}) = {_n(b-a)} in")
        body += _step(f'Rᵣ = Σ[Pᵢ(x̄ᵢ − a)] / L = {_n(moment)} / {_n(b-a)} = {_n(support["right"])} lbf')
        body += _step(
            f'Rₗ = ΣPᵢ − Rᵣ = {_n(load)} − ({_n(support["right"])}) = {_n(support["left"])} lbf'
        )
    return body


def _shear_table(beam, r):
    at = {}
    for row in r["rows"]:
        if row["side"] in ("left", "right"):
            at.setdefault(row["x"], {})[row["side"]] = row["V"]
    points = {}
    for p in beam["forces"]:
        if p.get("end") is None:
            points.setdefault(p["x"], []).append(p["id"])
    for x, label in [(beam["a"], "Rₗ"), (beam["b"], "Rᵣ")]:
        points.setdefault(x, []).append(label)
    rows = []
    for x in sorted(points):
        if x in at:
            vv = at[x]
        else:
            close = min(at, key=lambda u: abs(x - u), default=None)
            vv = at[close] if close is not None and abs(close - x) < 1e-9 else {}
        left = vv.get("left", 0.0 if x == beam["x0"] else None)
        right = vv.get("right", 0.0 if x == beam["x1"] else None)
        rows.append(
            [
                ", ".join(points[x]),
                _n(x),
                _n(left),
                _n(right),
                _n(right - left) if right is not None and left is not None else "—",
            ]
        )
    return _table(("Point / support", "x (in)", "V left (lbf)", "V right (lbf)", "Jump (lbf)"), rows)


def _critical_table(peaks):
    rows = []
    for q, name in METRICS.items():
        row = peaks[q]
        rows.append(
            [
                name,
                _n(row[q], 7),
                SCOPE_UNITS[q],
                _n(row["x"], 6),
                row["side"],
                _n(row["A"], 6),
                _n(row["I"], 8),
            ]
        )
    return _table(
        ("Peak magnitude", "Signed value¹", "Unit", "x (in)", "Side", "A (in²)", "I (in⁴)"), rows
    ) + _para(
        "¹ Bending stress and average shear are reported as magnitudes. The other columns use signed responses."
    )


def _stress_steps(p, free):
    out = _step(
        f'Remaining height = {_n(p["ctop"]+p["cbottom"],7)} in   ·   '
        f'Centroid above bottom = {_n(p["cbottom"],7)} in'
    )
    out += _step(
        f'A = {_n(p["A"],8)} in²   ·   I = {_n(p["I"],9)} in⁴   ·   '
        f'Frame ȳ = {_n(p["yc"],7)} in   ·   z̄ = {_n(p["zc"],7)} in'
    )
    if free:
        out += _step(f'k = Izy / Iyy = {_n(p["Izy"],8)} / {_n(p["Iyy"],8)} = {_n(p["k"],8)}')
        out += _step(
            f'Ieff = I − Izy² / Iyy = {_n(p["I"],8)} − ({_n(p["Izy"],8)})² / '
            f'{_n(p["Iyy"],8)} = {_n(p["Ieff"],9)} in⁴'
        )
        out += _step(
            f'|σ| = |M (y − k z) / Ieff| = |{_n(p["M"])} × '
            f'({_n(p["critical_y"],7)} − ({_n(p["k"],7)}) × ({_n(p["critical_z"],7)})) '
            f'/ {_n(p["Ieff"],9)}| = {_n(p["stress"],4)} psi'
        )
        out += _para(
            "Critical fibre coordinates are relative to the centroid. The applied lateral bending moment is zero."
        )
    else:
        for side, sign in [("top", "−"), ("bottom", "+")]:
            out += _step(
                f'S ({side}) = I / c = {_n(p["I"],9)} / {_n(p["c"+side],7)} '
                f'= {_n(p["S"+side],9)} in³'
            )
            out += _step(
                f'σ ({side}) = {sign}M / S = {sign}({_n(p["M"])}) / '
                f'{_n(p["S"+side],9)} = {_n(p["stress_"+side],4)} psi'
            )
        out += _para(
            "Planar bending suppresses lateral curvature. The larger surface magnitude governs."
        )
    return out


def _cut_steps(beam, p):
    """Evaluate each term on the correct side of the bending-critical cut."""
    x = p["x"]
    tol = 8 * ulp(max(1.0, abs(beam["x0"]), abs(beam["x1"]), beam["x1"] - beam["x0"]))

    def included(t):
        return p["side"] != "left" if abs(t - x) <= tol else t < x

    support_terms = [
        (beam[field], beam[R]) for field, R in (("a", "left"), ("b", "right")) if included(beam[field])
    ]
    applied = []
    for a, b, force in _applied([beam]):
        if b == a:
            if included(a):
                applied.append((a, force))
        elif a < x:
            end = min(x, b)
            applied.append(((a + end) / 2, force * (end - a) / (b - a)))
    R = fsum(v for _, v in support_terms)
    P = fsum(v for _, v in applied)
    MR = fsum(v * (x - a) for a, v in support_terms)
    MP = fsum(v * (x - a) for a, v in applied)
    return (
        _para(
            f'Cut at x = {_n(x,7)} in ({p["side"]}). Use forces to the left of this face. '
            "Partial uniform loads act at the midpoint of the included length."
        )
        + _step(f'V = ΣR − ΣP = {_n(R)} − ({_n(P)}) = {_n(p["V"])} lbf')
        + _step(
            f"M = Σ[R(x − xᵣ)] − Σ[P(x − x̄)] = {_n(MR)} − ({_n(MP)}) "
            f'= {_n(p["M"])} lbf·in = {_n(p["M"]/12)} lbf·ft'
        )
    )


def _outline(m, beam, p, cache):
    from simple_analysis import sections
    from frame_visuals import section_svg

    bid = beam["id"]
    if bid not in cache:
        cache[bid] = sections(m, bid)
    sec, geom = cache[bid].at(p["x"], side={"left": -1, "right": 1}.get(p["side"], 0))
    return section_svg(geom, sec, f'{bid} · x = {_n(p["x"])} in · {p["side"]}')


def _worksheet(m, plan, beam, r, cache, paper=False):
    p = r["peaks"]["stress"]
    sh = r["peaks"]["shear"]
    d = r["peaks"]["v"]
    free = r["mode"] != "Planar"
    out = (
        []
        if paper
        else [
            "<h4>Beam equilibrium</h4>",
            _step(
                f'Force residual = {_n(r["force_error"])} lbf   ·   '
                f'Moment residual = {_n(r["moment_error"])} lbf·in'
            ),
            _shear_table(beam, r),
        ]
    )
    out += [
        "<h4>Critical sections</h4>",
        _critical_table(r["peaks"]),
        "<h4>Section at peak bending stress</h4>",
        _cut_steps(beam, p),
    ]
    if beam["manual"]:
        out.append(
            _para(
                "Manual properties. The free lateral stress envelope uses the bounding "
                "rectangle and may lie outside the material."
                if free
                else "Manual properties apply to the full beam. No material outline was supplied."
            )
        )
    else:
        out += ['<div class="sb-critical"><div>', _outline(m, beam, p, cache), "</div><div>"]
    out.append(_stress_steps(p, free))
    if not beam["manual"]:
        out.append("</div></div>")
    out += [
        "<h4>Average direct shear</h4>",
        _step(
            f'At x = {_n(sh["x"],7)} in ({sh["side"]})   ·   τavg = |V| / A = '
            f'|{_n(sh["V"])}| / {_n(sh["A"],8)} = {_n(sh["shear"],5)} psi'
        ),
        "<h4>Elastic deflection</h4>",
        _para(
            "Integrate the curvature over intervals bounded by force and section changes. "
            "Enforce continuous slope and displacement. Compare interior zero-slope points with the ends."
        ),
        _step(f'v(a) = v(b) = 0   ·   v″(x) = −M(x) / [E {"Ieff" if free else "I"}(x)]'),
        _step(
            f'At x = {_n(d["x"],7)} in   ·   v″ = −({_n(d["M"])}) / '
            f'({_n(plan["E"])} × {_n(d["Ieff"],9)}) = {_n(-d["M"]/(plan["E"]*d["Ieff"]),9)} in⁻¹'
        ),
        _step(f'v = {_n(d["v"],8)} in   ·   slope = {_n(d["theta"],8)} rad'),
        "<h4>Eccentricity and torsion</h4>",
    ]
    t = r["torsion"]
    out.append(
        _table(
            ("Applied (lbf·in)", "Internal (lbf·in)", "Shear (psi)", "Status"),
            [[_n(t["applied"]), _n(t["internal"]), _n(t["stress"]), t["status"]]],
        )
    )
    out.extend(_para(note) for note in t["notes"])
    if paper:
        return "".join(out)
    out.append("<h4>Comparisons</h4>")
    out.append(_checks_table(plan, [r]))
    out.append(
        _para("Utilization = demand magnitude ÷ limit. Each status applies to its own check only.")
    )
    return "".join(out)


def _basis(m, plan):
    s = m["analysis"]["simple"]
    if s.get("bending") is not None and s["bending"] > 0:
        limit = f'Entered bending limit = {_n(plan["limits"]["bending"])} psi'
    else:
        limit = (
            f'Bending limit = Fy / design factor = {_n(plan["Fy"])} / {_n(s.get("factor_y"))}'
            f' = {_n(plan["limits"]["bending"])} psi'
        )
    return (
        _para(SIGN)
        + _para(SCOPE)
        + _step(f'E = {_n(plan["E"])} psi   ·   Fy = {_n(plan["Fy"])} psi')
        + _step(limit)
        + _para(
            "V/A is the average direct shear. Compare this average to the selected "
            "reference limit separately from torsion. Any unverified check remains open."
        )
    )


def _csv(rows):
    def safe(v):
        # Keep negative numbers numeric. Only untrusted strings need shielding.
        if isinstance(v, str) and v.lstrip(" \t\r\n\ufeff").startswith(("=", "+", "-", "@")):
            return "'" + v
        return v

    out = io.StringIO(newline="")
    writer = csv.writer(out)
    for row in rows:
        writer.writerow([safe(v) for v in row])
    return out.getvalue()


def chart_csv(results):
    cols = "x side V M v theta stress stress_top stress_bottom shear A I yc zc ctop cbottom Stop Sbottom Iyy Izy Ieff k critical_y critical_z".split()

    def rows():
        yield ["station", "beam", "mode", *cols]
        for r in results:
            for p in r["rows"]:
                yield [r["station"], r["beam"], r["mode"], *(p.get(k) for k in cols)]

    return _csv(rows())


def force_csv(plan):
    def rows():
        yield [
            "station",
            "X_in",
            "scope",
            "beam",
            "beam_selected",
            "source",
            "x_in",
            "end_in",
            "applied_down_lbf",
            "reaction_up_lbf",
            "offset_in",
            "applied_torque_lbf_in",
            "seat_share",
            "direct_input_lbf",
        ]
        for s in plan["stations"]:
            sid, X = s["id"], s["X"]
            for b in s["beams"]:
                for p in b["forces"]:
                    e = p.get("offset")
                    yield [
                        sid,
                        X,
                        "applied",
                        b["id"],
                        b["selected"],
                        p["id"],
                        p["x"],
                        p.get("end"),
                        p["force"],
                        None,
                        e,
                        p["force"] * e if e is not None else None,
                        p.get("share"),
                        p.get("direct"),
                    ]
                if b["selected"]:
                    for pos, side in (("a", "left"), ("b", "right")):
                        yield [
                            sid,
                            X,
                            "member",
                            b["id"],
                            True,
                            side,
                            b[pos],
                            None,
                            None,
                            b[side],
                            None,
                            None,
                            None,
                            None,
                        ]
            if s["pins"]:
                for pos, side in (("a", "left"), ("b", "right")):
                    yield [
                        sid,
                        X,
                        "physical pin",
                        None,
                        None,
                        side,
                        s["pins"][pos],
                        None,
                        None,
                        s["pins"][side],
                        None,
                        None,
                        None,
                        None,
                    ]

    return _csv(rows())


def checks_csv(plan, results):
    def rows():
        yield [
            "station",
            "beam",
            "mode",
            "check",
            "demand",
            "limit",
            "utilization_ratio",
            "status",
            "alert",
        ]
        for r in results:
            for row in _checks(plan, r):
                yield [r["station"], r["beam"], r["mode"], *row]

    return _csv(rows())


STYLE = """
.sbw {font-family:Arial,sans-serif; color:#18334b; font-size:14px; line-height:1.45; font-variant-numeric:tabular-nums}
.sbw h1,.sbw h2,.sbw h3,.sbw h4,.sbw p {margin:0; padding:0; letter-spacing:normal; line-height:1.35; overflow-wrap:anywhere}
.sbw h1 {font-size:2.05em; margin-bottom:.2em}
.sbw h2 {font-size:1.52em; padding-top:.62em; border-top:2px solid #2865a0; margin:1.2em 0 .55em}
.sbw h3 {font-size:1.19em; margin:1.3em 0 .45em; color:#1a598c}
.sbw h4 {font-size:1.04em; color:#20547f; margin:.92em 0 .45em}
.sbw p {font-size:1em; margin:.4em 0 .65em}
.sbw p.eq {padding:.5em .85em; margin:.25em 0; background:#f4f8fc; border-left:3px solid #7aa8ce; font-size:1.02em}
.sbw p.warn {padding:.65em .85em; color:#8b322f; border-left:3px solid #bc4643; background:#fff4f0}
.sbw p.tag {font-size:.84em; font-weight:bold; text-transform:uppercase; letter-spacing:.1em; color:#2566a0}
.sbw .sb-table {overflow-x:auto; margin:.7em 0 1em}
.sbw table {border-collapse:collapse; width:100%; font-size:.94em; text-align:left}
.sbw th,.sbw td {font-size:1em; padding:.42em .62em; color:inherit; border:0; border-bottom:1px solid #d5e3ee; vertical-align:top; text-align:right; white-space:nowrap}
.sbw th {background:#e8f1f9; color:#23557d; font-weight:600}
.sbw td:first-child,.sbw th:first-child {text-align:left}
.sbw tr:nth-child(even){background:#f8fafc}
.sbw td.good {color:#09664c; font-weight:bold}
.sbw td.bad {color:#ad3228; font-weight:bold}
.sbw td.review {color:#885021; font-weight:bold}
.sbw svg {display:block; width:100%; height:auto}
.sbw .sb-critical {display:grid; grid-template-columns:minmax(0,31%) minmax(0,1fr); align-items:center; gap:1.1em; margin:.8em 0}
.sbw .pair {display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:.75em; margin:.8em 0}
"""
PRINT_STYLE = """
body {margin:0; background:#eef3f8}
main {max-width:1080px; margin:2em auto; background:#fff; padding:3em}
@page {size:auto; margin:14mm}
@media only screen and (max-width:700px) {
  main {padding:1em; margin:0}
  .sbw .pair,.sbw .sb-critical {grid-template-columns:1fr}
}
@media print {
  * {print-color-adjust:exact; -webkit-print-color-adjust:exact}
  body {background:white}
  main {padding:0; margin:0}
  .sbw {font-size:9.5pt}
  .sbw h3 {margin:.9em 0 .4em}
  .sbw h4 {margin:.7em 0 .3em}
  .sbw p {margin:.3em 0 .5em}
  .sbw p.eq {margin:.21em 0; padding:.33em .78em}
  .sbw .sb-table {margin:.52em 0 .7em}
  .sbw .compact {font-size:.95em}
  .sbw .compact th,.sbw .compact td {padding:.18em .38em}
  .sbw .sb-compare {break-before:page}
  .sbw .sb-compare th,.sbw .sb-compare td {padding:.35em .42em}
  .sbw .sb-station {break-inside:avoid}
  .sbw .sb-jumps h4 {margin:.4em 0}
  .sbw .sb-jumps th,.sbw .sb-jumps td {padding:.12em .23em}
  .sbw .sb-long th,.sbw .sb-long td {font-size:7pt; line-height:1.12; padding:.03em .17em}
  .sbw .sb-jumps .sb-table {margin:.05em 0 .3em}
  .sbw h1,.sbw h2,.sbw h3,.sbw h4 {break-after:avoid}
  .sbw h2 {margin-top:0}
  .sbw .sb-page {break-before:page}
  .sbw .sb-critical,.sbw .pair,.sbw svg,.sbw tr,.sbw p {break-inside:avoid}
  .sbw .sb-table {overflow:visible}
  .sbw table {font-size:.87em}
  .sbw th,.sbw td {white-space:normal; overflow-wrap:anywhere; padding:.29em .42em}
}
"""


def _graphs(r, beam):
    curves = [spark(r["rows"], q, r["peaks"][q]) for q in ("M", "V", "v", "stress", "shear")]
    jumps = _shear_table(beam, r)
    if jumps.count("<tr>") <= 9:
        last = (
            '<div class="pair">'
            + curves[-1]
            + '<div class="sb-jumps"><h4>Shear at point loads (lbf)</h4>'
            + jumps
            + "</div></div>"
        )
    elif jumps.count("<tr>") <= 21:
        last = (
            '<div class="pair">' + curves[-1] + '<div class="sb-jumps sb-long">' + jumps + "</div></div>"
        )
    else:
        last = '<div class="pair">' + curves[-1] + '</div><div class="sb-jumps">' + jumps + "</div>"
    return (
        '<div class="pair">'
        + "".join(curves[:2])
        + "</div>"
        + '<div class="pair">'
        + "".join(curves[2:4])
        + "</div>"
        + last
    )


def report_html(m, plan, results, project="", name=""):
    """Build a complete, script-free document with all stations and solved members."""
    title = name or m.get("title") or "Shipping frame"
    tag = "Shipping Frame Load Analyzer" + ("   /   " + project if project else "")
    cls = "sb-compare" if len(results) > 4 else ""
    body = [
        '<!doctype html><html lang="en"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        f"<title>{_h(title)} · Simplified Beam Analysis</title><style>{STYLE}{PRINT_STYLE}</style>",
        '</head><body><main class="sbw">',
        _para(tag, "tag"),
        f"<h1>{_h(title)}</h1>",
        _para("Simplified Beam Analysis   /   Static vertical loading", "tag"),
        _basis(m, plan),
        _warnings(plan, results),
        "<h3>Peak responses</h3>",
        _summary(plan, results),
        f'<div class="{cls}"><h3>Demand and utilization</h3>',
        _checks_table(plan, results),
        _para("Utilization = demand magnitude ÷ limit. Each status applies only to the named check."),
        "</div>",
        '<div class="compact"><h2 class="sb-page">Load distribution</h2>',
        _distribution(plan),
    ]
    for s in plan["stations"]:
        body += [
            f'<div class="sb-station"><h3>Station {_h(s["id"])} · Whole frame</h3>',
            _free_body(s),
            _load_table(s),
            "</div>",
        ]
    body.append("</div>")
    cache = {}
    for r in results:
        s = _station(plan, r["station"])
        beam = _selected(s, r["beam"])
        body += [
            f'<h2 class="sb-page">Station {_h(s["id"])} / {_h(beam["id"])} · {_h(beam["name"])}</h2>',
            _para(f'{r["mode"]} bending   /   Simply supported member', "tag"),
            _free_body(s, beam),
            _para(
                f'Balance residuals   ·   Force = {_n(r["force_error"])} lbf   ·   Moment = {_n(r["moment_error"])} lbf·in'
            ),
            _graphs(r, beam),
            '<h3 class="sb-page">Calculation worksheet · '
            + _h(s["id"])
            + " / "
            + _h(r["beam"])
            + " / "
            + _h(r["mode"])
            + "</h3>",
            _worksheet(m, plan, beam, r, cache, paper=True),
        ]
    body.append("</main></body></html>")
    return "".join(body)


def _show(content):
    import streamlit as st
    import re
    from base64 import b64encode

    def image(match):
        # Streamlit sanitizes inline SVG in st.html. Keep the same vector
        # artwork as the standalone report, displayed as an inert image.
        uri = b64encode(match.group(0).encode("utf-8")).decode("ascii")
        return f'<img alt="Frame calculation diagram" style="width:100%;height:auto" src="data:image/svg+xml;base64,{uri}">'

    if content:
        view = re.sub(r"<svg\b.*?</svg>", image, content, flags=re.S)
        st.html(f'<style>{STYLE}</style><div class="sbw">{view}</div>')


def _choose(container, label, options, key):
    import streamlit as st

    if key in st.session_state and st.session_state[key] not in options:
        del st.session_state[key]
    return container.selectbox(label, options, key=key, persist_state="session")


def _station_choice(plan, prefix, container):
    sid = _choose(container, "Frame station", [s["id"] for s in plan["stations"]], prefix + "_station")
    return _station(plan, sid)


def _loads(s, container, key):
    options = ["Whole frame"] + [b["id"] for b in s["beams"] if b["selected"]]
    bid = _choose(container, "Free-body diagram", options, key)
    b = None if bid == "Whole frame" else _selected(s, bid)
    _show(_free_body(s, b) + _load_table(s, b))


def render_preview(m, plan):
    import streamlit as st

    st.subheader("Loads and support lines")
    _show(_warnings(plan))
    with st.expander("Load distribution and assumptions", expanded=True):
        _show(_distribution(plan))
    c, d = st.columns(2)
    s = _station_choice(plan, "sf_sb_pre", c)
    _loads(s, d, "sf_sb_pre_fbd")
    st.caption(SIGN)


def _downloads(m, plan, results):
    import json
    import streamlit as st

    state = st.session_state
    project = (state.get("suite_project") or {}).get("name", "")
    name = state.get("editing_name", "")
    # Freeze editable geometry before any deferred generation. The solved rows
    # are immutable for this run and contain no references to widget inputs.
    model = model_json(m)
    st.divider()
    cols = st.columns(5)
    controls = [
        (
            "Printable report",
            lambda: report_html(json.loads(model), plan, results, project, name).encode("utf-8"),
            "report.html",
            "text/html",
        ),
        ("Chart data CSV", lambda: chart_csv(results).encode("utf-8-sig"), "curves.csv", "text/csv"),
        ("Forces CSV", lambda: force_csv(plan).encode("utf-8-sig"), "forces.csv", "text/csv"),
        ("Checks CSV", lambda: checks_csv(plan, results).encode("utf-8-sig"), "checks.csv", "text/csv"),
        ("Frame JSON", model, "design.json", "application/json"),
    ]
    for i, (label, data, suffix, mime) in enumerate(controls):
        cols[i].download_button(
            label,
            data,
            "simplified_frame_" + suffix,
            mime,
            key="sf_sb_out_" + str(i),
            width="stretch",
            on_click="ignore",
        )
    st.caption(
        "Downloads cover every calculated station and beam. Open the HTML report in a browser to print or save it as PDF."
    )


def render_results(m, plan, results):
    import streamlit as st

    st.subheader("Simplified beam results")
    _show(_warnings(plan, results))
    _show(_summary(plan, results))
    st.caption(
        "Signed values at the largest magnitudes. Stress and movement can peak at different sections."
    )
    if (
        any(b["manual"] for s in plan["stations"] for b in s["beams"] if b["selected"])
        and m["analysis"]["simple"]["free"]
    ):
        st.warning(
            "For manual sections, free lateral bending gives a stress bound from the corners of the bounding rectangle."
        )
    c, d = st.columns(2)
    s = _station_choice(plan, "sf_sb_post", c)
    here = [r for r in results if r["station"] == s["id"]]
    modes = list(dict.fromkeys(r["mode"] for r in here))
    mode = _choose(d, "Bending model", modes, "sf_sb_mode")
    active = [r for r in here if r["mode"] == mode]
    _show(_checks_table(plan, active))
    st.caption(
        "Each comparison covers only the listed check. Unverified torsion requires additional information."
    )
    tabs = st.tabs(
        ["Bending moment", "Shear force", "Deflection", "Stress", "Forces", "Calculations"],
        key="sf_sb_result_tab",
        on_change="rerun",
    )
    ids = [r["beam"] for r in active]
    for tab, q in zip(tabs[:4], ("M", "V", "v", "stress")):
        if getattr(tab, "open", True) is False:
            continue
        with tab:
            bid = _choose(st, "Show beam", ["All beams", *ids], "sf_sb_plot_" + q)
            if q == "stress":
                choices = {
                    "Bending magnitude": "stress",
                    "Top fibre": "stress_top",
                    "Bottom fibre": "stress_bottom",
                    "Average shear": "shear",
                }
                choice = st.radio("Stress display", list(choices), horizontal=True, key="sf_sb_surfaces")
                q = choices[choice]
            pairs = [
                (r["beam"] + " · " + _selected(s, r["beam"])["name"], r)
                for r in active
                if bid in ("All beams", r["beam"])
            ]
            st.plotly_chart(
                chart(pairs, q),
                width="stretch",
                key="sf_sb_curve_" + q,
                config={
                    "displaylogo": False,
                    "scrollZoom": True,
                    "toImageButtonOptions": {"scale": 2, "filename": "simple_beam_" + q},
                },
            )
            st.caption(
                "Hover for position, side and section properties. Repeated x values show both faces of a jump. Deflection is positive downward."
            )
    if getattr(tabs[4], "open", True) is not False:
        with tabs[4]:
            _loads(s, st, "sf_sb_post_fbd")
            _show(_distribution(plan))
    if getattr(tabs[5], "open", True) is not False:
        with tabs[5]:
            st.subheader("Calculation worksheet")
            bid = _choose(st, "Worked beam", ids, "sf_sb_worked")
            b = _selected(s, bid)
            r = next(r for r in active if r["beam"] == bid)
            _show(
                _basis(m, plan)
                + _distribution(plan)
                + _free_body(s)
                + _load_table(s)
                + _free_body(s, b)
                + _worksheet(m, plan, b, r, {})
            )
    _downloads(m, plan, results)
    st.caption(SCOPE)
