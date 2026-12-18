"""Editable calculation inputs for a saved project.

Session state holds controls, transient display state and results. Only explicit
input keys travel between a calculator and a project. Frame designs use the
existing standalone frame JSON model, including section drawings and notes.
"""
from copy import deepcopy
import json
import math


# Minimum values and field names match the input widgets. Coordinate fields
# allow negative values. Tube fields may be blank in an unfinished design.
_TUBE = {
    "tube_length": .001, "support_a": 0., "support_b_offset": 0.,
    "tube_od": .001, "tube_id": 0., "young_modulus": 1.,
    "allowable_stress": 0., "tube_weight": 0.,
}
_CG = {"cg_tube_length": .001, "cg_tube_weight": 0.}
_ROW_NUMBERS = {"magnitude": 0., "position": None, "start": None, "end": None}
_GROUPS = {
    "coil_cg": (_CG, "cg_weight_ids", "cg_next_weight_id", "cg_weight_"),
    "tube_load": (_TUBE, "force_ids", "next_force_id", "force_"),
}


def is_calculator_key(key):
    """Whether a session field belongs to one of the calculator views."""
    return (key.startswith(("cg_", "sf_", "lug_", "force_", "diagram_"))
            or key.partition("__")[0] in _TUBE
            or key == "decimal_errors"
            or key in {"next_force_id", "add_force", "calculate", "reset_inputs", "download_csv"})


def _fields(kind):
    if not isinstance(kind, str) or kind not in _GROUPS:
        raise ValueError("Unrecognized calculator.")
    return _GROUPS[kind]


