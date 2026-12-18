"""Free bodies and response curves for the independent-beam method.

Coordinates and force labels use the common transverse frame datum. Diagram
compression only affects graphics. The solver, extrema and CSV keep all rows.
"""

from __future__ import annotations

from html import escape

from frame_visuals import BLUE, COLORS, GREEN, MUTED, NAVY, RED, num

QUANTITIES = {
    "M": ("Bending moment", "lbf·in"),
    "V": ("Shear force", "lbf"),
    "v": ("Deflection, downward positive", "in"),
    "stress": ("Bending stress magnitude", "psi"),
    "stress_top": ("Top fibre stress", "psi"),
    "stress_bottom": ("Bottom fibre stress", "psi"),
    "shear": ("Average shear stress", "psi"),
}


def short(x, places=3):
    if x is None:
        return "—"
    return f"{x:.4g}" if abs(x) >= 1e6 else num(x, places)


def _svg(w, h, title):
    return [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" '
        f'font-family="Arial, sans-serif" role="img" aria-label="{escape(str(title))}">',
        f'<rect x="0" y="0" width="{w}" height="{h}" rx="10" fill="#f6f9fc"/>',
    ]


def _text(x, y, text, size=13, color=MUTED, align="middle", bold=False):
    weight = ' font-weight="bold"' if bold else ""
    return (
        f'<text x="{x:.3f}" y="{y:.3f}" fill="{color}" font-size="{size}" '
        f'text-anchor="{align}"{weight}>{escape(str(text))}</text>'
    )


def _line(x, y, x1, y1, col, width=1, dashed=False):
    dash = ' stroke-dasharray="5 4"' if dashed else ""
    return (
        f'<path d="M{x:.3f},{y:.3f}L{x1:.3f},{y1:.3f}" stroke="{col}" ' f'stroke-width="{width}"{dash}/>'
    )


def _arrow(x, y, dy, color):
    tip = y + dy
    base = tip - (8 if dy > 0 else -8)
    return (
        _line(x, y, x, base, color, 2)
        + f'<path d="M{x-4:.3f},{base:.3f}h8L{x:.3f},{tip:.3f}Z" fill="{color}"/>'
    )


def fbd(title, x0, x1, applied, supports):
    """Applied = [(x0, x1, force_down)], supports = [(x, reaction_up)].

    Uniform forces are displayed as equivalent resultants for equilibrium.
    Densely packed labels defer to the forces table.
    """
    input_x = [v for a, b, _ in applied for v in (a, b)]
    xx = [x0, x1] + [x for x, _ in supports] + input_x
    start, end = min(xx), max(xx)
    span = end - start if end > start else 1.0
    px = lambda x: 75 + 930 * (x - start) / span
    out = _svg(1080, 280, title)
    out.append(_text(22, 26, str(title)[:75], 18, NAVY, "start", True))
    out.append(_text(1058, 25, "Force in lbf    /    x in inches", 15, MUTED, "end"))
    out.append(_line(px(x0), 137, px(x1), 137, NAVY, 6))
    if start < x0:
        out.append(_line(px(start), 137, px(x0), 137, MUTED, 2, True))
    if end > x1:
        out.append(_line(px(x1), 137, px(end), 137, MUTED, 2, True))
    for x, _ in supports:
        out.append(_line(px(x), 43, px(x), 208, GREEN, 1.4, True))

    # Assign numeric labels to two tiers to keep adjacent seats legible.
    taken = [-1e6, -1e6]
    dense = False
    for a, b, p in sorted(applied, key=lambda t: t[0] + t[1]):
        x = (a + b) / 2
        z = px(x)
        col = BLUE if b != a else RED
        if p != 0:
            out.append(_arrow(z, 94 if p > 0 else 132, 38 if p > 0 else -38, col))
        else:
            out.append(f'<circle cx="{z:.3f}" cy="133" r="3" fill="{MUTED}"/>')
        if b != a:
            out.append(_line(px(a), 93, px(b), 93, col, 1.7))
        label = short(abs(p), 2)
        coord = "x " + short(x, 4)
        w = max(len(label), len(coord)) * 4.4 + 5
        for level in (0, 1):
            if z - w >= taken[level]:
                taken[level] = z + w
                y = 75 - 33 * level
                out.append(_text(z, y, label, 15, col, bold=True))
                out.append(_text(z, y + 14, coord, 14))
                if level:
                    out.append(_line(z, y + 16, z, 92, col, 1, True))
                break
        else:
            dense = True

    for i, (x, r) in enumerate(sorted(supports)):
        z = px(x)
        out.append(f'<path d="M{z:.3f},141l-8,12h16Z" fill="{GREEN}"/>')
        if r is None or r != 0:
            positive = r is None or r > 0
            out.append(_arrow(z, 185 if positive else 155, -30 if positive else 30, GREEN))
        align = (
            ("end" if i == 0 else "start")
            if len(supports) == 2 and abs(px(supports[0][0]) - px(supports[1][0])) < 146
            else "middle"
        )
        out.append(_text(z, 206, "R" if r is None else "R " + short(r, 3), 16, GREEN, align, True))
        out.append(_text(z, 224, "x " + short(x, 5), 15, MUTED, align))
    out.append(_text(23, 261, "Point load", 15, RED, "start", True))
    out.append(_text(124, 261, "Uniform load resultant", 15, BLUE, "start", True))
    out.append(_text(312, 261, "Reaction (+ up)", 15, GREEN, "start", True))
    note = (
        "Closely spaced loads share a position on the drawing. See the table."
        if dense
        else "Arrows indicate direction. Positions use the common frame datum."
    )
    out.append(_text(1058, 261, note, 15, MUTED, "end"))
    out.append("</svg>")
    return "".join(out)


