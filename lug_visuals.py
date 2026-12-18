"""Dimensioned local elevation. Only the vicinity of the pin is drawn."""

from __future__ import annotations

import math
from html import escape

NAVY = "#18334b"
BLUE = "#2463aa"
DIM = "#496981"
MUTED = "#8298ac"
TEAL = "#0a766d"
ORANGE = "#b45a11"


def _illustration(angle, profile):
    """Symbolic drafting guide only. These coordinates never enter the user model."""
    R, B, bore, pin = 2.7, 3.1, 2., 1.5
    if angle:
        R, B, pin = 2.35, 2.75, 1.72
    r = R if profile == "arc" else 1.35 if profile == "corners" else 0.
    xt = R * R / B if profile == "arc" else 0.
    phi = math.radians(55 * pin / bore)
    x = pin / 2 * math.sin(phi)
    z = r - math.sqrt(r*r - x*x) if profile == "arc" else 0.
    return dict(R=R, B=B, Dh=bore, Dp=pin, Dactual=pin, be=B-bore/2, a=R-bore/2,
                x=x, y0=(bore-pin)/2 + pin/2*math.cos(phi), xt=xt, r=r,
                z_left=z, z_right=z)


def _number(v):
    """Fit dimension labels without turning a small positive clearance into zero."""
    regular = f"{v:.6g}"
    return regular if len(regular) <= 9 else f"{v:.3g}"


