"""Read-only, offline exports of one calculated design. No solver dependency."""
from __future__ import annotations

import csv
from html import escape
import io

CHECKS = {
    "Pt": ("Net-section tension", "3-45"),
    "Pb": ("Single-plane fracture", "3-49"),
    "Pv": ("Double-plane shear", "3-50"),
    "Pbr": ("Pin bearing", "3-53"),
}
PROFILES = {"flat": "Flat top", "corners": "Rounded corners", "arc": "Circular crown"}
KINDS = {"plate": "Lug plate", "angle": "Angle end"}
MEMBERS = {"unknown": "Review pending", "negligible": "Additional stresses judged negligible",
           "stresses": "Entered gross and local stresses at one point"}
LOADS = {"direct": "Direct load per hole", "equal": "Equal reactions", "offset": "Offset load"}
REFERENCE = "ASME BTH-1–2020 · Category B · Service Class 0 · Nd = 3"
SCOPE = ("Static vertical pull in the plane of the plate. This calculation checks the hole only. "
         "Verify the pin, shackle, welds, frame and rigging separately before lifting.")
CASE_UNITS = {
    "t": "in", "Dh": "in", "Dactual": "in", "Dp": "in", "B": "in", "R": "in", "be": "in",
    "a": "in", "r": "in", "ratio": "", "Cr": "", "beff": "in", "phi": "deg", "x": "in",
    "y0": "in", "xt": "in", "yt": "in", "width_48": "in", "L_left": "in", "L_right": "in",
    "z_left": "in", "z_right": "in", "Av": "in^2", "Fp": "psi", "fp": "psi",
    "Pt": "lbf", "Pb": "lbf", "Pv": "lbf", "Pbr": "lbf", "limit": "lbf",
    "utilPct": "%", "gov": "",
}
INPUT_UNITS = {**CASE_UNITS, "Dsmall": "in", "load": "lbf", "span": "in", "position": "in",
               "interaction": "%", **dict.fromkeys(
                   ("Fy", "Fu", "FyPin", "sx", "sy", "tau", "lx", "ly", "lt"), "psi")}


def _safe_cell(value):
    """Prevent spreadsheet interpretation of user-supplied text as a formula."""
    if isinstance(value, str) and value.lstrip(" \t\r\n\ufeff").startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def results_csv(m, s):
    """Write numeric cells at Python round-trip precision, including a section per pin."""
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, quoting=csv.QUOTE_MINIMAL)
    writer.writerow(["Section", "Field", "Value", "Unit"])

    def row(section, key, value, unit=""):
        writer.writerow([_safe_cell(item) for item in (section, key, value, unit)])

    row("Basis", "Standard", REFERENCE)
    row("Basis", "Scope", SCOPE)
    row("Summary", "Overall status", s["status"])
    row("Summary", "Local checks", s["local_status"])
    row("Summary", "Applied load per hole", s["P"], "lbf")
    for key in ("Dp", "gov", "limit", "utilPct"):
        row("Summary", key, s["critical"][key], CASE_UNITS[key])
    for i, issue in enumerate(s["reasons"], 1):
        row("Review", "Reason " + str(i), issue)
    for key, value in m.items():
        row("Input", key, value, INPUT_UNITS.get(key, ""))
    for side, load in zip(("Left", "Right"), s["reactions"]):
        row("Reactions", side, load, "lbf")
    for i, case in enumerate(s["cases"]):
        label = "Comparison pin" if i else "Actual pin"
        for key, unit in CASE_UNITS.items():
            row(label, key, case.get(key), unit)
        for key, (name, _) in CHECKS.items():
            row(label, name + " utilization", 100 * s["P"] / case[key], "%")
            row(label, name + " status", "PASS" if s["P"] <= case[key] else "FAIL")
    if s["combined"] is not None:
        for key, value in s["combined"].items():
            row("Combined stresses", key, value, "%" if key == "utilPct" else "psi")
    return stream.getvalue()


def _h(value):
    return escape(str(value), quote=True)


