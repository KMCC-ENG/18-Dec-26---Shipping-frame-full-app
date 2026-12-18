"""Local static pin-hole checks. No UI, storage, or third-party imports.

ASME BTH-1–2020 §§3-3.3.1, 3-3.3.2, 3-3.3.4; Class 0, Category B.
Units throughout are in, lbf and psi. One design represents one hole type.
"""
from __future__ import annotations

import json
import math
from decimal import Decimal
from typing import Any

ND = 3.0
SCHEMA = "lifting-lug-analyzer/design/1"
CHECKS = {"Pt": "Net-section tension", "Pb": "Single-plane fracture",
          "Pv": "Double-plane shear", "Pbr": "Pin bearing"}
STRESSES = ("sx", "sy", "tau", "lx", "ly", "lt")
CHOICES = {"kind": ("plate", "angle"), "profile": ("flat", "corners", "arc"),
           "material": ("CSA 44W", "Custom"), "load_mode": ("direct", "equal", "offset"),
           "member": ("unknown", "negligible", "stresses")}
NUMBERS = ("Dh", "Dactual", "Dsmall", "t", "R", "be", "B", "r", "Fy", "Fu", "FyPin",
           "load", "span", "position", "interaction", *STRESSES)
FLAGS = ("pin_verified", "side_verified", "member_confirmed")
TEXTS = ("basis", "note")
DIMENSIONS = ("Dh", "Dactual", "Dsmall", "t", "R", "be", "B", "r", "span")


def new_model() -> dict:
    return {**dict.fromkeys(NUMBERS), **dict.fromkeys(FLAGS, False),
            **dict.fromkeys(TEXTS, ""), **{k: v[0] for k, v in CHOICES.items()},
            "Fy": 44000., "Fu": 64000.}


def validate_model(data: dict) -> dict:
    """Check a draft's types and schema. Incomplete drafts can be saved."""
    if not isinstance(data, dict) or set(data) != set(new_model()):
        raise ValueError("The lug design contains missing or unexpected fields.")
    m = dict(data)
    for key in NUMBERS:
        v = m[key]
        if v is not None:
            if type(v) not in (int, float) or abs(v) > 1.e12 or not math.isfinite(v):
                raise ValueError(f"Invalid number for {key}.")
            m[key] = float(v)
    for key in FLAGS:
        if type(m[key]) is not bool:
            raise ValueError(f"Invalid confirmation for {key}.")
    for key, options in CHOICES.items():
        if m[key] not in options:
            raise ValueError(f"Unknown option for {key}.")
    for key in TEXTS:
        v = m[key]
        if not isinstance(v, str) or len(v) > 1200 or any(
                not (c.isprintable() or c in '\r\n\t') for c in v):
            raise ValueError("Use up to 1,200 printable characters per note.")
    if m["kind"] == "angle" and m["profile"] == "arc":
        raise ValueError("Choose a flat edge or rounded corners for an angle.")
    if m["material"] == "CSA 44W" and (m["Fy"], m["Fu"]) != (44000, 64000):
        raise ValueError("The CSA 44W preset has changed. Use Custom for other strengths.")
    return m


def dump_design(m: dict) -> str:
    return json.dumps(dict(schema=SCHEMA, inputs=validate_model(m)), allow_nan=False,
                      sort_keys=True, ensure_ascii=False, indent=2)


def load_design(raw: bytes) -> dict:
    def unique(pairs):
        d = dict(pairs)
        if len(d) != len(pairs):
            raise ValueError("Duplicate fields in the design file.")
        return d
    if not raw or len(raw) > 250_000:
        raise ValueError("Choose a nonempty lug design file smaller than 250 KB.")
    try:
        doc = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique)
    except (UnicodeError, json.JSONDecodeError, RecursionError, OverflowError) as exc:
        raise ValueError("The design file is unreadable.") from exc
    if not isinstance(doc, dict) or set(doc) != {"schema", "inputs"} or doc["schema"] != SCHEMA:
        raise ValueError("Choose a single lug design JSON. Open project files from Projects.")
    return validate_model(doc["inputs"])


def _required(m, key, label):
    v = m[key]
    if v is None:
        raise ValueError(f"Enter {label}.")
    if v <= 0:
        raise ValueError(f"{label.capitalize()} must be positive.")
    if key in DIMENSIONS and not 1e-6 <= v <= 1e6:
        raise ValueError(f"Check the units and magnitude of {label}.")
    return v