def lug_svg(m, g=None, *, dimensions=True, planes=True):
    """Draw the supplied geometry with a shared horizontal and vertical scale.

    Coordinates are measured from the hole center, with +y toward the top edge.
    The lower and inboard cuts are schematic breaks, not free edges.
    """
    angle = m["kind"] == "angle"
    profile = m["profile"]
    guide = g is None
    if guide:
        g = _illustration(angle, profile)
    B, R, r = g["B"], g["R"], g["r"]
    bore, pin, design = g["Dh"], g["Dactual"], g["Dp"]
    smaller = design < pin
    cx = 398. if angle else 430.
    sc = min((cx - 198) / B, 265 / (R + bore/2))
    top = 99 + (265 - sc*(R + bore/2)) / 2
    cy = top + R*sc
    left, right = cx - B*sc, (659 if angle else cx + B*sc)
    bottom = 391
    h, p, d = sc*bore/2, sc*pin/2, sc*design/2
    seat = cy - h
    curve = r*sc
    title = "Angle end" if angle else "Lug plate"
    alt = title + (" dimension guide" if guide else " with an upward pin reaction")
    doc = [
        f'<svg xmlns="http://www.w3.org/2000/svg" role="img" aria-label="{alt}" '
        'width="860" height="510" viewBox="0 0 860 510" '
        'font-family="Arial, Helvetica, sans-serif" font-size="18">',
        f'<title>{alt}</title>',
        '<rect x=".5" y=".5" width="859" height="509" rx="14" fill="#f8fafc" stroke="#e1eaf2"/>',
    ]
    add = doc.append

    def path(points, color=DIM, width=1.35, fill="none", dash=""):
        dashed = f' stroke-dasharray="{dash}"' if dash else ""
        add(f'<path d="{points}" stroke="{color}" stroke-width="{width}" '
            f'fill="{fill}" stroke-linecap="round" stroke-linejoin="round"{dashed}/>')

    def line(x, y, xx, yy, *args, **kwargs):
        path(f"M{x:.4f},{y:.4f}L{xx:.4f},{yy:.4f}", *args, **kwargs)

    def tip(x, y, vx, vy, color=DIM, size=8.0):
        # Apex at (x,y), with the arrow pointing in direction (vx,vy).
        norm = math.hypot(vx, vy)
        if not norm:
            return
        a, b = size*vx/norm, size*vy/norm
        path(f"M{x:.4f},{y:.4f}l{-a+b*.36:.4f},{-b-a*.36:.4f}"
             f"l{-b*.72:.4f},{a*.72:.4f}Z", "none", 0, color)

    def text(x, y, label, color=NAVY, anchor="start", size=19, weight=600):
        add(f'<text x="{x:.3f}" y="{y:.3f}" text-anchor="{anchor}" '
            f'font-size="{size}" fill="{color}" font-weight="{weight}">{label}</text>')

    def label(key):
        letters = {"Dh": "D_h", "Dp": "D_p", "be": "b_e"}.get(key, key)
        symbol = letters[0]
        if "_" in letters:
            symbol += (f'<tspan dy="4" font-size="13">{letters[-1]}</tspan>'
                       '<tspan dy="-4">&#8202;</tspan>')
        if not guide:
            symbol += " = " + escape(_number(g[key]))
        return symbol

    def leader(x, y, end, row, content, color=NAVY):
        # The callout text sits outside the material silhouette.
        sign = 1 if end > x else -1
        knee = x + sign * min(abs(x-end)*.65, max(26., abs(y-row)*1.18))
        path(f"M{x:.3f},{y:.3f}L{knee:.3f},{row:.3f}H{end}", color, 1.35)
        tip(x, y, x-knee, y-row, color)
        text(end+sign*9, row+5, content, color, "start" if sign > 0 else "end")

    def vertical_dim(x, y1, y2, key, right_side):
        side = 1 if right_side else -1
        extension = 16 if y2-y1 < 27 else 0
        sign = -1 if extension else 1
        line(x, y1-extension, x, y2+extension)
        tip(x, y1, 0, -sign)
        tip(x, y2, 0, sign)
        text(x+side*12, (y1+y2)/2+6, label(key), anchor="start" if right_side else "end")

    text(24, 33, "ANGLE END" if angle else "LUG PLATE", DIM, size=14, weight=700)
    if dimensions:
        text(836, 33, "DIMENSION GUIDE" if guide else "DIMENSIONS IN INCHES", DIM, "end", 14)
        line(163, top, 698, top, MUTED, .95)

    # Exact local edge contour, stopping at conventional drafting break lines.
    contour = f"M{left:.4f},{bottom}V{cy:.4f}"
    if profile == "arc":
        xt = g["xt"]*sc
        yy = top + curve - math.sqrt(max(0., curve*curve-xt*xt))
        contour += (f"L{cx-xt:.4f},{yy:.4f}A{curve:.4f},{curve:.4f} 0 0 1 "
                    f"{cx+xt:.4f},{yy:.4f}L{right:.4f},{cy:.4f}")
    elif profile == "corners":
        contour += (f"V{top+curve:.4f}A{curve:.4f},{curve:.4f} 0 0 1 "
                    f"{left+curve:.4f},{top:.4f}")
        if angle:
            contour += f"H{right:.4f}"
        else:
            contour += (f"H{right-curve:.4f}A{curve:.4f},{curve:.4f} 0 0 1 "
                        f"{right:.4f},{top+curve:.4f}")
    else:
        contour += f"V{top:.4f}H{right:.4f}"
    if angle:
        yc = top + (bottom-top)*.48
        contour += f"V{yc-11:.3f}l-6,5 12,10 -6,5"
    contour += f"V{bottom}"
    span = right-left
    if span > 65:
        contour += f"H{left+span*.5+13:.3f}l-6,-6 -12,12 -6,-6"
    contour += f"H{left:.4f}Z"
    path(contour, BLUE, 2.2, "#e2eef9")
    add(f'<circle cx="{cx}" cy="{cy:.4f}" r="{h:.4f}" fill="white" stroke="{NAVY}" stroke-width="2.5"/>')
    add(f'<circle cx="{cx}" cy="{seat+p:.4f}" r="{p:.4f}" fill="#b8e5dd" '
        f'stroke="{TEAL}" stroke-width="2.2"/>')
    if smaller:
        add(f'<circle cx="{cx}" cy="{seat+d:.4f}" r="{d:.4f}" fill="#d6f1eb" '
            f'stroke="{NAVY}" stroke-width="1.55" stroke-dasharray="5 4"/>')
    line(cx, top-14, cx, bottom+9, MUTED, 1, dash="15 5 3 5")
    line(left-12, cy, right+12, cy, MUTED, 1, dash="15 5 3 5")
    if planes:
        for i, z in [(-1, g["z_left"]), (1, g["z_right"])]:
            xx = cx + i*g["x"]*sc
            line(xx, top + z*sc, xx, cy - g["y0"]*sc, ORANGE, 2.9, dash="6 5")

    # Load direction and physical pin center.
    line(cx, seat+p, cx, 39, TEAL, 3.4)
    tip(cx, 28, 0, -1, TEAL, 18)
    add(f'<circle cx="{cx}" cy="{seat+p:.4f}" r="3.8" fill="{TEAL}"/>')
    text(cx+15, 50, "P", TEAL, size=22, weight=700)

    if dimensions:
        line(693, cy, right+6, cy, MUTED, 1)
        line(163, seat, cx-4, seat, MUTED, 1)
        vertical_dim(170, top, seat, "a", False)
        vertical_dim(690, top, cy, "R", True)
        if profile == "arc":
            xrad = g["xt"]*sc*.72
            yrad = top+curve-math.sqrt(max(0., curve*curve-xrad*xrad))
            leader(cx-xrad, yrad, 172, top-32, label("r"), BLUE)
        elif profile == "corners":
            k = curve*(1-2**-.5)
            leader(left+k, top+k, 172, top-32, label("r"), BLUE)
        # Separate callouts make the fitted pin and the smaller design size distinct.
        leader(cx-h*.707107, cy+h*.707107, 162, 373, label("Dh"))
        leader(cx+d*.707107, seat+d*1.707107, 698, 373, label("Dp"), NAVY if smaller else TEAL)
        x2 = cx if angle else cx-h
        yy = 434
        line(left, bottom+5, left, yy+6, MUTED, 1)
        line(x2, cy+7 if not angle else bottom+7, x2, yy+6, MUTED, 1)
        extension = 16 if x2-left < 30 else 0
        sign = -1 if extension else 1
        line(left-extension, yy, x2+extension, yy)
        tip(left, yy, -sign, 0)
        tip(x2, yy, sign, 0)
        text((left+x2)/2, yy+25, label("B" if angle else "be"), anchor="middle")

    # Align legend to the lower-right corner, out of the dimension strings.
    entries = []
    if smaller:
        entries.append((TEAL, "", "Physical pin" + (" Ø "+_number(pin) if dimensions else "")))
        entries.append((NAVY, "5 4", "Comparison pin"))
    if planes:
        entries.append((ORANGE, "6 5", "Shear planes"))
    for i, (color, dash, desc) in enumerate(entries):
        yy = 470-24*(len(entries)-1-i)
        line(594, yy, 624, yy, color, 2.8, dash=dash)
        text(633, yy+5, desc, color, "start", 16, 600)
    add("</svg>")
    return "".join(doc)
