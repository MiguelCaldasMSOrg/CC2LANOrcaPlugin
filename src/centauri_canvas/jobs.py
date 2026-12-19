import re
from pathlib import PurePosixPath

from .lan import LanError, Method, MqttSession, ReplyError, ReplyTimeout
from .telemetry import not_ready_reason, read_snapshot
from .text import clean_text, is_clean, shorten

PAGE_SIZE = 20
UPLOAD_SCAN_PAGES = 10
_MAX_LISTED = 200
_TOOL_NUMBER = re.compile(r"[0-9]{1,2}")
_GCODE_SUFFIXES = (".gcode", ".gcode.3mf")


def _label(value: object) -> str:
    return clean_text(value, 255)


def _unsigned(value: object) -> int | None:
    return value if type(value) is int and 0 <= value < 2**53 else None


def storage_name(value: object) -> str:
    if value not in ("local", "u-disk"):
        raise LanError("Choose printer storage or USB storage.")
    return value


def file_path(value: object, storage: str, *, directory: bool = False) -> str:
    if (
        not isinstance(value, str) or not value or len(value) > 240 or not is_clean(value)
        or any(ord(char) < 32 or ord(char) == 127 or char in '\\:%' for char in value)
    ):
        raise LanError("The printer file path is invalid.")
    parts = value.lstrip("/").split("/")
    if value.startswith("//") or any(part in ("", ".", "..") for part in parts):
        if storage == "u-disk" and directory and value == "/":
            return "/"
        raise LanError("The file path must stay inside the selected printer storage.")
    if storage == "local":
        if directory or len(parts) != 1 or value.startswith("/"):
            raise LanError("The printer's internal storage uses file names without folders.")
        return value
    return "/" + "/".join(parts)


def print_path(value: object, storage: str) -> str:
    path = file_path(value, storage)
    if not path.lower().endswith(_GCODE_SUFFIXES):
        raise LanError("Select a sliced .gcode or .gcode.3mf file to print.")
    return path


def _entry(raw: dict, storage: str, folder: str) -> dict | None:
    name = raw.get("filename")
    if not isinstance(name, str) or not name:
        return None
    if storage == "u-disk" and not name.startswith("/"):
        name = f"{folder.rstrip('/')}/{name}"
    try:
        path = file_path(name, storage)
    except LanError:
        return None
    is_folder = raw.get("type") == "folder"
    return {
        "path": path,
        "name": PurePosixPath(path).name,
        "size": _unsigned(raw.get("size")),
        "created": _unsigned(raw.get("create_time")),
        "layers": _unsigned(raw.get("layer")),
        "folder": is_folder,
        "printable": not is_folder and path.lower().endswith(_GCODE_SUFFIXES),
    }


def list_files(session: MqttSession, payload: dict) -> dict:
    storage = storage_name(payload.get("storage"))
    offset = _unsigned(payload.get("offset", 0))
    if offset is None or offset > 100_000:
        raise LanError("The storage page is invalid.")
    params = {"storage_media": storage, "offset": offset, "limit": PAGE_SIZE}
    folder = "/"
    if storage == "u-disk":
        folder = file_path(payload.get("folder", "/"), storage, directory=True)
        params["dir"] = folder if folder == "/" else f"{folder}/"
    result = session.request(Method.FILES, params)
    items = result.get("file_list")
    if not isinstance(items, list):
        raise ReplyError("The printer did not return a file list.")
    listed = items[:_MAX_LISTED]
    entries = [
        entry for item in listed if isinstance(item, dict)
        and (entry := _entry(item, storage, folder)) is not None
    ]
    total = _unsigned(result.get("total"))
    next_offset = offset + len(listed)
    more = bool(listed) and (next_offset < total if total is not None else len(items) >= PAGE_SIZE)
    return {
        "storage": storage, "folder": folder, "offset": offset, "next_offset": next_offset,
        "entries": entries, "total": total, "more": more,
    }


def scan_files(session: MqttSession, storage: str, max_pages: int = UPLOAD_SCAN_PAGES) -> list[dict]:
    """Every entry of one storage's file list, read page by page up to a page limit."""
    entries: list[dict] = []
    offset = 0
    for _ in range(max_pages):
        listing = list_files(session, {"storage": storage, "offset": offset})
        entries.extend(listing["entries"])
        if not listing["more"]:
            break
        offset = listing["next_offset"]
    return entries


def file_marks(entries: list[dict]) -> dict[str, tuple]:
    """What tells one version of each sliced file from another: its creation time and size."""
    return {entry["path"]: (entry["created"], entry["size"]) for entry in entries if entry["printable"]}


def new_or_changed(before: dict[str, tuple], entries: list[dict]) -> list[dict]:
    """The sliced files of a listing that an earlier `file_marks` did not have, or had with other marks."""
    found = {
        entry["path"]: entry for entry in entries
        if entry["printable"] and before.get(entry["path"]) != (entry["created"], entry["size"])
    }
    return list(found.values())


