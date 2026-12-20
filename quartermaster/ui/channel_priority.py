"""Display-only wording for optional channel priority; never starts radio work."""

import math

from quartermaster.system.language import message as ui_message


def state_words(state):
    state = state if isinstance(state, str) else ""
    return {"off": ui_message("Auto"), "no-history": ui_message("No usable history"),
            "incompatible": ui_message("Needs Monitor, Direct scans and Radio tuning Off"),
            "no-adapter": ui_message("No eligible USB adapter"), "pending": ui_message("Waiting"),
            "active": ui_message("Scanning"), "failed": ui_message("Unavailable"),
            "stopped": ui_message("Stopped")}.get(state, ui_message("Unavailable"))


def phase_words(state):
    if state.get("state") != "active":
        return state_words(state.get("state"))
    phase = state.get("phase")
    phase = phase if isinstance(phase, str) else ""
    return {"full": ui_message("Full sweep"), "priority": ui_message("Priority sweep")}.get(
        phase, ui_message("Scanning"))


def full_age(state):
    age = state.get("full_age_seconds")
    if type(age) in (int, float) and 0 <= age <= 31_536_000 and math.isfinite(age):
        return "%d s" % age
    return ui_message("Waiting")


def hardware_detail(state):
    count = state.get("history_channels", 0)
    count = count if type(count) is int and 0 <= count <= 1_000_000 else 0
    return ui_message("%d learned; full %s") % (count, full_age(state))
