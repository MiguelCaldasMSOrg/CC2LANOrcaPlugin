import re
from dataclasses import dataclass

from .lan import LanError, Method, MqttSession, ReplyError, ReplyTimeout
from .materials import FILAMENTS
from .telemetry import not_ready_reason, read_snapshot
from .text import clean_text

# Elegoo's own panel sends a negative distance for "Z up" (bed raised toward the nozzle). That
# direction has not been confirmed on a printer, so Z jogs stay at 1 mm until this is set to True.
Z_DIRECTION_VERIFIED = False
_TEXT_PUNCTUATION = " _.-+"
_SPEED_NAMES = ("Silent", "Balanced", "Sport", "Ludicrous")
_BUSY_ALLOWED = {Method.LIGHT, Method.TEMPERATURE, Method.FANS}
_CANVAS_METHODS = {Method.CANVAS_LOAD, Method.CANVAS_UNLOAD, Method.SET_CANVAS_FILAMENT}
_THERMALS = {"extruder": ("Nozzle", 300), "heater_bed": ("Bed", 110)}
_FANS = {"fan": "Part", "aux_fan": "Auxiliary", "box_fan": "Chamber"}
_COLORS = re.compile(r"#[A-Fa-f0-9]{6}")
_SIMPLE_REQUESTS = {
    "feed": (Method.FEED, "Load from the external spool?"),
    "retract": (Method.RETRACT, "Unload the external spool?"),
    "level": (Method.LEVEL, "Start bed leveling? Clear the build plate first."),
    "vibration": (Method.VIBRATION, "Start vibration calibration? Clear the build plate first."),
    "pid": (Method.PID, "Start temperature calibration? The printer will heat up."),
    "self-check": (Method.SELF_CHECK, "Start the printer self-check? Clear the build plate first."),
}


@dataclass(frozen=True)
class Control:
    method: Method
    params: dict
    prompt: str


def _bounded_int(value: object, low: int, high: int, label: str) -> int:
    if type(value) is not int or not low <= value <= high:
        raise LanError(f"{label} must be a whole number between {low} and {high}.")
    return value


def _text(value: object, *, limit: int, label: str) -> str:
    """Free text sent to the firmware: letters, digits, spaces and . _ - + only."""
    text = value.strip() if isinstance(value, str) else ""
    if not 1 <= len(text) <= limit or not all(char.isalnum() or char in _TEXT_PUNCTUATION for char in text):
        raise LanError(f"Enter a valid {label}: letters, digits, spaces and . _ - + only, up to {limit} characters.")
    return text


def _material(payload: dict) -> dict:
    color = payload.get("color")
    if not isinstance(color, str) or not _COLORS.fullmatch(color):
        raise LanError("Choose a six-digit filament color.")
    name = payload.get("name")
    filament = FILAMENTS.get(name) if isinstance(name, str) else None
    if filament is None:
        raise LanError("Choose a filament from the list.")
    return {
        "filament_color": color.upper(), "filament_type": filament.type, "filament_name": name,
        "brand": _text(payload.get("brand"), limit=32, label="brand"),
        "filament_code": filament.code,
        "filament_min_temp": filament.minimum, "filament_max_temp": filament.maximum,
    }


def _material_summary(material: dict) -> str:
    return (
        f"{material['brand']} {material['filament_name']} ({material['filament_type']}, "
        f"{material['filament_min_temp']}-{material['filament_max_temp']} \u00b0C, {material['filament_color']})"
    )


def make_control(action: str, data: dict) -> Control:
    if action in _SIMPLE_REQUESTS:
        method, prompt = _SIMPLE_REQUESTS[action]
        options = {"ringing_optimize": True, "pid_check": True, "auto_bed_leveling": True}
        return Control(method, options if method == Method.SELF_CHECK else {}, prompt)
    if action == "set-temperature":
        sensor = data.get("sensor")
        if not isinstance(sensor, str) or sensor not in _THERMALS:
            raise LanError("Choose a controllable heater.")
        label, maximum = _THERMALS[sensor]
        value = _bounded_int(data.get("value"), 0, maximum, label)
        return Control(Method.TEMPERATURE, {sensor: value}, f"Set the {label.lower()} target to {value} degrees Celsius?")
    if action == "set-fan":
        fan = data.get("fan")
        if not isinstance(fan, str) or fan not in _FANS:
            raise LanError("Choose a controllable fan.")
        value = _bounded_int(data.get("value"), 0, 100, "Fan speed")
        return Control(Method.FANS, {fan: round(value * 255 / 100)}, f"Set the {_FANS[fan].lower()} fan to {value}%?")
    if action == "set-light":
        on = data.get("on")
        if type(on) is not bool:
            raise LanError("Choose light on or off.")
        return Control(Method.LIGHT, {"power": int(on)}, f"Turn the chamber light {'on' if on else 'off'}?")
    if action == "set-speed":
        mode = _bounded_int(data.get("mode"), 0, 3, "Speed mode")
        return Control(
            Method.SPEED, {"mode": mode},
            f"Set the current print to speed mode {mode} ({_SPEED_NAMES[mode]})? "
            "The printer may return to Balanced at the next filament change or when the print ends.",
        )
    if action == "home":
        axes = data.get("axes")
        if axes not in ("x", "y", "z", "xyz"):
            raise LanError("Choose X, Y, Z, or all axes.")
        return Control(Method.HOME, {"homed_axes": axes}, f"Home {axes.upper()}? Make sure the printer is clear.")
    if action == "jog":
        axis = data.get("axes")
        distance = data.get("distance")
        if axis not in ("x", "y", "z") or type(distance) is not int or distance not in (-5, -1, 1, 5):
            raise LanError("Choose a 1 mm or 5 mm step on X, Y, or Z.")
        prompt = f"Move {axis.upper()} {distance:+} mm?"
        if axis == "z" and not Z_DIRECTION_VERIFIED:
            if abs(distance) != 1:
                raise LanError("Z jogs are limited to 1 mm until the Z direction is verified on this printer.")
            prompt += (
                " The Z direction is NOT verified on this printer: Elegoo's own controls send a negative"
                " value to raise the bed toward the nozzle. Keep the nozzle clear of the plate and watch the machine."
            )
        return Control(Method.MOVE, {"axes": axis, "distance": distance}, prompt)
    if action == "rename":
        name = _text(data.get("name"), limit=32, label="printer name")
        return Control(Method.RENAME, {"hostname": name}, f"Rename the printer to {name}?")
    if action in ("canvas-load", "canvas-unload", "canvas-material"):
        canvas = _bounded_int(data.get("canvas"), 0, 15, "Canvas ID")
        tray = _bounded_int(data.get("tray"), 0, 15, "Tray ID")
        method, label = {
            "canvas-load": (Method.CANVAS_LOAD, "Load"),
            "canvas-unload": (Method.CANVAS_UNLOAD, "Unload"),
            "canvas-material": (Method.SET_CANVAS_FILAMENT, "Edit material metadata for"),
        }[action]
        params = {"canvas_id": canvas, "tray_id": tray}
        prompt = f"{label} Canvas {canvas}, tray {tray}?"
        if method == Method.SET_CANVAS_FILAMENT:
            material = _material(data)
            params.update(material)
            prompt = f"Set Canvas {canvas}, tray {tray} to {_material_summary(material)}?"
        return Control(method, params, prompt)
    if action == "external-material":
        material = _material(data)
        params = material | {"canvas_id": 0, "tray_id": 0}
        return Control(Method.SET_EXTERNAL_FILAMENT, params, f"Set the external spool to {_material_summary(material)}?")
    raise LanError("That printer operation is not supported.")