def _print_tools(raw: object) -> list[dict] | None:
    if not isinstance(raw, list) or not 1 <= len(raw) <= 16:
        return None
    tools = {}
    for row in raw:
        if not isinstance(row, dict):
            return None
        tool = row.get("t")
        if isinstance(tool, str) and _TOOL_NUMBER.fullmatch(tool):
            tool = int(tool)
        if type(tool) is not int or not 0 <= tool < 32 or tool in tools:
            return None
        tools[tool] = {"tool": tool, "name": _label(row.get("name")), "color": _label(row.get("color"))}
    return [tools[key] for key in sorted(tools)]


def inspect_file(session: MqttSession, storage: str, path: str) -> dict:
    path = file_path(path, storage)
    result = session.request(Method.FILE_DETAIL, {"storage_media": storage, "filename": path})
    identity = result.get("filename")
    if isinstance(identity, str) and identity and identity not in (path, PurePosixPath(path).name):
        raise ReplyError("The printer returned details for a different file.")
    return {
        "storage": storage, "path": path, "name": PurePosixPath(path).name,
        "size": _unsigned(result.get("size")), "created": _unsigned(result.get("create_time")),
        "layers": _unsigned(result.get("layer")), "seconds": _unsigned(result.get("print_time")),
        "tools": _print_tools(result.get("color_map")),
        "printable": path.lower().endswith(_GCODE_SUFFIXES),
    }


def _mapping(raw: object, tools: list[dict], canvas: dict | None) -> list[dict]:
    if not isinstance(raw, list) or len(raw) != len(tools):
        raise LanError("Map every sliced tool to an occupied Canvas tray.")
    available = {
        (unit["id"], tray["id"]) for unit in (canvas or {}).get("units", []) if unit["connected"] is True
        for tray in unit["trays"] if tray["state"] in ("Pre-loaded", "Loaded")
    }
    used_tools = set()
    used_trays = set()
    mappings = []
    for row in raw:
        if not isinstance(row, dict):
            raise LanError("The Canvas assignment is invalid.")
        tool, unit, tray = (row.get(key) for key in ("t", "canvas_id", "tray_id"))
        if any(type(value) is not int for value in (tool, unit, tray)):
            raise LanError("The Canvas assignment is invalid.")
        if tool in used_tools or (unit, tray) in used_trays or (unit, tray) not in available:
            raise LanError("Each tool needs a different, currently occupied Canvas tray.")
        used_tools.add(tool)
        used_trays.add((unit, tray))
        mappings.append({"t": tool, "canvas_id": unit, "tray_id": tray})
    if used_tools != {item["tool"] for item in tools}:
        raise LanError("The selected mapping does not match the sliced tool IDs.")
    return sorted(mappings, key=lambda row: row["t"])


def _flag(payload: dict, key: str) -> bool:
    value = payload.get(key, False)
    if type(value) is not bool:
        raise LanError("A print option had an invalid value.")
    return value


def storage_label(storage: object) -> str:
    return "USB" if storage == "u-disk" else "internal storage"


def _incomplete_trays(mapping: list[dict], canvas: dict | None) -> list[str]:
    """Warnings for mapped trays whose spool information is incomplete (ElegooSlicer would not offer them)."""
    trays = {
        (unit["id"], tray["id"]): tray for unit in (canvas or {}).get("units", []) for tray in unit["trays"]
    }
    warnings = []
    for row in mapping:
        tray = trays.get((row["canvas_id"], row["tray_id"]), {})
        missing = [label for key, label in (("material", "material"), ("name", "name"), ("color", "color")) if not tray.get(key)]
        if missing:
            warnings.append(
                f"Warning: Canvas {row['canvas_id']}, tray {row['tray_id']} reports no {', '.join(missing)}. "
                "Check the spool on the printer before printing."
            )
    return warnings


def start_prompt(selected: dict, payload: dict, snapshot: dict | None) -> str:
    """The confirmation text for a start request. Raises LanError when an option is invalid."""
    bed = payload.get("bed")
    if bed not in ("A", "B"):
        raise LanError("Choose the build plate side.")
    use_canvas = _flag(payload, "canvas")
    record = _flag(payload, "timelapse")
    level = _flag(payload, "level")
    force = _flag(payload, "force_level")
    tools = selected.get("tools")
    if not tools:
        raise LanError("The printer did not report the sliced tools, so this file cannot be started from here.")
    lines = [
        f"Start printing {shorten(selected['name'])} on the CC2?",
        f"File: {storage_label(selected['storage'])}, {shorten(selected['path'], 80)}",
        f"Build plate side {bed}. Bed check {'on' if level else 'off'}. Time-lapse {'on' if record else 'off'}.",
    ]
    if force:
        lines.append(
            "FORCED bed leveling: the printer has no saved leveling data, so it will heat the bed and probe it "
            "before printing. This takes several minutes."
        )
    if use_canvas:
        mapping = _mapping(payload.get("mapping"), tools, (snapshot or {}).get("canvas"))
        lines.append("Filament: " + "; ".join(
            f"T{row['t']} to Canvas {row['canvas_id']}, tray {row['tray_id']}" for row in mapping
        ) + ".")
        lines.extend(_incomplete_trays(mapping, (snapshot or {}).get("canvas")))
    else:
        lines.append("Filament: the external spool (this job reports a single tool).")
    lines.append("Confirm the build plate and filament assignments.")
    return "\n".join(lines)


