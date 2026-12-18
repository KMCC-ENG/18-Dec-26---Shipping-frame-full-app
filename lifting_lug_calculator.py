"""Lifting lug editor and results for the shared project."""
from __future__ import annotations

import hashlib
from html import escape
from pathlib import Path
import re

import streamlit as st

from decimal_inputs import begin_fields, decimal_field, display, has_errors
from lug_engine import (CHECKS, STRESSES, calculate, dump_design, geometry,
                        load_design, new_model, reactions)
from lug_visuals import lug_svg

ASSETS = Path(__file__).resolve().parent / "assets"
GROUPS = {"Design": ("kind","profile","t","Dh","Dactual","Dsmall","R","B","be","r","side_verified"),
          "Loading": ("load_mode","load","span","position"),
          "Material": ("material","Fy","Fu","FyPin","pin_verified"),
          "Analysis": ("member","basis","member_confirmed","note","interaction",*STRESSES)}
MODE = {"direct":"Known reaction per hole", "equal":"Two identical holes · equal load",
        "offset":"Two identical holes · offset load"}
PROFILE = {"flat":"Flat top", "corners":"Rounded corners", "arc":"Circular crown"}
MEMBER = {"unknown":"Review pending", "negligible":"No significant additional member stress",
          "stresses":"Enter stresses at the critical point"}
MATERIAL = {"CSA 44W":"CSA 44W · report values", "Custom":"Custom strengths"}
KIND = {"plate":"Separate lug plate","angle":"Hole in an angle"}
EXPRS = {"Pt":"3-45","Pb":"3-49","Pv":"3-50","Pbr":"3-53"}


def _set(field, value):
    state = st.session_state
    key = "lug_"+field
    state.lug_model[field] = value
    state[key] = value
    for suffix in ("__source","__text"):
        state.pop(key+suffix, None)


def _change(field):
    """The scope of a review never silently follows a new geometry or load."""
    state = st.session_state
    m = state.lug_model
    if field not in {"member_confirmed","note"}:
        _set("member_confirmed", False)
    if field in GROUPS["Design"] and field!="side_verified":
        _set("side_verified",False)
    if field in ("Dactual","FyPin","material","Fy"):
        _set("pin_verified",False)
    if field=="material" and state.lug_material=="CSA 44W":
        _set("Fy",44000.)
        _set("Fu",64000.)
    if field=="load_mode" and (m["load_mode"]=="direct") != (state.lug_load_mode=="direct"):
        _set("load",None)
    if field=="kind":
        _set("profile","corners" if state.lug_kind=="angle" else "flat")
        _set("r",None)
    if field=="profile":
        _set("r",None)


def _reset(group):
    d = new_model()
    for f in GROUPS[group]:
        _set(f,d[f])
    _set("member_confirmed",False)
    if group=="Design":
        _set("pin_verified",False)
    st.session_state.pop("lug_digest",None)


def _quick_pin():
    _set("Dactual",1.25)
    _set("Dsmall",1.125)
    _change("Dactual")


def _assume_yield():
    _set("FyPin",st.session_state.lug_model["Fy"])
    _change("FyPin")


def _num(m,k,label,step=.0625,tip=None,host=None,signed=False,placeholder=""):
    key="lug_"+k
    if key not in st.session_state:
        st.session_state[key]=m[k]
    m[k]=decimal_field(label,key=key,host=host,value=None,step=step,
                       min_value=-1.e12 if signed else 0., max_value=1.e12,
                       placeholder=placeholder,help=tip,on_change=_change,args=(k,))


def _choice(m,k,label,options):
    key="lug_"+k
    if key not in st.session_state or st.session_state[key] not in options:
        st.session_state[key]=m[k]
    m[k]=st.selectbox(label, list(options), format_func=options.__getitem__, key=key,
                      on_change=_change, args=(k,))


def _check(m,k,label):
    key="lug_"+k
    if key not in st.session_state:
        st.session_state[key]=m[k]
    m[k]=st.checkbox(label,key=key,on_change=_change,args=(k,))


def _area(m,k,label,placeholder):
    key="lug_"+k
    if key not in st.session_state:
        st.session_state[key]=m[k]
    value=st.text_area(label,key=key,placeholder=placeholder,max_chars=1200,
                      height=94,on_change=_change,args=(k,))
    # Word and PDF paste can carry nonbreaking spaces or invisible controls.
    m[k]="".join(c if c.isprintable() or c in "\r\n\t" else " " for c in value)


