"""robots.txt as RFC 9309 reads it: which rules are ours, and whether they allow a path.

Parsing and matching only. `common` fetches the file and refuses the request. The standard
library's `urllib.robotparser` takes the first matching rule in file order and has no `*`
inside a path, so WordPress's `Disallow: /wp-admin/` above its `Allow:` line and a
`Disallow: /*?` are both read wrongly by it.
"""
import re
import typing
import urllib.parse

AGENT = "leffavuoro"            # the product token of common.UA
MAX_BYTES = 512_000             # RFC 9309 2.5: at least 500 KiB is parsed


class Rules(typing.NamedTuple):
    lines: tuple = ()           # ((allow, pattern), ...)
    delay: float = 0.0          # Crawl-delay, seconds


def _normal(path):
    """Non-ASCII percent-encoded and the hex of every escape upper case, on both sides."""
    path = urllib.parse.quote(path, safe="/%?#[]@!$&'()*+,;=:~")
    return re.sub(r"%[0-9a-fA-F]{2}", lambda m: m[0].upper(), path)


def parse(text, agent=AGENT):
    """-> the Rules of every group naming `agent`, or of the `*` groups when none does."""
    groups, names, open_group = [], None, False
    for line in text.lstrip("\ufeff").splitlines():
        key, sep, value = line.partition("#")[0].partition(":")
        key, value = key.strip().lower(), value.strip()
        if not sep:
            continue
        if key == "user-agent":
            if not open_group:
                names, open_group = [], True
                groups.append((names, [], []))
            names.append(value.lower())
        elif key in ("allow", "disallow", "crawl-delay") and groups:
            open_group = False
            if key == "crawl-delay":
                groups[-1][2].append(value)
            elif value:         # an empty Disallow disallows nothing
                groups[-1][1].append((key == "allow", _normal(value)))
    ours = [g for g in groups if agent in g[0]] or [g for g in groups if "*" in g[0]]
    delays = [float(d) for g in ours for d in g[2] if re.fullmatch(r"\d{1,6}(\.\d{1,3})?", d)]
    return Rules(tuple(r for g in ours for r in g[1]), max(delays, default=0.0))


def _matches(pattern, path):
    """`*` is any run of characters and a final `$` the end. Each piece is searched once,
    left to right, so a hostile pattern costs no backtracking."""
    end = pattern.endswith("$")
    first, *rest = (pattern[:-1] if end else pattern).split("*")
    if not path.startswith(first):
        return False
    at = len(first)
    if not rest:
        return not end or at == len(path)
    last = rest.pop() if end else ""
    for piece in rest:
        found = path.find(piece, at)
        if found < 0:
            return False
        at = found + len(piece)
    return not end or (len(path) - len(last) >= at and path.endswith(last))


def allowed(rules, url):
    """-> (whether `url` may be requested, the rule that decided, or ""). The longest
    matching pattern decides, and an Allow beats a Disallow of the same length."""
    u = urllib.parse.urlsplit(url)
    path = _normal((u.path or "/") + (f"?{u.query}" if u.query else ""))
    hits = [(len(p), allow, p) for allow, p in rules.lines if _matches(p, path)]
    if not hits:
        return True, ""
    _, allow, p = max(hits)
    return allow, f"{'Allow' if allow else 'Disallow'}: {p}"
