"""Name checks for a key's prefix, shared by the compute parts.

A key may use a name only under its own prefix, and a key with no prefix may use no name at all.
`auth.Caller` has only the queue and group checks, so the compute parts check here, with the
prefix that the key row holds (`function_prefix`, `run_prefix` and the like).
"""


def may_use(prefix: str | None, name: str) -> bool:
    """Whether a key with this prefix may use the name. NULL means no names, an empty prefix all."""
    return prefix is not None and name.startswith(prefix)
