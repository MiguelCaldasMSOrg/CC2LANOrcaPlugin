"""The filament table behind Elegoo's own LAN panel material editor.

The panel derives a spool's type, Elegoo material code and nozzle temperature range from the
chosen filament name, so the printer only ever receives combinations it knows. This copy follows
the table in the pinned panel bundle (ElegooSlicer ``resources/web/elegoolink/lan_service_web``).
"""
from typing import NamedTuple


class Filament(NamedTuple):
    type: str
    code: str
    minimum: int
    maximum: int


FILAMENTS: dict[str, Filament] = {
    "PLA": Filament("PLA", "0x0000", 190, 230),
    "PLA+": Filament("PLA", "0x0001", 190, 230),
    "PLA PRO": Filament("PLA", "0x0002", 190, 230),
    "PLA Silk": Filament("PLA", "0x0003", 190, 230),
    "PLA-CF": Filament("PLA", "0x0004", 210, 240),
    "PLA Carbon": Filament("PLA", "0x0005", 190, 230),
    "PLA Matte": Filament("PLA", "0x0006", 190, 230),
    "PLA Fluo": Filament("PLA", "0x0007", 190, 230),
    "PLA Wood": Filament("PLA", "0x0008", 190, 230),
    "PLA Basic": Filament("PLA", "0x0009", 190, 230),
    "RAPID PLA+": Filament("PLA", "0x000A", 190, 230),
    "PLA Marble": Filament("PLA", "0x000B", 190, 230),
    "PLA Galaxy": Filament("PLA", "0x000C", 190, 230),
    "PLA Red Copper": Filament("PLA", "0x000D", 190, 230),
    "PLA Sparkle": Filament("PLA", "0x000E", 190, 230),
    "PETG": Filament("PETG", "0x0100", 230, 260),
    "PETG-CF": Filament("PETG", "0x0101", 240, 270),
    "PETG-GF": Filament("PETG", "0x0102", 240, 270),
    "PETG PRO": Filament("PETG", "0x0103", 230, 260),
    "PETG Translucent": Filament("PETG", "0x0104", 230, 260),
    "RAPID PETG": Filament("PETG", "0x0105", 230, 260),
    "ABS": Filament("ABS", "0x0200", 240, 280),
    "ABS-GF": Filament("ABS", "0x0201", 240, 280),
    "TPU": Filament("TPU", "0x0300", 220, 240),
    "TPU 95A": Filament("TPU", "0x0301", 220, 240),
    "RAPID TPU 95A": Filament("TPU", "0x0302", 220, 240),
    "PA": Filament("PA", "0x0400", 260, 290),
    "PA-CF": Filament("PA", "0x0401", 260, 300),
    "PAHT-CF": Filament("PA", "0x0402", 280, 320),
    "PA6": Filament("PA", "0x0403", 260, 290),
    "PA6-CF": Filament("PA", "0x0404", 270, 310),
    "PA12": Filament("PA", "0x0405", 240, 270),
    "PA12-CF": Filament("PA", "0x0406", 260, 290),
    "CPE": Filament("CPE", "0x0500", 220, 250),
    "PC": Filament("PC", "0x0600", 260, 290),
    "PCTG": Filament("PC", "0x0601", 260, 290),
    "PC-FR": Filament("PC", "0x0602", 260, 290),
    "PVA": Filament("PVA", "0x0700", 180, 210),
    "ASA": Filament("ASA", "0x0800", 240, 280),
    "BVOH": Filament("BVOH", "0x0900", 190, 210),
    "EVA": Filament("EVA", "0x0A00", 180, 220),
    "HIPS": Filament("HIPS", "0x0B00", 220, 250),
    "PP": Filament("PP", "0x0C00", 210, 250),
    "PP-CF": Filament("PP", "0x0C01", 220, 260),
    "PP-GF": Filament("PP", "0x0C02", 230, 250),
    "PPA": Filament("PPA", "0x0D00", 290, 310),
    "PPA-CF": Filament("PPA", "0x0D01", 300, 320),
    "PPA-GF": Filament("PPA", "0x0D02", 290, 310),
    "PPS": Filament("PPS", "0x0E00", 330, 340),
    "PPS-CF": Filament("PPS", "0x0E01", 340, 360),
}
