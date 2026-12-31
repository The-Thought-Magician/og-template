"""The names of the kinds that are worked out from other columns, shared by the modules that
need to tell them apart without importing each other."""

COMPUTED = frozenset({"formula", "lookup", "rollup"})
