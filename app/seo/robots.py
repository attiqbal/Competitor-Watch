"""robots.txt read the way Google reads it (RFC 9309), not the way urllib does.

urllib's RobotFileParser obeys the FIRST line that matches, so "Allow: /" above "Disallow: /go/" lets a
crawler into /go/. Google, Bing and the RFC use the MOST SPECIFIC line:
- the user-agent group with the longest matching name wins; groups with the same name are merged;
- inside it, the longest matching path wins, and Allow wins a tie;
- "*" matches any run of characters and a final "$" anchors the end;
- /robots.txt itself is always allowed.
Mirrors extension/engine/robots.js. Drop-in for RobotFileParser: parse(lines) and can_fetch(agent, url).
"""
from __future__ import annotations

import re
from functools import lru_cache
from urllib.parse import unquote, urlsplit

_LINE = re.compile(r"^([A-Za-z-]+)\s*:\s*(.*)$")


@lru_cache(maxsize=512)
def _pattern(path: str) -> re.Pattern:
    anchored = path.endswith("$")
    body = path[:-1] if anchored else path
    src = "".join(".*" if ch == "*" else re.escape(ch) for ch in body)
    return re.compile("^" + src + ("$" if anchored else ""), re.S)


def _token(agent: str) -> str:
    """'CompetitorWatchBot/0.1 (+https://…)' -> 'competitorwatchbot' (the product token robots.txt names)."""
    return re.split(r"[/\s;(]", agent.strip(), maxsplit=1)[0].lower()


def _path_of(url: str) -> str:
    try:
        s = urlsplit(url)
    except ValueError:
        return url
    return unquote(s.path or "/") + (("?" + s.query) if s.query else "")


class GoogleRobots:
    def __init__(self) -> None:
        self.groups: list[dict] = []  # {"agents": [...], "rules": [(allow, path)]}
        self.sitemaps: list[str] = []

    def parse(self, lines) -> None:
        self.groups, self.sitemaps = [], []
        current, last_agent = None, False
        for raw in lines:
            line = raw.split("#", 1)[0].strip()
            m = _LINE.match(line) if line else None
            if not m:
                continue
            key, value = m.group(1).lower(), m.group(2).strip()
            if key == "user-agent":
                if current is None or not last_agent:
                    current = {"agents": [], "rules": []}
                    self.groups.append(current)
                current["agents"].append(value.lower())
                last_agent = True
            elif key in ("allow", "disallow"):
                last_agent = False
                if current is None or (key == "disallow" and not value):
                    continue  # "Disallow:" with nothing means allow everything
                current["rules"].append((key == "allow", value))
            elif key == "sitemap":
                self.sitemaps.append(value)
            else:
                last_agent = False

    def rules_for(self, agent: str) -> list[tuple[bool, str]]:
        tok = _token(agent)
        best = None
        for g in self.groups:
            for a in g["agents"]:
                if a != "*" and tok.startswith(a) and (best is None or len(a) > len(best)):
                    best = a
        name = best or "*"
        return [r for g in self.groups if name in g["agents"] for r in g["rules"]]

    def can_fetch(self, agent: str, url: str) -> bool:
        path = _path_of(url)
        if path == "/robots.txt":
            return True
        verdict, best = True, -1
        for allow, raw in self.rules_for(agent):
            p = unquote(raw)
            if not p:
                continue
            if _pattern(p).match(path) and (len(p) > best or (len(p) == best and allow)):
                best, verdict = len(p), allow
        return verdict
