"""Editable isolated-beam inputs. No defaults are added to detailed-only designs."""

import math
import re
from simple_torsion import default_torsion, validate_torsion

METHODS = ["Detailed Frame Analysis", "Simplified Beam Analysis"]
STATIONS = ["Loading share", "Two stations by CG", "Specified shares"]
SOURCES = [
    "Enter frame weight",
    "From geometry",
    "From beam loads",
    "Included in package",
    "Included in seat forces",
]
DISTRIBUTIONS = ["Equal seats", "Relative shares", "Direct forces"]
ROLES = ["Review", "Additional", "Frame weight", "Already counted"]
PINS = ["Design pins", "Enter lift lines", "Unverified"]


def suggest(m, c):
    if c.get("lower") not in (None, "Auto", "None"):
        return c["lower"]
    if c.get("lower") == "None":
        return None
    x, y = c.get("x"), c.get("y")
    options = [
        b
        for b in m["beams"]
        if None not in (x, y, b["x"], b["length"], b["y"])
        and b["x"] <= x <= b["x"] + b["length"]
        and b["y"] <= y
    ]
    return max(options, key=lambda b: b["y"])["id"] if options else None


def seat(beam=None, x=None):
    return dict(beam=beam, x=x, share=1.0, force=None, offset=None, radius=None, active=True)


def beam_config(b, selected):
    x = b["x"]
    end = x + b["length"] if None not in (x, b["length"]) else None
    return dict(selected=selected, a=x, b=end, holes=[], torsion=default_torsion())


def new_config(m):
    s = dict(
        stations=STATIONS[0],
        coordinates=[],
        cg=None,
        water=0.0,
        water_cg=None,
        include_water=False,
        weight_source=SOURCES[1 if m["loading"]["self_weight"] else 0],
        frame_weight=None,
        distribution=(
            DISTRIBUTIONS[1] if any(c.get("share", 1) != 1 for c in m["coils"]) else DISTRIBUTIONS[0]
        ),
        pins=PINS[0 if m["pins"] else 2],
        left_pin=None,
        right_pin=None,
        factor_y=3.0,
        bending=None,
        shear=9093.0,
        deflection=None,
        free=False,
        refine=False,
        beams={},
        seats={},
        extra={},
    )
    sync(m, s)
    return s


def sync(m, s):
    """Track object edits by stable IDs without reassigning deleted seats or supports."""
    for group, target in [("coils", "seats"), ("beams", "beams"), ("loads", "extra")]:
        live = {obj["id"] for obj in m[group]}
        for ident in list(s[target]):
            if ident not in live and not (target == "seats" and re.fullmatch(r"M[1-9]\d*", ident)):
                del s[target][ident]
    for row in s["seats"].values():
        if row["beam"] and not any(b["id"] == row["beam"] for b in m["beams"]):
            row["beam"] = None
    for c in m["coils"]:
        if c["id"] not in s["seats"]:
            s["seats"][c["id"]] = seat(suggest(m, c))
    assigned = {v["beam"] for v in s["seats"].values()}
    for b in m["beams"]:
        if b["id"] not in s["beams"]:
            s["beams"][b["id"]] = beam_config(b, b["id"] in assigned or len(m["beams"]) == 1)
    for q in m["loads"]:
        s["extra"].setdefault(q["id"], dict(role=ROLES[0], offset=None))
    while len(s["coordinates"]) < m["loading"]["frames"]:
        s["coordinates"].append(dict(X=None, share=None))


def validate_config(m):
    """Check imported keys/types before they become widgets. Allow incomplete drafts."""
    a = m["analysis"]
    if a.get("method", "detailed") not in ("detailed", "simplified"):
        raise ValueError("Unknown analysis method.")
    if "simple" not in a and a.get("method") != "simplified":
        return
    s = a.get("simple")

    def require(condition):
        if not condition:
            raise ValueError("Invalid simplified beam settings or a missing design reference.")

    def row(r, numbers="", flags="", other=""):
        require(isinstance(r, dict) and set(r) == set((numbers + " " + flags + " " + other).split()))
        for k in numbers.split():
            v = r[k]
            require(v is None or (type(v) in (float, int) and math.isfinite(v) and abs(v) <= 1.0e14))
        for k in flags.split():
            require(type(r[k]) is bool)

    row(
        s,
        "cg water water_cg frame_weight left_pin right_pin factor_y bending shear deflection",
        "include_water free refine",
        "stations coordinates weight_source distribution pins beams seats extra",
    )
    for k, options in [
        ("stations", STATIONS),
        ("weight_source", SOURCES),
        ("distribution", DISTRIBUTIONS),
        ("pins", PINS),
    ]:
        require(s[k] in options)
    require(
        isinstance(s["coordinates"], list) and m["loading"]["frames"] <= len(s["coordinates"]) <= 100
    )
    for q in s["coordinates"]:
        row(q, "X share")
        require(q["share"] is None or 0 <= q["share"] <= 1)
    for k in ("water", "frame_weight"):
        require(s[k] is None or s[k] >= 0)
    for k in ("factor_y", "bending", "shear", "deflection"):
        require(s[k] is None or s[k] >= 0.000001)
    if s["weight_source"] in SOURCES[3:]:
        require((s["weight_source"] == SOURCES[4]) == (s["distribution"] == DISTRIBUTIONS[2]))
    for k, group in [("beams", "beams"), ("extra", "loads"), ("seats", "coils")]:
        expected = {obj["id"] for obj in m[group]}
        require(isinstance(s[k], dict) and expected <= s[k].keys())
        for ident in s[k].keys() - expected:
            require(k == "seats" and re.fullmatch(r"M[1-9]\d{0,5}", ident))
    require(len(s["seats"]) <= 600)
    for b in s["beams"].values():
        row(b, "a b", "selected", "holes torsion")
        require(isinstance(b["holes"], list) and len(b["holes"]) <= 300)
        for h in b["holes"]:
            row(h, "x y z t diameter")
            require(all(h[k] is None or h[k] >= 0.000001 for k in ("t", "diameter")))
        validate_torsion(b["torsion"])
    for q in s["seats"].values():
        row(q, "x share force offset radius", "active", "beam")
        require(all(q[k] is None or q[k] >= 0 for k in ("share", "force", "radius")))
        require(q["beam"] is None or isinstance(q["beam"], str) and q["beam"] in s["beams"])
    for q in s["extra"].values():
        row(q, "offset", other="role")
        require(q["role"] in ROLES)
