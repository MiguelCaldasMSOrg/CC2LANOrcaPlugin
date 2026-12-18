import re

from .lan import LanError


def _material_key(value: str) -> str:
    return re.sub(r"[\s_-]+", "", value).casefold()


def canvas_tray(snapshot: dict | None, canvas_id: object, tray_id: object) -> dict:
    if type(canvas_id) is not int or type(tray_id) is not int:
        raise LanError("Select a connected Canvas tray.")
    canvas = (snapshot or {}).get("canvas") or {}
    for unit in canvas.get("units", []):
        if unit["connected"] is not True or unit["id"] != canvas_id:
            continue
        for tray in unit["trays"]:
            if tray["id"] == tray_id and tray["state"] in ("Pre-loaded", "Loaded") and tray["material"]:
                return tray
    raise LanError("The tray does not report filament with a material type.")


def matching_presets(host, tray: dict) -> dict:
    bundle = host.preset_bundle()
    slots = list(bundle.current_filament_preset_names())
    tray_type = _material_key(tray["material"])
    matches = []
    for name in bundle.filaments.preset_names():
        preset = bundle.filaments.find_preset(name)
        # The host only accepts presets that appear in a slot's own dropdown: compatible and visible.
        if preset is None or not preset.is_compatible or not getattr(preset, "is_visible", True):
            continue
        kind = preset.config_value("filament_type")
        if isinstance(kind, str) and _material_key(kind) == tray_type:
            matches.append(name)
    matches.sort(key=lambda name: (tray["name"].casefold() not in name.casefold(), name.casefold()))
    return {"slots": slots, "presets": matches[:100]}


def assign_filament_preset(host, slot: int, name: str) -> None:
    editor = getattr(getattr(host, "preset", None), "filament", None)
    if editor is None:
        raise LanError("This OrcaSlicer build does not expose filament preset assignment.")
    try:
        transaction = editor.begin_update(slot, name)
        transaction.commit()
    except (RuntimeError, ValueError, IndexError):
        raise LanError("OrcaSlicer did not assign the preset. The slot, preset, or user selection may have changed.") from None