def design_panel(m):
    _choice(m,"kind","Connection",KIND)
    angle=m["kind"]=="angle"
    _choice(m,"profile","Loaded edge", {k:v for k,v in PROFILE.items() if not (angle and k=="arc")})
    l,r=st.columns(2)
    _num(m,"Dh","Hole Ø · Dh (in)",host=l)
    _num(m,"t","Thickness · t (in)",host=r,tip="Plate thickness or thickness of the vertical leg at the hole.")
    l,r=st.columns(2)
    _num(m,"R","To top · R (in)",host=l,tip="Vertical distance from the hole center to the loaded edge.")
    if angle:
        _num(m,"B","To end · B (in)",host=r,tip="Horizontal distance from the hole center to the free end.")
    else:
        _num(m,"be","Side gap · be (in)",host=r,tip="Clear ligament on each side at hole height. Subtract half the hole diameter from the center-to-side distance.")
    if m["profile"]!="flat":
        _num(m,"r","Crown radius · r (in)" if m["profile"]=="arc" else "Corner radius · r (in)",
             tip="Use the outside radius from the drawing. R and r can differ.")
    st.markdown("**Shackle pin**")
    l,r=st.columns(2)
    _num(m,"Dactual","Physical Ø (in)",host=l,tip="Actual pin diameter that bears against the hole. Check tolerances separately.")
    _num(m,"Dsmall","Compare Ø (in)",host=r,tip="Optional smaller effective diameter at the same strength. Both diameters are evaluated.",placeholder="Optional")
    st.button("Use Crosby 1⅛″ shackle",key="lug_crosby",on_click=_quick_pin,width="stretch",
              help="G-209 / S-209. Set physical pin to 1.250 in, with 1.125 in as the smaller calculation case. Confirm actual hardware.")
    if m["Dsmall"] is not None:
        st.caption("The smaller diameter is a calculation assumption. The lower limit of the two pin cases controls.")
    if angle:
        st.caption("The local check uses the end ligament on both sides. Verify the inner side is at least as wide and both shear paths are clear of scallops and other holes.")
        _check(m,"side_verified","I verified these paths and the use of this equivalent plate for the angle end.")


def loading_panel(m):
    _choice(m,"load_mode","Load distribution",MODE)
    mode=m['load_mode']
    if mode=="direct":
        st.caption("Use the design reaction at this pin from equilibrium or a separate frame analysis.")
    else:
        st.caption("Use the resultant on this frame only. Include all supported weight and the frame’s own weight. Both holes must have the same design.")
    _num(m,"load","Load per hole (lbf)" if mode=="direct" else "Total load on frame (lbf)",step=100)
    if mode=="offset":
        _num(m,"span","Distance between pins (in)",step=.5)
        _num(m,"position","Resultant from left pin (in)",step=.5)
    if mode=="equal":
        st.caption("Use only for a centered resultant with equal reactions.")
    if mode!="direct" and m["load"] and not has_errors():
        try:
            P,(left,right)=reactions(m)
            st.info(f"Left {left:,.2f} lbf  ·  Right {right:,.2f} lbf\n\nCheck {P:,.2f} lbf per hole.")
        except ValueError as err:
            st.caption(str(err))
    st.caption("Static vertical reactions only. Use the unfactored service load. The Category B factor is included in the allowable stresses.")


def material_panel(m):
    _choice(m,"material","Plate material",MATERIAL)
    if m["material"]=="Custom":
        _num(m,"Fy","Plate yield · Fy (psi)",1000)
        _num(m,"Fu","Plate ultimate · Fu (psi)",1000)
    else:
        st.caption("Plate yield 44,000 psi  ·  Ultimate 64,000 psi. Confirm the specified minimum strengths for the supplied material.")
    st.markdown("**Pin strength**")
    _num(m,"FyPin","Pin yield strength (psi)",1000,tip="Enter the specified minimum yield strength, not the shackle working load limit.")
    st.button("Use plate yield as an estimate",key="lug_estimate",on_click=_assume_yield,
              disabled=not m["Fy"] or has_errors(),width="stretch")
    _check(m,"pin_verified","I verified the entered pin yield strength.")
    st.caption("Bearing uses the weaker yield strength. An unverified pin leaves the assessment in review.")