def _n(value, places=4):
    if value is None:
        return "—"
    if value != 0 and (abs(value) < 10 ** -places or abs(value) >= 1e9):
        return f"{value:.6g}"
    return f"{value:,.{places}f}".rstrip("0").rstrip(".")


def _pct(value):
    if value is None:
        return "—"
    if value != 100 and round(value, 2) == 100:
        return "&gt;100.00%" if value > 100 else "&lt;100.00%"
    if 0 < value < 0.005:
        return "&lt;0.01%"
    return f"{value:,.2f}%"


def _badge(status):
    tone = {"PASS": "pass", "FAIL": "fail"}.get(status, "review")
    return f'<b class="badge {tone}">{_h(status)}</b>'


def _facts(data):
    return "<dl>" + "".join(f"<dt>{key}</dt><dd>{val}</dd>" for key, val in data) + "</dl>"


def _table(headings, rows, cls=""):
    head = "".join(f"<th>{title}</th>" for title in headings)
    body = "".join("<tr>" + "".join(f"<td>{value}</td>" for value in row) + "</tr>" for row in rows)
    return f'<table class="{cls}"><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>'


def _inputs(m, s):
    g = s["critical"]
    dims = [
        ("Plate thickness", _n(g["t"]) + " in"),
        ("Hole diameter", _n(g["Dh"]) + " in"),
        ("Physical pin", _n(g["Dactual"]) + " in"),
        ("Center to top · R", _n(g["R"]) + " in"),
        ("Center to end · B", _n(g["B"]) + " in"),
        ("Side ligament · b<sub>e</sub>", _n(g["be"]) + " in"),
    ]
    if m["profile"] != "flat":
        dims.append(("Edge radius · r", _n(g["r"]) + " in"))
    if len(s["cases"]) > 1:
        dims.append(("Comparison pin", _n(s["cases"][1]["Dp"]) + " in"))
    loads = [("Method", _h(LOADS[m["load_mode"]])), ("Input force", _n(m["load"]) + " lbf")]
    if m["load_mode"] == "offset":
        loads += [("Support spacing", _n(m["span"]) + " in"), ("Load position", _n(m["position"]) + " in")]
    for name, p in zip(("Left reaction", "Right reaction"), s["reactions"]):
        loads.append((name, _n(p) + " lbf"))
    loads.append(("Load checked", _n(s["P"]) + " lbf"))
    props = [("Plate", _h(m["material"])), ("Plate yield", _n(m["Fy"]) + " psi"),
             ("Plate ultimate", _n(m["Fu"]) + " psi"), ("Pin yield", _n(m["FyPin"]) + " psi"),
             ("Pin yield verified", "Yes" if m["pin_verified"] else "No")]
    return _facts(dims), _facts(loads), _facts(props)


def _capacities(s):
    rows = []
    for key, (name, eq) in CHECKS.items():
        g = min(s["cases"], key=lambda item: item[key])
        ratio = 100 * (s["P"] / g[key])
        rows.append((name, eq, _n(g["Dp"], 6), _n(g[key], 2), _pct(ratio),
                     _badge("PASS" if s["P"] <= g[key] else "FAIL")))
    return _table(("Limit state", "Equation", "Pin Ø (in)", "Limit (lbf)", "Use", "Local"), rows, "limits")


def _member(m, s):
    confirmed = "Confirmed" if m.get("member_confirmed") else "Unconfirmed"
    data = [f'<p>{_h(MEMBERS[m["member"]])} · {confirmed}</p>']
    if m.get("basis"):
        data.append(f'<p class="user">{_h(m["basis"])}</p>')
    v = s["combined"]
    if m["member"] == "stresses":
        rows = [
            ("Member", *[_n(m[k]) for k in ("sx", "sy", "tau")]),
            ("Local", *[_n(m[k]) for k in ("lx", "ly", "lt")]),
        ]
        if v is not None:
            rows.append(("Combined", *[_n(v[k]) for k in ("fx", "fy", "fv")]))
        data.append(_table(("Signed stress (psi)", "σx", "σy", "τxy"), rows))
        if v is not None:
            data.append("<p>Equivalent stress = √(σx² − σx σy + σy² + 3τxy²) = "
                    f'<b>{_n(v["vm"], 2)} psi</b>. Limit = {_n(v["allow"], 2)} psi. '
                    f'Utilization = <b>{_pct(v["utilPct"])}</b> (3-37).</p>')
        val = m.get("interaction")
        data.append(f'<p>Axial and bending interaction (§3-2.4) · {_pct(val) if val is not None else "Awaiting external check"}</p>')
    return "".join(data)