def execute_control(session: MqttSession, control: Control, expected_job: str = "") -> None:
    method = control.method
    snapshot = read_snapshot(session, include_canvas=method in _CANVAS_METHODS or method in (Method.FEED, Method.RETRACT))
    state = snapshot["state_code"]
    if method == Method.SPEED:
        if state != 2 or snapshot["substate_code"] != 2075 or not expected_job or expected_job != snapshot["job"]["filename"]:
            raise ReplyError("The original job is no longer actively printing. No command was sent.")
    elif method in _BUSY_ALLOWED:
        if state not in (1, 2):
            raise ReplyError("The printer is not in a state that accepts this control.")
        if method == Method.TEMPERATURE and any(
            _THERMALS[key][0] not in snapshot["temperatures"] for key in control.params
        ):
            raise ReplyError("The printer did not report the requested heater.")
        if method == Method.FANS and any(_FANS[key] not in snapshot["fans"] for key in control.params):
            raise ReplyError("The printer did not report the requested fan.")
    elif reason := not_ready_reason(snapshot):
        raise ReplyError(f"{reason} No command was sent.")

    if method == Method.MOVE and control.params["axes"] not in snapshot["homed_axes"]:
        raise ReplyError("Home the selected axis before jogging it.")
    if method in _CANVAS_METHODS:
        canvas = snapshot["canvas"]
        pair = control.params["canvas_id"], control.params["tray_id"]
        units = [unit for unit in (canvas or {}).get("units", []) if unit["connected"] is True]
        tray = next((tray for unit in units for tray in unit["trays"] if (unit["id"], tray["id"]) == pair), None)
        if tray is None:
            raise ReplyError("The selected Canvas tray is not connected.")
        if method == Method.CANVAS_LOAD and tray["state"] not in ("Pre-loaded", "Loaded"):
            raise ReplyError("The selected Canvas tray has no reported filament.")
        if method == Method.CANVAS_UNLOAD and (
            tray["state"] != "Loaded" and pair != (canvas["active_canvas"], canvas["active_tray"])
        ):
            raise ReplyError("The selected Canvas tray is not reported as loaded.")
    if method in (Method.FEED, Method.RETRACT):
        canvas = snapshot["canvas"]
        if canvas and any(
            unit["connected"] and unit["id"] == canvas["active_canvas"]
            and any(tray["id"] == canvas["active_tray"] and tray["state"] == "Loaded" for tray in unit["trays"])
            for unit in canvas["units"]
        ):
            raise ReplyError("A Canvas tray is active; use the Canvas load/unload controls.")
    try:
        session.request(method, control.params)
    except ReplyTimeout:
        raise ReplyError("The printer did not acknowledge the control. Check it before trying again.") from None


def attributes(session: MqttSession) -> dict:
    raw = session.request(Method.ATTRIBUTES)
    versions = raw.get("software_version")
    version = versions.get("ota_version") if isinstance(versions, dict) else None
    return {
        "name": clean_text(raw.get("hostname"), 80),
        "model": clean_text(raw.get("machine_model"), 80),
        "firmware": clean_text(version, 40),
    }


def external_filament(session: MqttSession) -> dict:
    raw = session.request(Method.EXTERNAL_FILAMENT)
    candidate = raw.get("mono_filament_info")
    data = candidate if isinstance(candidate, dict) else raw
    fields = ("brand", "filament_name", "filament_code", "filament_type", "filament_color",
              "min_nozzle_temp", "max_nozzle_temp")
    info = {
        key: (clean_text(value, 80) if isinstance(value, str) else value)
        for key in fields if type(value := data.get(key)) in (str, int)
    }
    for key, alternative in (("min_nozzle_temp", "filament_min_temp"), ("max_nozzle_temp", "filament_max_temp")):
        if key not in info and type(value := data.get(alternative)) is int:
            info[key] = value
    return info
