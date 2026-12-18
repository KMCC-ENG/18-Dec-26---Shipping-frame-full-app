"""Single entry point for the four independent Streamlit calculators."""

from base64 import b64encode
from importlib import import_module
from pathlib import Path

from html import escape
import re
import streamlit as st

import projects
from calculation_data import capture, restore, is_calculator_key
from decimal_inputs import has_errors


ASSETS = Path(__file__).resolve().parent / "assets"
CALCULATORS = {
    "coil_cg": ("Coil Center of Gravity", "tube_cg_calculator"),
    "tube_load": ("Tube Load Analyzer", "beam_stress_calculator"),
    "shipping_frame": ("Shipping Frame Load Analyzer", "shipping_frame_calculator"),
    "lifting_lug": ("Lifting Lug Analyzer", "lifting_lug_calculator"),
}
DISCLAIMER = """This app provides engineering estimates using simplified structural models. Results depend on the accuracy of the inputs and selected assumptions. Software errors and modeling limitations may produce inaccurate results.

The lifting lug check covers local pin-hole loading in a straight, static lift. A passing check does not establish the rated capacity of the frame or rigging. Independently verify the model and results before fabrication or use.

By clicking **OK**, you acknowledge these limitations and the need to verify the results for the intended use."""


@st.dialog("Engineering calculation disclaimer", dismissible=False)
def show_disclaimer():
    st.markdown(DISCLAIMER)
    if st.button("OK", key="suite_disclaimer_ok", type="primary", width="stretch"):
        st.session_state.suite_disclaimer_accepted = True
        st.rerun()


@st.cache_data(show_spinner=False)
def homepage_style():
    css = (ASSETS / "home.css").read_text(encoding="utf-8")
    for name in CALCULATORS:
        suffix, mime = ("svg", "svg+xml") if name == "lifting_lug" else ("png", "png")
        picture = b64encode((ASSETS / f"home_{name}.{suffix}").read_bytes()).decode("ascii")
        css += f'\n.st-key-open_{name} button::before {{ background-image: url("data:image/{mime};base64,{picture}"); }}'
    return f"<style>{css}</style>"


def literal(value):
    """Show user-supplied names as plain text on Streamlit markdown surfaces."""
    return re.sub(r"([\\`*_{}\[\]()#+.!<>|$~:])", r"\\\1", str(value))


def _clear_editor():
    state = st.session_state
    state.suite_epoch = max(state.get("sf_epoch", 0), state.get("suite_epoch", 0)) + 1
    for k in list(state):
        if is_calculator_key(k) or k.startswith("editing_"):
            del state[k]


def _activate_project(project, downloaded):
    _clear_editor()
    state = st.session_state
    state.suite_project = project
    state.suite_view = "home"
    state.suite_pending_download = not downloaded
    state.suite_action = None
    state.suite_close = False
    st.rerun()


def landing():
    with st.container(key="project_landing"):
        sketch = b64encode((ASSETS / "project_banner.svg").read_bytes()).decode("ascii")
        st.html((ASSETS / "project_banner.html").read_text(encoding="utf-8").replace("SCHEMATIC", sketch))
        left, right = st.columns(2, gap="medium")
        with left.container(border=True, key="new_project_card"):
            st.subheader("Create a new project", anchor=False)
            st.caption("Start a project for one assembly or package.")
            with st.form("project_form", border=False):
                name = st.text_input("Project name", key="suite_project_name",
                                     placeholder="Assembly or package name", max_chars=projects.MAX_NAME)
                if st.form_submit_button("Create project", key="suite_create", icon=":material/add:",
                                         type="primary", width="stretch"):
                    try:
                        _activate_project(projects.new_project(name), False)
                    except ValueError as exc:
                        st.error(literal(exc))
        with right.container(border=True, key="open_project_card"):
            st.subheader("Open a saved project", anchor=False)
            st.caption("Open a saved project or a standalone .lug.project.json file.")
            upload = st.file_uploader("Project JSON file", type=["json"], key="suite_project_upload",
                                      label_visibility="collapsed", max_upload_size=25)
            if st.button("Open project", key="suite_load", disabled=upload is None,
                         width="stretch", icon=":material/folder_open:"):
                try:
                    _activate_project(projects.decode(upload.getvalue()), True)
                except ValueError as exc:
                    st.error(literal(exc))
        st.caption("Save calculations in the open project. Download the project before closing or refreshing this page.")


def _start_calculation(kind, ident=None):
    state = st.session_state
    row = projects.get_record(state.suite_project, ident) if ident else None
    _clear_editor()
    state.suite_action = None
    state.suite_view = kind
    state.editing_id = ident
    state.editing_name = row["name"] if row else ""
    if row:
        restore(kind, row["inputs"], state)
    if kind == "shipping_frame":
        state.sf_epoch = state.suite_epoch
        state.sf_project_recalculate = bool(row)