def analysis_panel(m):
    st.markdown("**ASME BTH-1–2020**")
    st.caption("Design Category B  ·  Service Class 0  ·  Nd = 3")
    _choice(m,"member","Member stress at the hole",MEMBER)
    if m["member"]=="stresses":
        st.caption("Signed in-plane stresses in psi at the same critical point and load. Enter explicit zeros. Use independent components to avoid counting the pin load twice.")
        a,b=st.columns(2)
        a.markdown("**Member**")
        b.markdown("**Local lug**")
        for key1,key2,lbl in zip(STRESSES[:3],STRESSES[3:],["σx","σy","τxy"]):
            a,b=st.columns(2)
            _num(m,key1,lbl+" gross",100,host=a,signed=True)
            _num(m,key2,lbl+" local",100,host=b,signed=True)
        _num(m,"interaction","Axial / bending interaction (%)",1,
             tip="Governing utilization for §3-2.4 from the separate axial and bending check. Use 0 only if verified inapplicable.")
        st.caption("Use the worst applicable location. Bearing pressure and beam midspan stress cannot substitute for these local components.")
    if m["member"]!="unknown":
        _area(m,"basis","Engineering basis","Identify the location and supporting analysis or explain why additional member stress is negligible.")
        _check(m,"member_confirmed","I verified this assessment for the current load, pin and geometry.")
    else:
        st.caption("The four local hole checks will still run. The combined assessment stays open until you document how member stresses were considered.")
    _area(m,"note","Design notes","Drawing, revision, dimensions or assumptions…")


def _import_design():
    state=st.session_state
    try:
        upload=state.get("lug_upload")
        if upload is None:
            raise ValueError("Select a single lug design JSON file.")
        m=load_design(upload.getvalue())
    except ValueError as err:
        state.lug_import_error=str(err)
        return
    for key in list(state):
        if key.startswith("lug_") and key not in ("lug_upload","lug_import"):
            del state[key]
    state.lug_model=m
    state.lug_project_recalculate=True
    state.lug_import_success=True


def sidebar(m):
    with st.sidebar:
        st.markdown("### Lug inputs")
        tabs=st.tabs(list(GROUPS))
        for tab,group,draw in zip(tabs,GROUPS,[design_panel,loading_panel,material_panel,analysis_panel]):
            with tab:
                draw(m)
                st.button("Reset "+group.lower(),key="lug_reset_"+group,
                          type="tertiary",icon=":material/restart_alt:",on_click=_reset,args=(group,))
        run=st.button("Calculate / refresh results",key="lug_calculate",type="primary",width="stretch")
        with st.expander("Saved designs"):
            st.caption("Exchange one design at a time. Download the project from Home to keep all saved calculations together.")
            st.download_button("Save design JSON",dump_design(m),"lifting_lug.design.json","application/json",
                               key="lug_json",width="stretch",disabled=has_errors(),on_click="ignore")
            st.file_uploader("Open saved design",type=["json"],key="lug_upload",max_upload_size=1)
            st.button("Load uploaded design",key="lug_import",on_click=_import_design,width="stretch",
                      disabled=st.session_state.get("lug_upload") is None)
            if st.session_state.get("lug_import_error"):
                st.error(st.session_state.lug_import_error)
        st.caption("Dimensions accept decimals and fractions such as 1-1/4.")
        return run


def num(value,digits=4):
    if value is None:
        return "—"
    if value and (abs(value)<10**-digits or abs(value)>=1e9):
        return f"{value:.6g}"
    return f"{value:,.{digits}f}".rstrip("0").rstrip(".")


def pct(x):
    if x!=100 and round(x,2)==100:
        return "&lt;100.00%" if x<100 else "&gt;100.00%"
    if 0<x<.005:
        return "&lt;0.01%"
    return f"{x:,.2f}%"


def chip(v):
    return f'<b class="lug-chip {v.lower()}">{v}</b>'


def meter(x):
    return f'<div class="lug-meter"><i class="{"fail" if x>100 else "pass"}" style="width:{min(100,x):.6f}%"></i></div>'


