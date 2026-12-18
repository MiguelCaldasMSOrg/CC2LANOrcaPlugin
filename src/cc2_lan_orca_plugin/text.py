def clean_text(value: object, limit: int = 255) -> str:
    """Printer-supplied text that is safe to store, post to the page and show in a dialog.

    Only printable characters survive: control, bidirectional and zero-width format characters,
    lone surrogates and non-ASCII separators are dropped, and the length is bounded.
    """
    if not isinstance(value, str):
        return ""
    return "".join(char for char in value[: limit * 4] if char.isprintable())[:limit]


def is_clean(value: str) -> bool:
    return value.isprintable()


def shorten(value: str, limit: int = 60) -> str:
    """Shorten a name for a dialog, keeping both ends so the extension stays visible."""
    text = clean_text(value, 4096)
    if len(text) <= limit:
        return text
    head = (limit - 1) // 2
    return f"{text[:head]}\u2026{text[len(text) - (limit - 1 - head):]}"