def _worksheet(s):
    data = [
        ("Design pin", "D<sub>p</sub> (in)", "Dp"),
        ("Diameter ratio", "D<sub>p</sub> / D<sub>h</sub>", "ratio"),
        ("Clearance factor", "C<sub>r</sub> = 1 − 0.275√(1 − ratio²), or 1 above 0.90", "Cr"),
        ("Effective width", "min(b<sub>e</sub>, 4t, 0.6 F<sub>u</sub>/F<sub>y</sub> √(D<sub>h</sub> b<sub>e</sub>)) (in)", "beff"),
        ("Top ligament", "a = R − D<sub>h</sub>/2 (in)", "a"),
        ("Shear angle", "φ = 55° × ratio", "phi"),
        ("Plane offset", "x = ½ D<sub>p</sub> sin φ (in)", "x"),
        ("Left edge loss", "z<sub>L</sub> at −x (in)", "z_left"),
        ("Right edge loss", "z<sub>R</sub> at +x (in)", "z_right"),
        ("Shear area", "t [2a + D<sub>p</sub>(1 − cos φ) − z<sub>L</sub> − z<sub>R</sub>] (in²)", "Av"),
        ("Tension", "2 C<sub>r</sub> F<sub>u</sub> b<sub>eff</sub> t / (1.2 N<sub>d</sub>) (lbf)", "Pt"),
        ("Fracture", "C<sub>r</sub> F<sub>u</sub> t [1.13a + 0.92b<sub>e</sub> / (1 + b<sub>e</sub>/D<sub>h</sub>)] / (1.2 N<sub>d</sub>) (lbf)", "Pb"),
        ("Shear", "0.70 F<sub>u</sub> A<sub>v</sub> / (1.2 N<sub>d</sub>) (lbf)", "Pv"),
        ("Bearing limit", "F<sub>p</sub> = 1.25 min(F<sub>y</sub>, F<sub>y,pin</sub>) / N<sub>d</sub> (psi)", "Fp"),
        ("Bearing stress", "P / (D<sub>p</sub> t) (psi)", "fp"),
        ("Bearing load", "F<sub>p</sub> D<sub>p</sub> t (lbf)", "Pbr"),
        ("Local limit", "Lowest of the four loads (lbf)", "limit"),
        ("Local use", "100 × P / local limit", "utilPct"),
    ]
    cases = s["cases"]
    rows = []
    for label, rule, field in data:
        values = [_pct(g[field]) if field == "utilPct" else _n(g[field], 6) for g in cases]
        rows.append((label, rule, *values))
    heads = ["Quantity", "Expression", "Physical pin"]
    if len(cases) > 1:
        heads.append("Comparison")
    return _table(heads, rows, "worksheet")