def table(heads,rows,classes=None):
    # Callers supply controlled HTML, numerical outputs or explicitly escaped text.
    labels="".join(f'<th>{s}</th>' for s in heads)
    body="".join(f'<tr class="{classes[i] if classes else ""}">'+
                 "".join(f'<td>{column}</td>' for column in row)+'</tr>' for i,row in enumerate(rows))
    st.html(f'<div class="lug-wrap"><table><thead><tr>{labels}</tr></thead><tbody>{body}</tbody></table></div>')


def summary(s):
    g=s["critical"]
    lines=[("Load per hole",num(s["P"])+" lbf"),("Local limit",num(g["limit"],2)+" lbf"),
           ("Critical pin Ø",num(g["Dp"])+" in"),("Local checks",chip(s["local_status"])),
           ("Assessment",chip(s["status"]))]
    if s["combined"]:
        lines.insert(-1,("Combined stress",pct(s["combined"]["utilPct"])))
    rows="".join(f'<div class="lug-row"><span>{a}</span><strong>{b}</strong></div>' for a,b in lines)
    st.html(f"""<div class="lug-summary">
        <div class="lug-mini">Local utilization</div>
        <div class="lug-value">{pct(g['utilPct'])}</div>
        <div class="lug-key">{CHECKS[g['gov']]} controls</div>
        <div class="lug-gap">{meter(g['utilPct'])}</div>{rows}</div>""")


def checklist(m,g,ready):
    loaded=False
    try:
        reactions(m)
        loaded=True
    except ValueError:
        pass
    material=all((m[k] or 0)>0 for k in ("Fy","Fu","FyPin")) and m["Fu"]>=m["Fy"]
    entries=[("Design","Hole and pin geometry entered." if g else "Enter the hole and pin geometry.",bool(g)),
             ("Loading","Vertical load entered." if loaded else "Set the reaction or frame load.",loaded),
             ("Material","Strengths entered." if material else "Supply the pin and plate strengths.",material),
             ("Analysis","Member stress basis recorded." if m["member_confirmed"] and m["basis"].strip() else "Document member stresses.",m["member_confirmed"] and m["basis"].strip())]
    rows="".join(f'<div class="lug-row"><span class="mark {"done" if ok else ""}">{"✓" if ok else i+1}</span>'
                 f'<div><strong>{title}</strong><br><span>{hint}</span></div></div>'
                 for i,(title,hint,ok) in enumerate(entries))
    st.html(f'<div class="lug-summary"><div class="lug-mini">{"Ready to calculate" if ready else "Calculation setup"}</div>'
            f'<div class="lug-checklist">{rows}</div></div>')


def show_local(m,s):
    g=s["critical"]
    if s["reactions"]:
        left,right=s["reactions"]
        st.write(f"Left reaction **{num(left)} lbf**  ·  Right reaction **{num(right)} lbf**  ·  Higher reaction checked")
    if len(s["cases"])>1:
        st.caption("Each row shows the lower limit across the two evaluated pin sizes. The physical diameter determines fit.")
    rows=[];classes=[]
    for k,title in CHECKS.items():
        entry=min(s["cases"],key=lambda c:c[k])
        cap=entry[k]
        failed=s["P"]>cap
        usage=100*(s["P"]/cap)
        rows.append((title, num(entry["Dp"]), num(cap,3),meter(usage),pct(usage),chip("FAIL" if failed else "PASS")))
        classes.append("exceeded" if failed else "critical" if g["limit"]==cap else "")
    table(["Limit state","Pin Ø (in)","Allowable (lbf)","Load / limit","Use","Result"],rows,classes)
    st.caption("Pass requires the applied load to be at or below every allowable load. The unrounded values determine each result.")
    if len(s["cases"])>1:
        st.markdown("**Pin comparison**")
        table(["Case","Pin Ø (in)","Local limit (lbf)","Governing mode","Use"],
              [(name,num(case["Dp"]),num(case["limit"]),CHECKS[case["gov"]],pct(case["utilPct"]))
               for name,case in zip(("Physical","Smaller assumption"),s["cases"])])
        st.caption("The comparison is a sensitivity check. It does not qualify alternative hardware or intermediate diameters.")
    if m["kind"]=="angle":
        st.caption("Angle end approximation · The free-end ligament represents both sides. The inner shear plane is taken to reach a straight, uninterrupted top edge.")


