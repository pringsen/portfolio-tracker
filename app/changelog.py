"""Reads app/CHANGELOG.md into release entries for the dashboard footer."""

import re
from functools import lru_cache
from pathlib import Path

PATH = Path(__file__).parent / "CHANGELOG.md"
_HEAD = re.compile(r"^##\s+(?P<version>[^\s·|]+)\s*(?:[·|-]\s*(?P<date>\d{4}-\d{2}-\d{2}))?\s*$")


def parse(text: str) -> list[dict]:
    releases: list[dict] = []
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    for line in text.splitlines():
        line = line.rstrip()
        if m := _HEAD.match(line):
            releases.append({"version": m["version"], "date": m["date"], "changes": []})
        elif releases and line.lstrip().startswith(("- ", "* ")):
            releases[-1]["changes"].append(line.lstrip()[2:].strip())
    return releases


@lru_cache(maxsize=1)
def releases() -> list[dict]:
    return parse(PATH.read_text(encoding="utf-8")) if PATH.exists() else []