def _edit_request(action, ident):
    state = st.session_state
    record = projects.get_record(state.suite_project, ident)
    state.suite_action = (action, ident)
    state.suite_new_name = (projects.suggest_copy(state.suite_project, record)
                            if action == "Duplicate" else record["name"])


def _manage_record(row):
    state = st.session_state
    action, ident = state.suite_action
    with st.container(border=True):
        if action == "Delete":
            st.write(f"Delete **{literal(row['name'])}** from this project?")
        else:
            new_name = st.text_input(action + " calculation", key="suite_new_name", max_chars=projects.MAX_NAME)
        yes, no = st.columns(2)
        if yes.button("Confirm delete" if action=="Delete" else action, key="suite_confirm",
                      width="stretch", type="primary"):
            try:
                if action == "Delete":
                    updated = projects.delete(state.suite_project, ident)
                else:
                    updated, _ = projects.put(state.suite_project, row["kind"], new_name,
                                              row["inputs"], ident if action=="Rename" else None)
            except ValueError as exc:
                st.error(literal(exc))
            else:
                state.suite_project = updated
                state.suite_pending_download = True
                state.suite_action = None
                st.rerun()
        if no.button("Cancel", key="suite_cancel", width="stretch"):
            state.suite_action = None
            st.rerun()


def _saved_list(kind, project):
    rows = [r for r in project["calculations"] if r["kind"] == kind]
    if not rows:
        st.caption("No saved calculations")
        return
    for row in rows:
        ident = row["id"]
        with st.container(horizontal=True, gap="xsmall", vertical_alignment="center", key="row_"+ident):
            st.button(literal(row["name"]), key="file_"+ident, width="stretch",
                      icon=":material/description:", on_click=_start_calculation, args=(kind, ident))
            with st.popover("⋯", help="Rename, duplicate or delete"):
                for action, icon in [("Rename","edit"), ("Duplicate","content_copy"), ("Delete","delete")]:
                    st.button(action, icon=f":material/{icon}:", key=action.lower()+"_"+ident,
                              width="stretch", on_click=_edit_request, args=(action, ident))
        if st.session_state.suite_action and st.session_state.suite_action[1] == ident:
            _manage_record(row)


def _import_lugs(project):
    state = st.session_state
    if state.suite_action != ("Import lugs", None):
        if st.button("Import lug project", type="tertiary", icon=":material/file_upload:",
                     key="suite_add_lugs"):
            state.suite_action = ("Import lugs", None)
            st.rerun()
        return
    with st.container(border=True):
        st.caption("Add all checks from a .lug.project.json file. Duplicate names get a copy suffix.")
        upload = st.file_uploader("Lug project", type=["json"], key="suite_lugs_upload",
                                  label_visibility="collapsed", max_upload_size=25)
        with st.container(horizontal=True):
            apply = st.button("Add checks", type="primary", key="suite_lugs_confirm", disabled=upload is None)
            if st.button("Cancel", key="suite_lugs_cancel"):
                state.suite_action = None
                st.rerun()
        if apply:
            try:
                updated = projects.import_lugs(project, upload.getvalue())
            except ValueError as exc:
                st.error(literal(exc))
            else:
                state.suite_project = updated
                state.suite_pending_download = True
                state.suite_action = None
                st.rerun()


def _downloaded():
    st.session_state.suite_pending_download = False


def _close():
    _clear_editor()
    for key in ("suite_project","suite_action","suite_pending_download","suite_close","suite_new_name",
                "suite_project_name","suite_project_upload"):
        st.session_state.pop(key,None)
    st.session_state.suite_view = "landing"
    st.rerun()


def homepage(project):
    state = st.session_state
    st.html(homepage_style())
    with st.container(key="suite_homepage"):
        with st.container(horizontal=True, vertical_alignment="center"):
            leave = st.button("Projects", key="suite_projects", icon=":material/arrow_back:")
            st.space("stretch")
            st.download_button("Download project", data=projects.encode(project),
                               file_name=projects.filename(project), mime="application/json",
                               icon=":material/download:", type="primary", key="suite_download",
                               on_click=_downloaded)
        if leave:
            if not state.suite_pending_download:
                _close()
            state.suite_close = True
        if state.suite_close:
            st.warning("Download the project above before switching. Closing discards the open session.")
            with st.container(horizontal=True):
                if st.button("Close project", key="suite_close_confirm"):
                    _close()
                if st.button("Stay in project", key="suite_stay"):
                    state.suite_close = False
                    st.rerun()
            return
        st.html(f'<div class="project-eyebrow">ENGINEERING CALCULATORS</div><h1>{escape(project["name"])}</h1>')
        st.write("Select a calculator to start a new calculation, or open a saved calculation below.")
        with st.container(key="calculator_grid"):
            columns = st.columns(len(CALCULATORS), gap="medium")
            for column, (kind, (title, _)) in zip(columns, CALCULATORS.items()):
                with column:
                    st.button(title, key=f"open_{kind}", on_click=_start_calculation,
                              args=(kind,), width="stretch", wrap=True)
                    _saved_list(kind, project)
                    if kind == "lifting_lug":
                        _import_lugs(project)