def combined(m,s):
    st.markdown("**Member and local stresses at the same point**")
    if m["member"]=="unknown":
        st.info("Use Analysis in the sidebar to supply same-point stresses or document why additional member stresses are negligible.")
    if m["member"]=="negligible":
        st.write("Additional stress is classified as negligible. The basis for this judgment must cover the selected load and pin geometry.")
    if m["member"]=="stresses":
        z=s["combined"]
        rows=[(group,*[num(m[k]) for k in fields]) for group,fields in
              [("Member",STRESSES[:3]),("Local pin load",STRESSES[3:])]]
        if z:
            rows.append(("Combined",num(z["fx"]),num(z["fy"]),num(z["fv"])))
        table(["Stress (psi)","σx","σy","τxy"],rows)
        if z:
            st.latex(r"\sigma_\mathrm{eq}=\sqrt{\sigma_x^2-\sigma_x\sigma_y+\sigma_y^2+3\tau_{xy}^2}")
            st.html(f"<div>Equivalent stress <strong>{num(z['vm'],2)} psi</strong> &nbsp; / &nbsp; "
                    f"limit <strong>{num(z['allow'],2)} psi</strong> &nbsp; · &nbsp; {pct(z['utilPct'])} "
                    +chip("FAIL" if z["vm"]>z["allow"] else "PASS")+"</div>")
        if m["interaction"] is not None:
            st.html(f"<div>External axial and bending check (§3-2.4) &nbsp; {pct(m['interaction'])} "
                    +chip("FAIL" if m["interaction"]>100 else "PASS")+"</div>")
    if m["basis"]:
        st.text(m["basis"])
    st.caption("§3-3.3.2 · Enter critical signed stresses for the current load from a separate section or stress analysis. Verify all significant locations. The program does not infer these values from the pin pressure or beam midspan stress.")


def worksheet(m,s):
    from lug_export import _worksheet
    st.markdown("**ASME BTH-1–2020 · pin-connected plate**")
    if m["load_mode"]=="offset":
        st.latex(r"P=\max\left[ W(L-x)/L,\;Wx/L\right]")
        st.write(f"W = {num(m['load'])} lbf, L = {num(m['span'])} in, x = {num(m['position'])} in from the left pin.")
    elif m["load_mode"]=="equal":
        st.write(f"Equal reactions · {num(m['load'])} / 2 = {num(s['P'])} lbf per pin")
    else:
        st.write(f"Applied reaction P = {num(s['P'])} lbf per hole.")
    g=s["critical"]
    st.caption(f"Fy = {num(m['Fy'])} psi  ·  Fu = {num(m['Fu'])} psi  ·  Pin Fy = {num(m['FyPin'])} psi  ·  Nd = 3")
    st.caption(f"Dh = {num(m['Dh'])} in  ·  t = {num(m['t'])} in  ·  R = {num(m['R'])} in  ·  be = {num(g['be'])} in")
    st.html(f'<div class="lug-wrap lug-steps">{_worksheet(s)}</div>')
    st.latex(r"P_\mathrm{local}=\min(P_t,\,P_b,\,P_v,\,P_\mathrm{bearing})")
    st.write(f"Local limit = **{num(g['limit'],4)} lbf** at a pin diameter of {num(g['Dp'])} in.")
    st.caption("Static plate strength · Eqs. 3-45 through 3-52. Bearing · Eq. 3-53. The design factor is already included.")


def basis(m):
    st.markdown("""**Scope**  
Static vertical pin force in the plane of the plate. The frame stays horizontal. Each calculation represents one hole design. Check dissimilar holes separately. Flipping, inclined pulls, side loading, impact and fatigue are excluded.

**Local model**  
The top ligament runs in the direction of the pin force. The side ligament runs perpendicular to it. For a circular crown, enter the actual outside radius. The profile joins the crown to the side points with tangent lines. For a rounded corner, only a shear plane that crosses the corner loses length. A flat top has zero loss.

**Status**  
**PASS** means the calculated checks meet their limits and the required engineering inputs have been confirmed. **FAIL** means at least one checked limit was exceeded. **REVIEW** identifies missing evidence even if all four local checks pass. The local load limit cannot establish a frame or rigging rating.

**References**  
ASME BTH-1–2020, §§3-1.3, 3-2.4, 3-2.5, 3-3.3.1, 3-3.3.2, 3-3.3.4 and Commentary C-3.3.1. The 44W strengths follow KFR000001.1 §5.2. The Crosby G-209 / S-209 nominal 1⅛ in size uses catalog dimension B of 1.25 in. Verify the hardware, clearances, material certificates and applicable standard before use.""")
    if m["note"]:
        st.markdown("**Design notes**")
        st.text(m["note"])