_STYLE = """
*{box-sizing:border-box}
body{margin:0;background:#edf3f8;color:#18334b;font:15px/1.42 'Segoe UI',Arial,sans-serif;
  font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
article{max-width:960px;margin:20px auto;padding:32px 40px;border-radius:10px;background:white}
header,.between{display:flex;align-items:center;justify-content:space-between;gap:1em}
header{padding-bottom:10px;border-bottom:2px solid #2463aa}
.small,dt{font-size:.91em;color:#466381}
.kicker{font-size:.79em;font-weight:700;letter-spacing:.12em;color:#2463aa;text-transform:uppercase}
button{cursor:pointer;background:#2463aa;color:white;border:0;font:inherit;border-radius:6px;padding:.5em 1em}
h1,h2,p,ul,dl{margin:0}
h1{font-size:1.85em;line-height:1.15;margin:.4em 0 .15em;letter-spacing:-.028em}
h2{font-size:1.12em;margin:1em 0 .35em;break-after:avoid}
p,ul{margin:.4em 0}
ul{padding-left:1.4em}
.user{white-space:pre-wrap}
.metrics,.layout,.pair{display:grid;align-items:start;gap:1.6em;}
.metrics{grid-template-columns:1fr 1fr 1fr 1fr;background:#eef5fa;padding:1.05em;border-radius:7px;
  margin-top:1.1em;gap:1em;border-left:4px solid #2463aa}
.metrics strong{display:block;font-size:1.32em;letter-spacing:-.02em;margin-top:.12em}
.metrics .small{font-size:.84em}
.layout{grid-template-columns:1.65fr 1fr;margin-top:1em;align-items:center}
.pair{grid-template-columns:1fr 1fr}
svg{display:block;width:100%;height:auto}
dl{display:grid;grid-template-columns:1.08fr 1fr;column-gap:1em;row-gap:.16em}
dd{margin:0;text-align:right;font-size:.94em;font-weight:600}
.badge{font-size:.84em!important;border:1px solid currentColor;border-radius:5px;display:inline-block;
  padding:.13em .62em;letter-spacing:.045em;font-weight:700}
.pass{color:#006b5d;background:#e0f4ef}
.fail{color:#ad2438;background:#fff0f2}
.review{color:#8b4c0c;background:#fff5e4}
.between>.badge{font-size:1.08em!important;padding:.3em .9em}
.callout{margin:.85em 0;padding:.45em .9em;border-left:3px solid #a8651e;background:#fff7e9;color:#653d16}
table{width:100%;border-collapse:collapse;font-size:.94em}
th,td{padding:.42em .55em;text-align:right;border-bottom:1px solid #d9e3ea;vertical-align:middle}
th{color:white;background:#193e5e;font-weight:600}
thead{display:table-header-group}
td:first-child,th:first-child,table.worksheet :is(td,th):nth-child(2){text-align:left}
tbody tr:nth-child(even){background:#f3f7fa}
table.worksheet{font-size:.89em}
table.worksheet td:nth-child(2){color:#315578}
table.worksheet tr:nth-last-child(-n+2){background:#e3f1f5;font-weight:600}
footer{margin-top:1.2em;padding-top:.7em;border-top:1px solid #cedde8;color:#45627b;font-size:.87em}
.keep,tr,svg,footer,dl{break-inside:avoid}
@media screen and (max-width:700px) {
 article{padding:1.1em;margin:.6em 0}body{font-size:13px}
 .layout,.pair{grid-template-columns:1fr;gap:.5em}.metrics{grid-template-columns:1fr 1fr}
 .between{align-items:start;flex-wrap:wrap}td,th{padding:.3em}table.worksheet{font-size:.85em}
}
@page{size:auto;margin:14mm 15mm}
@media print{
 *{-webkit-print-color-adjust:exact;print-color-adjust:exact}
 body{background:white;font-size:9.5pt;line-height:1.28}
 article{margin:0;max-width:none;padding:0;border-radius:0}
 article+article{break-before:page}
 button{display:none}
 h1{font-size:17pt}h2{margin:.8em 0 .35em}
 .metrics{padding:.85em 1em;margin-top:.9em}.metrics strong{font-size:1.2em}
 th,td{padding:.37em .45em}table.worksheet td{padding:.4em .5em}
 .layout{margin-top:.8em}
}
"""


