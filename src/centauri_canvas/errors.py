import os


class LanError(Exception):
    """A connection or protocol failure safe to display without raw device data."""


class ReplyError(LanError):
    """A single request failed; the MQTT connection may still be usable."""


class ReplyTimeout(ReplyError):
    """The request was not acknowledged within the deadline."""


# Elegoo's LAN panel and SDK name these error codes; the wording here is the plugin's own.
_REASONS = {
    109: "the filament has run out",
    1000: "the access code was not accepted",
    1002: "the folder could not be opened",
    1003: "the request parameters were not accepted",
    1004: "the file could not be written",
    1005: "the access token could not be updated",
    1006: "the update could not be passed to the printer's controller",
    1007: "the file could not be deleted",
    1008: "the printer's response was empty",
    1009: "the printer is busy",
    1010: "the printer is not printing",
    1011: "the file could not be copied",
    1012: "the task was not found",
    1013: "a database operation failed",
    1014: "the G-code file is invalid",
    1015: "the thumbnail does not exist",
    1016: "the thumbnail could not be read",
    1017: "no USB drive was detected",
    1018: "the USB drive was removed",
    1019: "the time-lapse video could not be generated",
    1020: "the time-lapse video does not exist",
    1021: "the print file does not exist",
    1036: "a printer component has not been upgraded",
    9000: "the upload offset did not match what the printer holds",
    9001: "the upload file could not be opened for writing",
    9002: "the upload file could not be written",
    9003: "the upload file could not be positioned",
    9004: "the upload checksum did not match",
    9005: "there was no upload to cancel",
    9006: "the upload could not be cancelled",
    9007: "the upload path does not exist",
    9008: "the upload checksum failed (system error)",
    9009: "the upload checksum failed (read error)",
    9010: "an existing file with the same name could not be replaced",
    9999: "the printer reported an unknown error",
}


def reason(code: int) -> str | None:
    return _REASONS.get(code)


class PrinterRejected(ReplyError):
    def __init__(self, code: int, message: str | None = None):
        self.code = code
        if message is not None:
            super().__init__(message)
        elif code == 1001:
            super().__init__("This firmware does not expose that operation over LAN (code 1001).")
        elif code in _REASONS:
            super().__init__(f"The printer rejected the request: {_REASONS[code]} (code {code}).")
        else:
            super().__init__(f"The printer rejected the request (code {code}).")


class BedLevelingMissing(PrinterRejected):
    """The printer has no bed-leveling data (code 1026), so a normal start was refused."""

    def __init__(self):
        super().__init__(
            1026,
            "The printer has no saved bed-leveling data (code 1026), so it refused to start. "
            "You can start again with forced bed leveling, which heats the bed and takes several minutes.",
        )


class Disconnected(Exception):
    """The user or the host requested shutdown."""


def rejection(code: int) -> PrinterRejected:
    return BedLevelingMissing() if code == 1026 else PrinterRejected(code)


def describe(error: BaseException) -> str:
    """The exception type and code location, never its message (which could carry device data)."""
    trace = error.__traceback__
    while trace is not None and trace.tb_next is not None:
        trace = trace.tb_next
    where = f" at {os.path.basename(trace.tb_frame.f_code.co_filename)}:{trace.tb_lineno}" if trace else ""
    return f"{type(error).__name__}{where}"