def exports(m,s):
    from lug_export import report_html,results_csv
    state=st.session_state
    name=state.get("editing_name","").strip()
    stem="Lug_"+(re.sub(r"[^a-zA-Z0-9_-]+","_",name).strip("_")[:70] or "check")
    a,b,c=st.columns(3)
    a.download_button("Printable report",report_html(m,s,state.get("suite_project",{}),name),
                      f"{stem}.html","text/html",key="lug_report",width="stretch",icon=":material/print:",on_click="ignore")
    b.download_button("Results CSV",results_csv(m,s).encode("utf-8-sig"),f"{stem}.csv",
                      "text/csv",key="lug_csv",width="stretch",icon=":material/download:",on_click="ignore")
    c.download_button("Design JSON",dump_design(m),f"{stem}.design.json",
                      "application/json",key="lug_download",width="stretch",icon=":material/download:",on_click="ignore")
    st.caption("Open the downloaded HTML report in a browser to print or save it as a PDF. Save and download the project from Home to keep all named calculations.")


def render_app():
    state=st.session_state
    if "lug_model" not in state:
        state.lug_model=new_model()
    m=state.lug_model
    st.html(ASSETS/"lug.css")
    begin_fields()
    run=sidebar(m)
    run=state.pop("lug_project_recalculate",False) or run
    st.html('<div class="lug-heading"><div><h1>Lifting Lug Analyzer</h1><p>Static vertical lift &nbsp; · &nbsp; In-plane pin load &nbsp; · &nbsp; in / lbf / psi</p></div><div class="lug-standard">BTH-1–2020 &nbsp; / &nbsp; B · 0</div></div>')
    if state.pop("lug_import_success",False):
        st.info("The uploaded design is open. Save As creates a new calculation in this project.")
    invalid=has_errors()
    digest=hashlib.sha256(dump_design(m).encode()).hexdigest()
    sol=None
    problem=None
    g=None
    if invalid or state.get("lug_digest")!=digest:
        state.pop("lug_digest",None)
    if invalid:
        st.error("Correct the highlighted input before calculating or saving. Open the relevant sidebar tab to edit it.")
    else:
        try:
            g=geometry(m)
            result=calculate(m)
            if run or state.get("lug_digest")==digest:
                sol=result
                state.lug_digest=digest
                g=sol["critical"]
        except (ValueError,ArithmeticError) as err:
            problem=str(err)
            state.pop("lug_digest",None)
    left,right=st.columns([1.63,1],gap="medium")
    with left:
        st.image(lug_svg(m,g),width="stretch")
        with st.container(horizontal=True,gap="medium"):
            st.caption("Symbolic guide · fill in Design for a scaled drawing." if g is None else
                       f"Top ligament {num(g['a'])} in   ·   Side ligament {num(g['be'])} in   ·   Physical clearance {num(g['Dh']-g['Dactual'])} in")
    with right:
        if sol:
            summary(sol)
        else:
            checklist(m,g,not invalid and not problem)
            if not invalid and not problem:
                st.button("Calculate results",key="lug_main_calculate",type="primary",width="stretch",
                          on_click=_activate,args=(digest,))
    if problem:
        if run or not problem.startswith("Enter "):
            st.error(problem)
        else:
            st.caption(problem)
    if sol and sol["reasons"]:
        st.html(f'<div class="lug-warning {sol["status"].lower()}"><ul>'+
                "".join(f"<li>{escape(reason)}</li>" for reason in sol["reasons"])+"</ul></div>")
    if sol:
        tabs=st.tabs(["Local checks","Combined stresses","Calculations","Design basis"])
        with tabs[0]:show_local(m,sol)
        with tabs[1]:combined(m,sol)
        with tabs[2]:worksheet(m,sol)
        with tabs[3]:basis(m)
        exports(m,sol)
    else:
        with st.expander("Design basis and calculation scope"):
            basis(m)


def _activate(digest):
    st.session_state.lug_digest=digest


if __name__=="__main__":
    st.set_page_config(page_title="Lifting Lug Analyzer", layout="wide", initial_sidebar_state="expanded")
    render_app()
