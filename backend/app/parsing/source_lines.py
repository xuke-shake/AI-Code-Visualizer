def normalize_newlines(source: str) -> str:
    return source.replace("\r\n", "\n").replace("\r", "\n")


def split_source_lines(source: str) -> list[str]:
    """Split physical source lines without treating Unicode text as a newline."""
    lines = normalize_newlines(source).split("\n")
    if not lines[-1]:
        lines.pop()
    return lines