def start_stored_print(session: MqttSession, inspected: dict, payload: dict) -> None:
    storage = storage_name(inspected["storage"])
    path = print_path(inspected["path"], storage)
    bed = payload.get("bed")
    if bed not in ("A", "B"):
        raise LanError("Choose the build plate side.")
    use_canvas = _flag(payload, "canvas")
    record = _flag(payload, "timelapse")
    level = _flag(payload, "level")
    force_level = _flag(payload, "force_level")
    current = inspect_file(session, storage, path)
    if current != inspected:
        raise ReplyError("The printer file changed. Inspect it again before starting.")
    if not current["size"]:
        raise ReplyError("The printer did not identify a nonempty sliced file. No print was started.")
    tools = current["tools"]
    if not tools:
        raise ReplyError("The printer did not report the sliced tools. No print was started.")
    snapshot = read_snapshot(session, include_canvas=use_canvas)
    if reason := not_ready_reason(snapshot):
        raise ReplyError(f"{reason} No print was started.")
    if record and snapshot["camera"] is not True and snapshot["camera_configured"] is not True:
        raise ReplyError("The printer did not report a camera for time-lapse recording.")
    if not use_canvas and len(tools) != 1:
        raise ReplyError("This job uses multiple tools. Choose Canvas and map all tools.")
    if not use_canvas and snapshot["filament_detected"] is False:
        raise ReplyError("The printer reports no filament in the external spool. No print was started.")
    config = {"delay_video": record, "printer_check": level, "print_layout": bed}
    if use_canvas:
        config["bedlevel_force"] = force_level
        config["slot_map"] = _mapping(payload.get("mapping"), tools, snapshot["canvas"])
    elif force_level:
        config["bedlevel_force"] = True
    try:
        session.request(Method.START, {"filename": path, "storage_media": storage, "config": config})
    except ReplyTimeout:
        raise ReplyError("Print start was not acknowledged. Check the printer before trying again.") from None


def delete_file(session: MqttSession, selection: dict) -> None:
    storage = storage_name(selection["storage"])
    path = file_path(selection["path"], storage)
    if inspect_file(session, storage, path) != selection:
        raise ReplyError("The printer file changed. Inspect it again before deleting.")
    if reason := not_ready_reason(read_snapshot(session, include_canvas=False), allow_finished=True):
        raise ReplyError(f"{reason} No file was deleted.")
    session.request(Method.DELETE_FILE, {"storage_media": storage, "file_path": [path]})


def history(session: MqttSession) -> list[dict]:
    result = session.request(Method.HISTORY)
    raw = result.get("history_task_list")
    if not isinstance(raw, list):
        raise ReplyError("The printer did not return print history.")
    rows = []
    for row in raw:
        if not isinstance(row, dict):
            continue
        task = row.get("task_id")
        if _unsigned(task) is None and (not isinstance(task, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", task)):
            continue
        video = row.get("time_lapse_video_url")
        rows.append({
            "id": task, "name": _label(row.get("task_name")),
            "began": _unsigned(row.get("begin_time")), "ended": _unsigned(row.get("end_time")),
            "status": _unsigned(row.get("task_status")),
            "video": video if isinstance(video, str) and len(video) <= 1024 and is_clean(video) else "",
            "video_status": _unsigned(row.get("time_lapse_video_status")),
        })
    return sorted(rows, key=lambda row: row["began"] or 0, reverse=True)[:100]


def current_history_row(rows: list[dict], task: object) -> dict | None:
    return next((row for row in rows if type(row["id"]) is type(task) and row["id"] == task), None)


def delete_history(session: MqttSession, entry: dict) -> list[dict]:
    if current_history_row(history(session), entry["id"]) != entry:
        raise ReplyError("The print history changed. Reload it before deleting.")
    if reason := not_ready_reason(read_snapshot(session, include_canvas=False), allow_finished=True):
        raise ReplyError(f"{reason} No history entry was deleted.")
    session.request(Method.DELETE_HISTORY, {"list": [entry["id"]]})
    return history(session)