def _save(kind, data, name, ident):
    state = st.session_state
    if has_errors():
        raise ValueError("Correct the highlighted entries before saving.")
    updated, saved = projects.put(state.suite_project, kind, name, data, ident)
    state.suite_project = updated
    state.suite_pending_download = True
    state.editing_id = saved
    state.editing_name_next = projects.get_record(updated, saved)["name"]
    state.editing_baseline = data
    state.editing_prompt = None
    st.rerun()


def calculator(kind, project):
    state = st.session_state
    st.html(ASSETS / "navigation.css")
    home = st.button("← Home", key="suite_home")
    if "editing_name_next" in state:
        state.editing_name = state.pop("editing_name_next")
    with st.container(key="save_bar"):
        st.html(f'<div class="project-path">PROJECT &nbsp; / &nbsp; {escape(project["name"])}</div>')
        with st.container(horizontal=True, gap="small", vertical_alignment="bottom"):
            name = st.text_input("Calculation name", key="editing_name",
                                 placeholder="Calculation name", max_chars=projects.MAX_NAME,
                                 label_visibility="collapsed")
            save = st.button("Save", key="suite_save", type="primary", icon=":material/save:")
            save_as = st.button("Save As", key="suite_save_as")
        status = st.empty()
        prompt = st.empty()
    # Render first so all widgets (including edits committed by clicking Save)
    # have been consumed by their calculator before reading the model.
    import_module(CALCULATORS[kind][1]).render_app()
    data = capture(kind, state)
    ident = state.editing_id
    row = projects.get_record(project, ident) if ident else None
    if "editing_baseline" not in state:
        state.editing_baseline = row["inputs"] if row else data
    original = row["name"] if row else ""
    dirty = has_errors() or name.strip()!=original or data!=state.editing_baseline
    if dirty:
        status.caption("Unsaved changes · Save to keep this calculation in the project.")
    elif row:
        status.caption("Saved in project · Download the project from Home to keep a copy." if state.suite_pending_download
                       else "Saved in project")
    else:
        status.caption("New calculation · Enter a name and save your work to this project.")
    try:
        if save:
            _save(kind, data, name, ident)
        if save_as:
            if name.strip() and name.strip().casefold()!=original.casefold():
                _save(kind, data, name, None)
            state.editing_prompt = "copy"
            state.editing_copy = projects.suggest_copy(project, row) if row else ""
        if home:
            if not dirty:
                state.suite_view = "home"
                st.rerun()
            state.editing_prompt = "leave"
        if state.get("editing_prompt") == "copy":
            with prompt.container(border=True):
                proposed = st.text_input("New calculation name", key="editing_copy", max_chars=projects.MAX_NAME)
                with st.container(horizontal=True):
                    if st.button("Save new calculation", key="suite_save_copy", type="primary"):
                        _save(kind, data, proposed, None)
                    if st.button("Cancel", key="suite_cancel_copy"):
                        state.editing_prompt = None
                        st.rerun()
        elif state.get("editing_prompt") == "leave":
            with prompt.container(border=True):
                st.write("Save your changes above or discard them before returning Home.")
                with st.container(horizontal=True):
                    if st.button("Keep editing", key="suite_edit"):
                        state.editing_prompt = None
                        st.rerun()
                    if st.button("Discard and return Home", key="suite_discard"):
                        state.suite_view = "home"
                        state.editing_prompt = None
                        st.rerun()
    except ValueError as exc:
        status.error(literal(exc))


def main():
    state = st.session_state
    project = state.get("suite_project")
    view = state.get("suite_view", "landing") if project else "landing"
    title = CALCULATORS[view][0] if view in CALCULATORS else "Engineering Calculators"
    st.set_page_config(page_title=title, layout="wide", initial_sidebar_state="auto")
    st.html(ASSETS / "projects.css")
    if not state.get("suite_disclaimer_accepted", False):
        show_disclaimer()
    elif project is None:
        landing()
    elif view == "home":
        homepage(project)
    else:
        calculator(view, project)


if __name__ == "__main__":
    main()