def _sampled(rows, q, width):
    """Keep first, last and vertical extremes of every occupied pixel column."""
    if len(rows) <= 4 * width:
        return rows
    start = rows[0]["x"]
    span = rows[-1]["x"] - start
    if span <= 0:
        return rows
    buckets = {}
    for i, row in enumerate(rows):
        col = int((row["x"] - start) * width / span)
        ends = buckets.setdefault(col, [i, i, i, i])
        ends[3] = i
        if row[q] < rows[ends[1]][q]:
            ends[1] = i
        if row[q] > rows[ends[2]][q]:
            ends[2] = i
    return [rows[i] for ends in buckets.values() for i in sorted(set(ends))]


def spark(rows, q, peak):
    """Self-contained vector curve for printing (no network or JS)."""
    title, unit = QUANTITIES[q]
    p = _sampled(rows, q, 700)
    x0, x1 = p[0]["x"], p[-1]["x"]
    y0 = min(0.0, min(t[q] for t in p), peak[q])
    y1 = max(0.0, max(t[q] for t in p), peak[q])
    if y1 == y0:
        y1, y0 = 1.0, -1.0
    x = lambda t: 111 + 525 * (t - x0) / (x1 - x0)
    y = lambda t: 203 - 129 * (t - y0) / (y1 - y0)
    out = _svg(680, 261, title)
    out.append(_text(22, 28, title + " (" + unit + ")", 21, NAVY, "start", True))
    out.append(
        _text(22, 53, f'Peak   {short(peak[q], 6)}   at x = {short(peak["x"], 5)} in', 19, BLUE, "start")
    )
    for v in [y0, y1]:
        out.append(_line(x(x0), y(v), x(x1), y(v), "#dbe5ec"))
        out.append(_text(104, y(v) + 5, short(v, 5 if q == "v" else 2), 18, MUTED, "end"))
    for k in range(5):
        t = x0 + (x1 - x0) * k / 4
        out.append(_line(x(t), y(y0), x(t), y(y1), "#dbe5ec"))
        out.append(_text(x(t), 228, short(t, 3), 18))
    out.append(_text(362, 250, "x (in)", 17))
    out.append(_line(x(x0), y(0), x(x1), y(0), "#acbecf", 1.4))
    path = "M" + "L".join(f"{x(t['x']):.3f},{y(t[q]):.3f}" for t in p)
    out.append(f'<path d="{path}" stroke="{BLUE}" stroke-width="2.5" fill="none"/>')
    out.append(f'<circle cx="{x(peak["x"]):.3f}" cy="{y(peak[q]):.3f}" r="4" fill="{RED}"/></svg>')
    return "".join(out)


def chart(beams, q):
    """Interactive overlay for one station, with a peak per analysis."""
    import plotly.graph_objects as go

    title, unit = QUANTITIES[q]
    fig = go.Figure()
    for j, (label, result) in enumerate(beams):
        rows = result["rows"]
        color = COLORS[j % len(COLORS)]
        peak = result["peaks"].get(q) or max(rows, key=lambda row: abs(row[q]))
        rr = _sampled(rows, q, 3200)
        fig.add_trace(
            go.Scatter(
                x=[r["x"] for r in rr],
                y=[r[q] for r in rr],
                name=escape(label),
                mode="lines",
                line=dict(color=color, width=2, simplify=False),
                customdata=[[r["side"], r["I"], r["A"]] for r in rr],
                hovertemplate=(
                    "x = %{x:.8g} in (%{customdata[0]})<br>"
                    + title
                    + " = %{y:.8g} "
                    + unit
                    + "<br>I = %{customdata[1]:.7g} in⁴<br>A = %{customdata[2]:.7g} in²"
                    "<extra>%{fullData.name}</extra>"
                ),
            )
        )
        fig.add_annotation(
            x=peak["x"],
            y=peak[q],
            text=short(peak[q], 6 if q == "v" else 2),
            font=dict(color=color, size=12),
            bgcolor="white",
            showarrow=True,
            ax=0,
            ay=-27 if peak[q] >= 0 else 27,
            arrowhead=0,
        )
    fig.update_layout(
        template="plotly_white",
        height=420,
        margin=dict(l=44, r=22, t=32, b=48),
        xaxis_title="x from common frame datum (in)",
        yaxis_title=f"{title} ({unit})",
        legend=dict(orientation="h", y=1.12),
        hovermode="closest",
        font=dict(family="Arial", color=NAVY),
        xaxis=dict(gridcolor="#edf1f5"),
        yaxis=dict(zeroline=True, zerolinecolor="#aebdcb", gridcolor="#edf1f5"),
    )
    return fig
