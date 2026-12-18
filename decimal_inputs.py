"""Fraction-aware Streamlit fields. Models and saved JSON contain numbers only."""
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
import math
import re

DECIMAL = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
FRACTION = re.compile(
    r"([+-]?)(?:([0-9]+)(?:\s*[-+]\s*|\s+))?([0-9]+)\s*/\s*([0-9]+)"
)


def parse_number(text, *, optional=False, minimum=None, maximum=None):
    """A leading minus applies to the whole mixed number. No expression evaluator."""
    text = text.strip().replace('−', '-')
    if not text and optional:
        return None
    if len(text) > 100:
        raise ValueError("Use a shorter number.")
    match = FRACTION.fullmatch(text)
    if match:
        sign, whole, numerator, denominator = match.groups()
        if int(denominator) == 0:
            raise ValueError("The denominator cannot be zero.")
        amount = int(whole or 0) + Fraction(int(numerator), int(denominator))
        number = float(-amount if sign == "-" else amount)
    elif DECIMAL.fullmatch(text):
        number = float(text)
        if number == 0 and any(c in "123456789" for c in text.lower().split("e")[0]):
            raise ValueError("The number is too small.")
    else:
        raise ValueError("Enter a decimal or fraction such as 1-1/4.")
    if not math.isfinite(number):
        raise ValueError("The number is too large.")
    if minimum is not None and number < minimum:
        raise ValueError(f"Enter at least {minimum:g}.")
    if maximum is not None and number > maximum:
        raise ValueError(f"Enter at most {maximum:g}.")
    return number


def display(value):
    if value is None:
        return ""
    # Shortest round-trip representation, without padding or exponent notation.
    if not value:
        return "0"
    text = format(Decimal(str(float(value))), 'f').removesuffix(".0")
    return text if len(text)<=100 else str(float(value))


def begin_fields():
    import streamlit as st
    st.session_state.decimal_errors = []
    st.html(Path(__file__).with_name("assets") / "decimal_inputs.css")


def has_errors():
    import streamlit as st
    return bool(st.session_state.get("decimal_errors"))


def _commit(key, optional, minimum, maximum, callback, args, delta=0):
    import streamlit as st
    state = st.session_state
    edit = key+"__text"
    try:
        value = parse_number(state[edit], optional=optional, minimum=minimum, maximum=maximum)
        if delta:
            new = Decimal(str(value or 0)) + Decimal(str(delta))
            if minimum is not None:
                new = max(new, Decimal(str(minimum)))
            if maximum is not None:
                new = min(new, Decimal(str(maximum)))
            value = parse_number(str(new), minimum=minimum, maximum=maximum)
    except ValueError:
        # Keep the invalid text editable. The calculator and Save actions are
        # blocked while a visible entry disagrees with its engineering value.
        return
    state[key] = value
    state[edit] = display(value)
    if callback:
        callback(*args)


def decimal_field(label, *, key, step, host=None, min_value=None, max_value=None,
                  value="min", placeholder=None, help=None, disabled=False,
                  on_change=None, args=(), format=None, persist_state=None):
    """Keep text and numeric state separate to preserve hidden and reset values."""
    import streamlit as st
    state = st.session_state
    optional = value is None
    if key not in state:
        state[key] = value if value != "min" else (min_value or 0.)
    edit = key+"__text"
    marker = key+"__source"
    if edit not in state or marker not in state or state[marker] != state[key]:
        state[edit] = display(state[key])
    state[marker] = state[key]
    callback_args = (key, optional, min_value, max_value, on_change, args)
    with (st if host is None else host).container(key="numeric_"+key):
        raw = st.text_input(label, key=edit, placeholder=placeholder, disabled=disabled,
                            help=help, on_change=_commit, args=callback_args, autocomplete="off")
        if not disabled:
            with st.container(horizontal=True, gap=None, key="stepper_"+key):
                for direction, glyph, suffix in [(-1,"−","minus"), (1,"+","plus")]:
                    st.button(glyph, key=key+"__"+suffix, type="tertiary",
                              help=f"{'Decrease' if direction<0 else 'Increase'} {label} by {step:g}",
                              on_click=_commit, args=callback_args+(direction*step,))
    try:
        # Recheck even when invalid text was retained across another control's rerun.
        parsed = parse_number(raw, optional=optional, minimum=min_value, maximum=max_value)
        if parsed != state[key]:
            raise ValueError("Commit this value again before calculating.")
    except ValueError as err:
        state.decimal_errors.append(key)
        (st if host is None else host).error(str(err))
    return state[key]