def report_html(m, s, project, name):
    """Return one standalone printable document. Only the embedded diagram is raw markup."""
    from lug_visuals import lug_svg

    project = project.get("name", "") if isinstance(project, dict) else project
    title = _h(name or "Untitled calculation")
    g = s["critical"]
    dimensions, loads, material = _inputs(m, s)
    sketch = lug_svg(m, g)
    review = ""
    if s["reasons"]:
        items = "".join(f"<li>{_h(reason)}</li>" for reason in s["reasons"])
        review = f'<aside class="callout"><b>Items for review</b><ul>{items}</ul></aside>'
    note = ""
    if m.get("note"):
        note = f'<h2>Calculation notes</h2><p class="user">{_h(m["note"])}</p>'
    angle = ""
    if m["kind"] == "angle":
        confirmed = "Confirmed" if m.get("side_verified") else "Unconfirmed"
        angle = (f"<p><b>Angle model · {confirmed}.</b> The free-end ligament is used on both sides for "
                 "the local plate check. The inboard shear path requires uninterrupted material.</p>")
    edge = {
        "arc": "For a circular crown, the loss is r − √(r² − x²) on the arc. Beyond the arc, the loss follows the tangent flank.",
        "corners": "Edge loss is zero along the flat. At a corner, use the vertical drop to the arc at the shear plane.",
        "flat": "The straight top edge gives zero loss along both shear planes.",
    }[m["profile"]]
    case_note = ""
    if len(s["cases"]) > 1:
        case_note = (" Each row uses its lower limit across the two diameters. The comparison diameter is a calculation "
                     "assumption only. Confirm fit using the physical pin.")
    mode = {
        "direct": "The specified reaction acts at one hole.",
        "equal": "Each hole carries half of the specified load.",
        "offset": "For span L and load at x from the left, reactions are W(L − x)/L and Wx/L. The larger reaction governs.",
    }[m["load_mode"]]
    local = _badge(s["local_status"])
    assessed = _badge(s["status"])
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>{title} · Lifting Lug Analyzer</title><style>{_STYLE}</style></head>
<body>
<article>
<header><span class="kicker">Lifting Lug Analyzer &nbsp; / &nbsp; Static check</span>
<button type="button" onclick="window.print()">Print / Save PDF</button></header>
<div class="between"><div><h1>{title}</h1>
<div class="small">Project · {_h(project or 'Standalone')} &nbsp; / &nbsp; {KINDS[m['kind']]} · {PROFILES[m['profile']]}</div></div>{assessed}</div>
<div class="metrics">
<div><span class="small">Load per hole</span><strong>{_n(s['P'],2)} lbf</strong></div>
<div><span class="small">Local limit</span><strong>{_n(g['limit'],2)} lbf</strong></div>
<div><span class="small">Local utilization</span><strong>{_pct(g['utilPct'])}</strong></div>
<div><span class="small">Governing local mode</span><strong>{CHECKS[g['gov']][0]}</strong></div>
</div>
{review}
<div class="layout keep"><div>{sketch}</div><div>{dimensions}</div></div>
<div class="pair"><section><h2>Loading</h2>{loads}</section>
<section><h2>Materials</h2>{material}</section></div>
<section class="keep">
<h2>Local strength · Governing D<sub>p</sub> = {_n(g['Dp'],6)} in &nbsp; {local}</h2>
{_capacities(s)}
<p class="small">The local check passes when the load per hole is at or below each limit. Calculations use unrounded values.{case_note}</p>
</section>
<footer>{REFERENCE}<br>{SCOPE}</footer>
</article>
<article>
<header><span class="kicker">Lifting Lug Analyzer &nbsp; / &nbsp; Calculation worksheet</span></header>
<h2>{title}</h2><p class="small">{REFERENCE} · §3-3.3 · Commentary C-3.3.1</p>
<p>{mode} Design factors are included in the allowable loads.</p>
{_worksheet(s)}
<p class="small">{edge}</p>
{angle}
<h2>Combined stresses · §3-3.3.2</h2>{_member(m,s)}
{note}
<footer>Check the loads, geometry and material properties against the design records. Independent engineering review is required before use. This report does not establish a rated lift.</footer>
</article></body></html>"""
