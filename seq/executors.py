"""Parse `List Executor` output into executor descriptions for the target picker."""

from __future__ import annotations

import re
from dataclasses import dataclass

LINE_RE = re.compile(r"^Exec\s+(\d+\.\d+)\s+No\.=\S+\s+Name=(.*?)\s+Sequence=(?:Seq\s+(\d+)|\S+)")


@dataclass
class ExecutorInfo:
    exec: str
    name: str
    sequence: int | None


def parse_list(lines: list[str]) -> list[ExecutorInfo]:
    out: list[ExecutorInfo] = []
    seen: set[str] = set()
    for line in lines:
        m = LINE_RE.match(line.strip())
        if not m or m.group(1) in seen:
            continue
        seen.add(m.group(1))
        seq = int(m.group(3)) if m.group(3) else None
        out.append(ExecutorInfo(exec=m.group(1), name=m.group(2).strip(), sequence=seq))
    out.sort(key=lambda e: tuple(int(x) for x in e.exec.split(".")))
    return out