def _row_ids(data, ids_key, next_key):
    ids = data[ids_key] if ids_key in data else None
    next_id = data[next_key] if next_key in data else None
    if (not isinstance(ids, list) or any(type(i) is not int or i <= 0 for i in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError(f"{ids_key} must list unique positive integers.")
    if type(next_id) is not int or next_id <= max(ids, default=0):
        raise ValueError(f"{next_key} must be a new positive integer.")
    return ids


def _input_keys(kind, data):
    fields, ids_key, next_key, prefix = _fields(kind)
    yield from fields
    yield ids_key
    yield next_key
    for ident in _row_ids(data, ids_key, next_key):
        row = prefix + str(ident) + "_"
        for suffix in (*_ROW_NUMBERS, "full", "kind", "name" if kind == "coil_cg" else "direction"):
            yield row + suffix


def capture(kind, state):
    """Copy initialized inputs without holding any references to live widgets."""
    if kind == "lifting_lug":
        from lug_engine import new_model
        return deepcopy(state["lug_model"]) if "lug_model" in state else new_model()
    if kind == "shipping_frame":
        from frame_models import default_model
        return deepcopy(state["sf_model"]) if "sf_model" in state else default_model()
    fields, ids_key, next_key, _ = _fields(kind)
    # A fresh baseline may be requested before the first calculator render.
    if ids_key not in state and next_key not in state:
        if kind == "coil_cg":
            defaults = {"cg_tube_length": 305.625, "cg_tube_weight": 0.}
        else:
            from beam_stress_calculator import MODEL_INPUT_DEFAULTS
            defaults = MODEL_INPUT_DEFAULTS
        inputs = {k: state[k] if k in state else defaults[k] for k in fields}
        return {**inputs, ids_key: [], next_key: 1}
    try:
        return deepcopy({key: state[key] for key in _input_keys(kind, state)})
    except KeyError as exc:
        raise ValueError("Some calculation fields are missing. Reopen the calculation and try again.") from exc


def _check_numbers(data, prefix, fields, nullable):
    for suffix, minimum in fields.items():
        field = prefix + suffix
        value = data[field]
        if value is None and nullable:
            continue
        if (type(value) not in (float, int)
                or (type(value) is int and abs(value) > 2**53-1)
                or not math.isfinite(value)):
            raise ValueError(f"{field} must be a finite number.")
        if minimum is not None and value < minimum:
            raise ValueError(f"{field} must be at least {minimum}.")


def _check_frame(data):
    from frame_models import load_model
    notices = []
    try:
        payload = json.dumps(data, allow_nan=False, ensure_ascii=False).encode("utf-8")
        model = load_model(payload, notices=notices)
    except (TypeError, IndexError, KeyError, ArithmeticError, RecursionError) as exc:
        raise ValueError("Invalid frame model or numeric range.") from exc
    if notices or model != data:
        # Migration belongs to the single-design importer, which reports any
        # automatic correction. Opening a project must not change the model.
        raise ValueError("Frame inputs need review. Import the design separately and check its automatic offsets.")
    # A custom sketch has no preset dimensions. Mixing the two input formats
    # would leave the preset editor without width, height or thickness fields.
    for beam in model["beams"]:
        variants = [(beam["section_type"], beam["components"]), *beam.get("_section_archive", {}).items()]
        for section, parts in variants:
            if section in (None, "Custom properties"):
                continue
            for part in parts:
                if (part["shape"] == "Custom draw") != (section == "Custom draw"):
                    raise ValueError(f"{beam['id']} has incompatible section and component types.")
    # A missing target must never be silently reassigned when the UI restores
    # a selection. Null assignments remain valid for incomplete drafts.
    beams = {b["id"] for b in model["beams"]}
    for group in ("pins", "blocks", "loads", "rods", "coils", "lateral_constraints"):
        items = (model["analysis"].get(group, []) if group == "lateral_constraints" else model[group])
        for item in items:
            if group in ("pins", "blocks") and item["beam"] is None:
                raise ValueError(f"{item['id']} has no parent beam.")
            for field in ("beam", "weld", "nut", "lower", "upper"):
                target = item.get(field)
                if target is None or (field in ("lower", "upper") and target in ("Auto", "None")):
                    continue
                if target not in beams:
                    raise ValueError(f"{item['id']} refers to an unknown beam.")
    return model


def validate(kind, data):
    """Validate imported input types and ranges, and return an independent copy.

    An unfinished calculation is a valid project entry. Physical constraints
    such as load compatibility and support spacing remain the solver's job.
    """
    if not isinstance(data, dict):
        raise ValueError("Calculation inputs must be a JSON object.")
    if kind == "lifting_lug":
        from lug_engine import validate_model
        return validate_model(deepcopy(data))
    if kind == "shipping_frame":
        return _check_frame(data)
    fields, ids_key, _, prefix = _fields(kind)
    if set(data) != set(_input_keys(kind, data)):
        raise ValueError("Calculation has missing or unsupported input fields.")
    tube = kind == "tube_load"
    _check_numbers(data, "", fields, tube)
    for ident in data[ids_key]:
        row = prefix + str(ident) + "_"
        _check_numbers(data, row, _ROW_NUMBERS, tube)
        if type(data[row + "full"]) is not bool:
            raise ValueError(f"{row}full must be true or false.")
        kinds = ("Point load", "Uniform load") if tube else ("Point weight", "Uniform weight")
        if data[row + "kind"] not in kinds:
            raise ValueError(f"{row}kind is not a valid selection.")
        if tube:
            if data[row + "direction"] not in ("Upward", "Downward"):
                raise ValueError(f"{row}direction is not a valid selection.")
        else:
            name = data[row + "name"]
            if not isinstance(name, str) or len(name) > 80:
                raise ValueError(f"{row}name must be text up to 80 characters.")
            try:
                name.encode("utf-8")
            except UnicodeError as exc:
                raise ValueError(f"{row}name contains invalid text.") from exc
    return deepcopy(data)


def restore(kind, data, state):
    """Seed a cleared calculator. No session keys are set until validation passes."""
    if kind == "lifting_lug":
        from lug_engine import new_model
        state["lug_model"] = new_model() if data is None else validate(kind, data)
        state["lug_project_recalculate"] = data is not None
        return
    inputs = validate(kind, data)
    if kind == "shipping_frame":
        state["sf_model"] = inputs
    else:
        for key, value in inputs.items():
            state[key] = value
