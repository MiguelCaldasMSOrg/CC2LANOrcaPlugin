from collections.abc import Callable
from enum import StrEnum
from math import isfinite

from .lan import Method, MqttSession, ReplyError, ReplyTimeout
from .text import clean_text

_MACHINE_STATES = {
    -1: "Offline", 0: "Initializing", 1: "Idle", 2: "Print in progress",
    3: "Loading filament", 4: "Unloading filament", 5: "Bed leveling", 6: "PID calibration",
    7: "Resonance test", 8: "Self-check", 9: "Updating", 10: "Homing",
    11: "Receiving a file", 12: "Generating time-lapse video", 13: "External filament operation",
    14: "Emergency stop", 15: "Resuming after power loss", 16: "Updating a component",
    17: "Foreign object detection",
}
# Sub-state names follow the vendor panel's own table. The panel names 1096 and 1906 cooling, while
# the SDK treats them as pre-heating; the panel is the firmware's own naming, so it is used here.
_SUBSTATES = {
    1041: "Environment too cold", 1045: "Heating nozzle", 1096: "Cooling nozzle",
    1405: "Heating bed", 1906: "Cooling bed",
    1053: "PID: preheating", 1054: "PID: measuring", 1055: "PID: complete", 1056: "PID: failed",
    1061: "Loading external filament", 1062: "Unloading external filament",
    1063: "External filament loaded", 1064: "External filament unloaded",
    1070: "Cooling the chamber", 1071: "Chamber cooled", 1072: "Chamber cooling failed",
    1133: "Heating nozzle", 1134: "Insert filament by hand", 1135: "Gripping filament",
    1136: "Filament gripped", 1143: "Cutting filament", 1144: "Ejecting filament", 1145: "Filament ejected",
    1150: "Canvas load: starting", 1151: "Canvas load: heating nozzle", 1152: "Canvas load: insert filament",
    1153: "Canvas load: cutting filament", 1154: "Canvas load: drawing filament",
    1155: "Canvas load: pushing filament", 1156: "Canvas load: flushing",
    1157: "Canvas load: complete", 1158: "Canvas load: failed",
    1160: "Canvas unload: starting", 1161: "Canvas unload: heating nozzle",
    1162: "Canvas unload: checking filament", 1163: "Canvas unload: cutting filament",
    1164: "Canvas unload: drawing filament", 1165: "Canvas unload: complete", 1166: "Canvas unload: failed",
    2075: "Printing", 2077: "Finished", 2401: "Resuming", 2402: "Resuming", 2405: "Resuming after power loss",
    2406: "Resumed after power loss", 2501: "Pausing", 2502: "Paused", 2503: "Stopping", 2504: "Stopped",
    2505: "Interrupted (filament problem)",
    2601: "Checking for updates", 2603: "Initialization complete", 2701: "Downloading update",
    2702: "Extracting update", 2703: "Installing update", 2704: "Update complete", 2705: "Update failed",
    2801: "Homing", 2802: "Homing", 2901: "Leveling", 2902: "Leveling",
    3000: "Receiving a file", 3001: "File received", 3010: "Copying a file", 3011: "File copied",
    3020: "Generating time-lapse video", 3021: "Time-lapse video ready", 3022: "Time-lapse video failed",
    3030: "Updating a component", 3031: "Component updated",
    3040: "Setting the foreign-object area", 3041: "Foreign-object area set",
    3042: "Foreign-object area failed", 3043: "Resetting the foreign-object area",
    3044: "Foreign-object area reset", 3045: "Foreign-object reset failed", 3046: "Foreign object detected",
    5932: "Accelerometer normal", 5933: "Accelerometer error", 5934: "Optimizing resonance",
    5935: "Resonance optimized", 5936: "Resonance optimization failed",
}
_FAULTS = {109: "Filament runout", 1026: "No bed-leveling data"}
_MAX_FAULTS = 8
_TRAY_STATES = {0: "Empty", 1: "Pre-loaded", 2: "Loaded"}
type ActionGuard = tuple[str, int | None]


class Action(StrEnum):
    PAUSE = "pause"
    STOP = "stop"
    RESUME = "resume"
    REFILL_ON = "refill-on"
    REFILL_OFF = "refill-off"