def reactions(m: dict):
    """Direct reaction, equal split, or static reactions to a single resultant."""
    mode = m["load_mode"]
    load = _required(m, "load", "the load per hole" if mode == "direct" else "the load on this frame")
    if mode == "direct":
        return load, []
    if mode == "equal":
        return load / 2, [load / 2, load / 2]
    span = _required(m, "span", "the distance between pins")
    x = m["position"]
    if x is None or not 0 < x < span:
        raise ValueError("Place the load resultant strictly between the two pins.")
    left, right = load * ((span - x) / span), load * (x / span)
    return max(left, right), [left, right]


def _arc(R, B, r, h):
    # Line from (B,0) tangent to y = R-r + sqrt(r²-x²).
    c = R - r
    D2 = B*B + c*c
    if D2 < r*r - 1.e-12 * D2 or (c > 0 and r > B):
        raise ValueError("This radius cannot join the side at the hole centerline. Check R, width and radius.")
    k = math.sqrt(max(0., D2-r*r))
    xt = (r*r*B + r*c*k)/D2
    yt = c + (-r*r*c + r*B*k)/D2
    if not 0 < xt <= B + 1.e-10*B or yt < -1.e-9 * R:
        raise ValueError("The circular crown does not fit the side geometry.")
    xt, yt = min(B, xt), max(0., yt)
    # Check the closest point on the tangent segment, as well as the crown.
    length2 = (B-xt)**2 + yt**2
    f = min(1., B*(B-xt)/length2) if length2 else 0.
    if min(R, math.hypot(B-f*(B-xt), f*yt)) <= h:
        raise ValueError("The hole cuts the tapered side. Increase the available material.")
    return xt, yt


def geometry(m: dict, pin=None) -> dict:
    """Validate the geometry and resolve shear planes against the actual edge."""
    H = _required(m, "Dh", "the hole diameter")
    t = _required(m, "t", "the plate or leg thickness")
    R = _required(m, "R", "the distance from the hole center to the loaded edge")
    actual = _required(m, "Dactual", "the physical pin diameter")
    d = actual if pin is None else pin
    if actual > H:
        raise ValueError("The physical pin is larger than the hole. A comparison diameter cannot correct the fit.")
    if not 1.e-6 <= d <= actual:
        raise ValueError("Enter a positive comparison diameter no larger than the physical pin.")
    h = H/2
    a = R-h
    angle = m["kind"] == "angle"
    B = _required(m, "B", "the center-to-end distance") if angle else h+_required(m, "be", "the side ligament")
    b = B-h if angle else m["be"]
    if a <= 0 or b <= 0:
        raise ValueError("The hole must leave positive material above it and to each side.")
    ratio = d/H
    phi = 55*ratio
    x = d/2*math.sin(math.radians(phi))
    y0 = h - d*math.sin(math.radians(phi)/2)**2
    profile = m["profile"]
    r = _required(m, "r", "the outer radius") if profile != "flat" else 0.
    xt, yt = B, R
    z = 0.
    if profile == "arc":
        if angle:
            raise ValueError("Use the actual end corner for an integrated hole.")
        xt, yt = _arc(R, B, r, h)
        if x > xt:
            z = R - yt*(B-x)/(B-xt)
        else:
            z = x*x/(r+math.sqrt(max(0.,r*r-x*x)))
    if profile == "corners":
        if r > min(B, R):
            raise ValueError("The corner radius must fit the top and side without crossing the hole centerline.")
        dx = max(0., x-(B-r))
        z = dx*dx/(r+math.sqrt(max(0., r*r-dx*dx)))
    zr = 0. if angle else z
    ll, lr = R-y0-z, R-y0-zr
    if min(ll,lr) <= 0:
        raise ValueError("The selected edge cuts through a shear plane.")
    return dict(Dh=H, t=t, R=R, a=a, be=b, B=B, r=r, Dp=d, Dactual=actual, ratio=ratio,
                phi=phi, x=x, y0=y0, xt=xt, yt=yt, z_left=z, z_right=zr,
                L_left=ll, L_right=lr, Av=(ll+lr)*t)


