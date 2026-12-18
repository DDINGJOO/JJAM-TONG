"""Expected Hibernate statement preparations and completed JDBC reads per phase."""

# The explicit session retains the managed entity across commit. Only clear()
# or opening a fresh session forces another ID lookup. A derived query still
# runs even if its result is already managed.
_READS = (
    ("cold", 1),
    ("repeat", 0),
    ("accessor", 0),
    ("private", 0),
    ("next_tx", 0),
    ("declared", 1),
    ("cleared", 1),
    ("new_session", 1),
    ("new_repeat", 0),
)


def validate(output: str) -> None:
    if not isinstance(output, str) or not output.endswith("\n"):
        raise ValueError("expected a complete LF-terminated probe report")
    lines = output[:-1].split("\n")
    if len(lines) != len(_READS):
        raise ValueError("unexpected phase count")
    for line, (phase, count) in zip(lines, _READS):
        if line != f"{phase} {count} {count}":
            raise ValueError(f"expected {phase} with {count} preparations and {count} reads")