def _obj(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _integer(value: object) -> int | None:
    return value if type(value) is int and -1_000_000_000 <= value <= 1_000_000_000 else None


def _number(value: object) -> int | float | None:
    if type(value) is float:
        return value if isfinite(value) and abs(value) <= 1_000_000_000 else None
    return _integer(value)


def _fan_percent(value: object) -> int | None:
    """The printer reports fan speed from 0 to 255 (measured on the Chamber fan only); the tab shows percent."""
    speed = _number(value)
    return None if speed is None else min(100, max(0, round(speed * 100 / 255)))


def _switch(value: object) -> bool | None:
    if isinstance(value, bool):
        return value
    return bool(value) if _integer(value) in (0, 1) else None


def _text(value: object) -> str:
    return clean_text(value, 255)


def _state_text(state: int, substate: int | None) -> str:
    main = _MACHINE_STATES.get(state, f"Unknown ({state})")
    detail = _SUBSTATES.get(substate)
    if state == 2:
        return detail or main
    return f"{main} ({detail})" if detail else main


def _faults(machine: dict, result: dict) -> list[dict]:
    codes = []
    raw = machine.get("exception_status")
    if isinstance(raw, list):
        codes.extend(_integer(item) for item in raw[:_MAX_FAULTS * 2])
    reported = _obj(_obj(result.get("exception")).get("exception_code"))
    codes.extend(
        int(key) for key in list(reported)[:_MAX_FAULTS * 2]
        if isinstance(key, str) and key.isdecimal() and len(key) <= 6
    )
    unique = sorted({code for code in codes if code is not None and code > 0})
    return [{"code": code, "label": _FAULTS.get(code, f"Printer fault {code}")} for code in unique[:_MAX_FAULTS]]


def not_ready_reason(snapshot: dict, *, allow_finished: bool = False) -> str | None:
    """Why a state-changing request has to wait, or None when the printer is ready for it."""
    if snapshot["idle"] or (allow_finished and snapshot["finished"]):
        return None
    if snapshot["finished"]:
        return "The printer has just finished a print and is not idle yet. Try again in a moment."
    return f"The printer is not idle ({snapshot['state']})."


def _canvas_view(raw: dict) -> dict | None:
    units = raw.get("canvas_list")
    if not isinstance(units, list):
        return None
    canvases = []
    for item in units[:8]:
        data = _obj(item)
        canvas_id = _integer(data.get("canvas_id"))
        if canvas_id is None:
            continue
        trays = []
        raw_trays = data.get("tray_list")
        for item_tray in raw_trays[:8] if isinstance(raw_trays, list) else ():
            tray = _obj(item_tray)
            tray_id = _integer(tray.get("tray_id"))
            if tray_id is None:
                continue
            trays.append({
                "id": tray_id,
                "state": _TRAY_STATES.get(_integer(tray.get("status")), "Unknown"),
                "material": _text(tray.get("filament_type")),
                "name": _text(tray.get("filament_name")),
                "brand": _text(tray.get("brand")),
                "code": _text(tray.get("filament_code")),
                "color": _text(tray.get("filament_color")),
                "min_temp": _number(tray.get("min_nozzle_temp")),
                "max_temp": _number(tray.get("max_nozzle_temp")),
            })
        canvases.append({"id": canvas_id, "connected": _switch(data.get("connected")), "trays": trays})
    return {
        "auto_refill": _switch(raw.get("auto_refill")),
        "active_canvas": _integer(raw.get("active_canvas_id")),
        "active_tray": _integer(raw.get("active_tray_id")),
        "units": canvases,
    }


def _status_view(result: dict, canvas: dict | None, canvas_error: str) -> dict:
    machine = _obj(result.get("machine_status"))
    state = _integer(machine.get("status"))
    if state is None:
        raise ReplyError("The printer's status did not include a machine state.")
    substate = _integer(machine.get("sub_status"))
    print_status = _obj(result.get("print_status"))
    fans = _obj(result.get("fans"))
    motion = _obj(result.get("gcode_move_inf")) or _obj(result.get("gcode_move"))
    toolhead = _obj(result.get("tool_head")) or _obj(result.get("toolhead"))
    external = _obj(result.get("external_device"))
    filename = _text(print_status.get("filename")) if state == 2 else ""
    progress = _number(machine.get("progress"))
    if state != 2 or substate in (1081, 1082, 1086) or progress is None or not 0 <= progress <= 100:
        progress = None

    actions = []
    if filename and substate == 2075:
        actions.append(Action.PAUSE)
    if filename and substate in (2502, 2505):
        actions.append(Action.RESUME)
    if filename and substate in (2075, 2502, 2505):
        actions.append(Action.STOP)
    if state == 1 and canvas is not None and any(unit["connected"] is True for unit in canvas["units"]):
        if canvas["auto_refill"] is not None:
            actions.append(Action.REFILL_OFF if canvas["auto_refill"] else Action.REFILL_ON)

    return {
        "state": _state_text(state, substate),
        "state_code": state,
        "substate_code": substate,
        "idle": state == 1,
        "finished": state == 2 and substate == 2077,
        "faults": _faults(machine, result),
        "filament_detected": _switch(_obj(result.get("extruder")).get("filament_detected")),
        "job": {
            "filename": filename,
            "progress": progress,
            "layer": _integer(print_status.get("current_layer")),
            "total_layers": _integer(print_status.get("total_layer")),
            "remaining_seconds": _integer(print_status.get("remaining_time_sec")),
            "elapsed_seconds": _integer(print_status.get("print_duration")),
        },
        "temperatures": {
            label: {
                "current": _number(device.get("temperature")),
                "target": _number(device.get("target")),
            }
            for label, key in (("Nozzle", "extruder"), ("Bed", "heater_bed"), ("Chamber", "ztemperature_sensor"))
            if (device := _obj(result.get(key)))
        },
        "fans": {
            label: {"percent": _fan_percent(fan.get("speed")), "rpm": _integer(fan.get("rpm"))}
            for label, key in (("Part", "fan"), ("Auxiliary", "aux_fan"), ("Chamber", "box_fan"),
                               ("Heatsink", "heater_fan"), ("Controller", "controller_fan"))
            if (fan := _obj(fans.get(key)))
        },
        "light": _integer(_obj(result.get("led")).get("status")),
        "position": {axis: _number(motion.get(axis)) for axis in ("x", "y", "z")},
        "speed_mode": _integer(motion.get("speed_mode")),
        "homed_axes": "".join(axis for axis in "xyz" if axis in _text(toolhead.get("homed_axes")).lower()),
        "usb": _switch(external.get("u_disk")),
        "camera": _switch(external.get("camera")),
        "camera_configured": _switch(_obj(external.get("chassis_camera")).get("configured")),
        "canvas": canvas,
        "canvas_error": canvas_error,
        "actions": actions,
    }


def read_snapshot(session: MqttSession, *, include_canvas: bool = True) -> dict:
    """The printer's state; `include_canvas` only decides whether a separate Canvas request may be sent."""
    status = session.request(Method.STATUS)
    canvas = _canvas_view(_obj(status.get("canvas_info")))
    canvas_error = ""
    if canvas is None and include_canvas:
        try:
            canvas_reply = session.request(Method.CANVAS)
            canvas = _canvas_view(_obj(canvas_reply.get("canvas_info")))
            if canvas is None:
                raise ReplyError("The printer did not return a Canvas tray list.")
        except ReplyError as error:
            canvas_error = str(error)
    return _status_view(status, canvas, canvas_error)


def action_guard(snapshot: dict, action: Action) -> ActionGuard | None:
    if action not in snapshot["actions"]:
        return None
    if action in (Action.PAUSE, Action.STOP, Action.RESUME):
        return snapshot["job"]["filename"], snapshot["job"]["elapsed_seconds"]
    return action.value, None


def run_action(
    session: MqttSession, action: Action, guard: ActionGuard, still_wanted: Callable[[], bool] = lambda: True,
) -> None:
    print_control = action in (Action.PAUSE, Action.STOP, Action.RESUME)
    current = action_guard(read_snapshot(session, include_canvas=not print_control), action)
    if (
        current is None or current[0] != guard[0]
        or (guard[1] is not None and (current[1] is None or current[1] < guard[1]))
    ):
        raise ReplyError("Printer state changed. No command was sent.")
    if not still_wanted():
        raise ReplyError("A stop request replaced this command. No command was sent.")
    try:
        if action == Action.PAUSE:
            session.request(Method.PAUSE)
        elif action == Action.STOP:
            session.request(Method.STOP)
        elif action == Action.RESUME:
            session.request(Method.RESUME)
        else:
            session.request(Method.SET_AUTO_REFILL, {"auto_refill": action == Action.REFILL_ON})
    except ReplyTimeout:
        raise ReplyError("The command was not acknowledged. Check the printer before trying again.") from None
