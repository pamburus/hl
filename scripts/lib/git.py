"""Reading the output of git."""


def fields(text: str) -> list[str]:
    """Return the fields of the output of `git log -z`, each of which ends with a NUL."""
    return text.split("\0")[:-1]
