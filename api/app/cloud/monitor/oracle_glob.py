"""A wildcard match for Oracle's query texts: `*` is any run of characters, and every other
character
is itself. It is not a regular expression, so a client's text never becomes one.

A regular expression built from `a*b*c` backtracks in a way that can take exponential time on a
text that does not match. This matcher keeps one place to go back to, so its work is bounded by
the pattern length times the text length, and no pattern can hold the server for long.
"""

MAX_WILDCARD = 256


def glob_match(pattern: str, text: str) -> bool:
    """Whether the whole text matches the pattern. The pattern is checked for its size by the
    parser."""
    p = 0
    t = 0
    star = -1
    mark = 0
    while t < len(text):
        if p < len(pattern) and pattern[p] == "*":
            star = p
            mark = t
            p += 1
        elif p < len(pattern) and pattern[p] == text[t]:
            p += 1
            t += 1
        elif star != -1:
            p = star + 1
            mark += 1
            t = mark
        else:
            return False
    while p < len(pattern) and pattern[p] == "*":
        p += 1
    return p == len(pattern)
