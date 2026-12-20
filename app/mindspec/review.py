"""核对记录：需要人裁决的条目。

为什么单独一个文件，而不是塞进 `pending`：

- `pending` 是**算出来的**——refs + git diff 的结果，可以整体删除后重算。
- 冲突提案与「无法判断」是**写下来的**——Agent 读了代码给出的判断与依据，
  重算 pending 就会把它冲掉。写下来的东西不能放在会被覆盖的文件里。

所以 `review` 只由 `verify` / `resolve` 写入，`pending` 重算从不碰它。

裁决由人做。Agent 不要自己 `resolve`——那正是「替人做决定」。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .parser import escape, unescape

REVIEW_FILE = "review"

KIND_CONFLICT = "冲突"
KIND_UNKNOWN = "无法判断"
KIND_RESOLVED = "已裁决"
KINDS = (KIND_CONFLICT, KIND_UNKNOWN, KIND_RESOLVED)

# 各类条目允许的字段。冲突必须摆出两边说法与依据，否则裁决无从下手。
FIELDS: dict[str, tuple[str, ...]] = {
    KIND_CONFLICT: ("doc", "code", "evidence"),
    KIND_UNKNOWN: ("reason", "evidence"),
    KIND_RESOLVED: ("decision", "note", "doc", "code", "evidence", "reason"),
}

DECISIONS = ("adopt-code", "keep-doc")

HEADER = [
    "# 核对记录",
    "# 由 mind-spec verify / resolve 写入；pending 重算不会覆盖本文件。",
    "# 冲突与「无法判断」要由人裁决：mind-spec resolve <id> --decision adopt-code|keep-doc",
]


class ReviewError(RuntimeError):
    pass


@dataclass
class Entry:
    kind: str
    node_id: str
    at: str = ""
    by: str = ""
    fields: dict[str, str] = field(default_factory=dict)

    def render(self) -> list[str]:
        head = f"node #{self.node_id}"
        if self.at:
            head += f"  at={self.at}"
        if self.by:
            head += f"  by={quote_meta(self.by)}"
        lines = [head]
        for key, value in self.fields.items():
            lines.append(f'  {key} "{escape(value)}"')
        return lines


def quote_meta(value: str) -> str:
    return f'"{value}"' if (not value or any(c.isspace() for c in value)) else value


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def _check_value(key: str, value: str) -> str:
    if "\n" in value or "\r" in value:
        raise ReviewError(f"{key} 不能换行：一行一个字段")
    return value


def read(path: Path) -> dict[str, list[Entry]]:
    """读回全部条目，按小节分组。文件不存在返回空。"""
    out: dict[str, list[Entry]] = {kind: [] for kind in KINDS}
    if not path.is_file():
        return out

    kind = ""
    current: Entry | None = None
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line.startswith("## "):
            kind = line[3:].strip()
            current = None
            continue
        if line.startswith("node #"):
            rest = line[len("node #") :]
            parts = rest.split(None, 1)
            node_id = parts[0] if parts else ""
            meta: dict[str, str] = {}
            if len(parts) > 1:
                for token in parts[1].split():
                    if "=" not in token:
                        continue
                    key, value = token.split("=", 1)
                    if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
                        value = value[1:-1]
                    meta[key] = value
            current = Entry(
                kind=kind,
                node_id=node_id,
                at=meta.get("at", ""),
                by=meta.get("by", ""),
            )
            out.setdefault(kind, []).append(current)
            continue
        if current is not None and raw.startswith((" ", "\t")) and " " in line:
            key, _, value = line.partition(" ")
            value = value.strip()
            if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
                current.fields[key] = unescape(value[1:-1])

    return out


def render(entries: dict[str, list[Entry]]) -> str:
    lines = list(HEADER)
    for kind in KINDS:
        group = entries.get(kind) or []
        if not group:
            continue
        lines.append("")
        lines.append(f"## {kind}")
        for entry in group:
            lines.extend(entry.render())
    return "\n".join(lines) + "\n"


def write(path: Path, entries: dict[str, list[Entry]]) -> None:
    path.write_text(render(entries), encoding="utf-8")


def open_entries(entries: dict[str, list[Entry]], node_id: str) -> list[Entry]:
    """该节点还没裁决的条目（冲突 + 无法判断）。"""
    return [
        e
        for kind in (KIND_CONFLICT, KIND_UNKNOWN)
        for e in entries.get(kind, [])
        if e.node_id == node_id
    ]


def has_conflict(entries: dict[str, list[Entry]], node_id: str) -> bool:
    return any(e.node_id == node_id for e in entries.get(KIND_CONFLICT, []))


def record(
    entries: dict[str, list[Entry]],
    kind: str,
    node_id: str,
    *,
    by: str,
    fields: dict[str, str],
) -> Entry:
    """写入一条待裁决条目。同一节点同一类只保留最新一条。"""
    allowed = FIELDS[kind]
    unknown = [k for k in fields if k not in allowed]
    if unknown:
        raise ReviewError(f"{kind} 条目不支持字段 {', '.join(unknown)}（允许：{', '.join(allowed)}）")
    missing = [k for k in allowed if k not in fields or not fields[k].strip()]
    if missing:
        raise ReviewError(
            f"{kind} 条目必须写全 {', '.join(allowed)}；缺少：{', '.join(missing)}。"
            "没有依据的判断没法裁决。"
        )
    entry = Entry(
        kind=kind,
        node_id=node_id,
        at=now(),
        by=by,
        fields={k: _check_value(k, fields[k]) for k in allowed},
    )
    group = entries.setdefault(kind, [])
    for i, old in enumerate(group):
        if old.node_id == node_id:
            group[i] = entry
            break
    else:
        group.append(entry)
    return entry


def resolve(
    entries: dict[str, list[Entry]],
    node_id: str,
    *,
    decision: str,
    by: str,
    note: str = "",
) -> Entry:
    """把该节点所有未裁决条目归档到「已裁决」。不改文档，只记录人的决定。"""
    if decision not in DECISIONS:
        raise ReviewError(f"未知裁决 {decision!r}，允许：{', '.join(DECISIONS)}")
    pending = open_entries(entries, node_id)
    if not pending:
        raise ReviewError(f"#{node_id} 没有待裁决的条目")

    merged: dict[str, str] = {"decision": decision}
    for entry in pending:
        for key, value in entry.fields.items():
            merged.setdefault(key, value)
    if note:
        merged["note"] = _check_value("note", note)

    archived = Entry(kind=KIND_RESOLVED, node_id=node_id, at=now(), by=by, fields=merged)
    for kind in (KIND_CONFLICT, KIND_UNKNOWN):
        entries[kind] = [e for e in entries.get(kind, []) if e.node_id != node_id]
    entries.setdefault(KIND_RESOLVED, []).append(archived)
    return archived


def clear(entries: dict[str, list[Entry]], node_id: str) -> list[Entry]:
    """清掉该节点未裁决的条目，返回被清掉的那些。

    只在重新核对通过（agree）时用：新的核对结论取代旧的疑问。
    冲突不在此列——冲突必须先由人裁决。
    """
    removed = [e for e in entries.get(KIND_UNKNOWN, []) if e.node_id == node_id]
    entries[KIND_UNKNOWN] = [e for e in entries.get(KIND_UNKNOWN, []) if e.node_id != node_id]
    return removed


def rename_ids(entries: dict[str, list[Entry]], mapping: dict[str, str]) -> bool:
    """节点改 id 后同步记录里的 id，避免未裁决条目指向一个不存在的节点。"""
    touched = False
    for group in entries.values():
        for entry in group:
            new = mapping.get(entry.node_id)
            if new:
                entry.node_id = new
                touched = True
    return touched