def _case(m, g, P):
    Fy, Fu, Fyp = m["Fy"], m["Fu"], m["FyPin"]
    H, d, t, b = g["Dh"], g["Dp"], g["t"], g["be"]
    # Use decimal comparison so an input such as 1.08/1.2 stays exactly on 0.90.
    tight = Decimal(str(d))*10 > Decimal(str(H))*9
    C = 1. if tight else 1-.275*math.sqrt(max(0.,1-g["ratio"]**2))
    w = .60*(Fu/Fy)*math.sqrt(b*H)
    eff = min(b, 4*t, w)
    k = Fu/(1.20*ND)
    Fp = 1.25*min(Fy, Fyp)/ND
    caps = dict(Pt=C*k*2*t*eff, Pb=C*k*t*(1.13*g["a"]+.92*b/(1+b/H)),
                Pv=.70*k*g["Av"], Pbr=Fp*d*t)
    if any(not math.isfinite(v) or v<=0 for v in caps.values()):
        raise ValueError("Check dimensions and strengths. An allowable load is invalid.")
    gov = min(caps, key=caps.get)
    return dict(**g, **caps, Cr=C, beff=eff, width_48=w, Fp=Fp, fp=P/(d*t),
                limit=caps[gov], gov=gov, utilPct=100*(P/caps[gov]))


def calculate(model: dict) -> dict[str, Any]:
    """A failure takes priority over an incomplete engineering assessment."""
    m = validate_model(model)
    gs = [geometry(m)]
    if m["Dsmall"] is not None:
        if m["Dsmall"] >= m["Dactual"]:
            raise ValueError("The optional comparison pin must be smaller than the physical pin.")
        gs.append(geometry(m,m["Dsmall"]))
    P, support = reactions(m)
    for k,label in (("Fy","plate yield strength"),("Fu","plate ultimate strength"),("FyPin","pin yield strength")):
        _required(m,k,label)
    if m["Fu"] < m["Fy"]:
        raise ValueError("Plate ultimate strength cannot be less than plate yield strength.")
    cases = [_case(m,g,P) for g in gs]
    critical = min(cases,key=lambda g:g["limit"])
    local_ok = P <= critical["limit"]
    failed = not local_ok
    reasons = []
    if not local_ok:
        reasons.append(f"The applied load exceeds the local limit for {CHECKS[critical['gov']].lower()}.")
    if not m["pin_verified"]:
        reasons.append("Confirm the pin yield strength in Material. The bearing check uses the entered value.")
    if m["kind"]=="angle" and not m["side_verified"]:
        reasons.append("Verify the angle’s inner ligament and load path before using this symmetric-width approximation.")
    if m["Dactual"] == m["Dh"]:
        reasons.append("Zero nominal pin clearance. Verify fit and tolerances.")
    combined = None
    ratio = m["interaction"]
    if m["member"] == "unknown":
        reasons.append("Review member stresses at the hole under Analysis.")
    else:
        if m["member"] == "stresses":
            if any(m[k] is None for k in STRESSES):
                reasons.append("Complete all six signed same-point stress components, including explicit zeros.")
            else:
                fx, fy, fv = [m[u]+m[v] for u,v in zip(STRESSES[:3],STRESSES[3:])]
                vm = math.sqrt(fx*fx-fx*fy+fy*fy+3*fv*fv)
                allow = m["Fy"]/ND
                combined = dict(fx=fx,fy=fy,fv=fv,vm=vm,allow=allow,utilPct=100*vm/allow)
                if vm>allow:
                    failed=True
                    reasons.append("The combined equivalent stress exceeds plate yield divided by the design factor.")
            if ratio is None:
                reasons.append("Enter the governing axial and bending interaction from the member check (§3-2.4).")
            elif ratio < 0:
                raise ValueError("Member interaction cannot be negative.")
            elif ratio>100:
                failed=True
                reasons.append("The entered §3-2.4 member interaction exceeds 100%.")
        if not m["basis"].strip() or not m["member_confirmed"]:
            reasons.append("Document and confirm the member stress assessment for the current design and load.")
    status = "FAIL" if failed else "REVIEW" if reasons else "PASS"
    if not math.isfinite(critical["utilPct"]) or any(not math.isfinite(g["fp"]) for g in cases):
        raise ValueError("Check the load, strength and dimensions.")
    return dict(P=P,reactions=support,cases=cases,critical=critical,
                local_status="PASS" if local_ok else "FAIL",status=status,
                reasons=reasons,combined=combined)
