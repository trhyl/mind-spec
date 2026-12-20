"""加载整个 `mind-spec/` 目录，跨文件按 id 合并，并做校验。

入口文件只放骨架（产物节点 + 界面单元与能力清单），分片文件放同一节点的详情子树；
两边用同一个 #id 衔接，合并后得到完整的树。
"""

from __future__ import annotations

from pathlib import Path

from .model import (
    ERROR,
    WARNING,
    Issue,
    Node,
    TYPES,
    allowed_children,
    known_fields,
)
from .parser import escape, parse_text, render_head

DOC_DIR_NAME = "mind-spec"
SUFFIX = ".mspec"
# 入口文件必须最先加载：它定义骨架，分片只补详情。
ENTRY_STEM = "index"
ENTRY_FILE = f"{ENTRY_STEM}{SUFFIX}"
# pending 是算出来的（可整体丢弃重算），review 是写下来的（会被 verify 覆盖），
# 两者都不是结构文档，不参与解析。
SKIP_STEMS = {"pending", "review"}
PENDING_FILE = "pending"
REVIEW_FILE = "review"


class Document:
    """一个项目的完整产品结构文档。"""

    def __init__(self) -> None:
        self.nodes: dict[str, Node] = {}
        self.roots: list[Node] = []
        self.issues: list[Issue] = []
        self.spec_dir: Path | None = None
        # 从 pending 文件读来的核对状态：id -> 原因。
        self.flagged: dict[str, str] = {}
        # 从 review 文件读来的待裁决条目：id -> 原因。
        self.conflicts: dict[str, str] = {}
        self.unknown: dict[str, str] = {}
        self.parents: dict[str, str] = {}
        self._files: dict[str, set[str]] = {}

    # ---------------------------------------------------------------- 分级

    @property
    def errors(self) -> list[Issue]:
        """结构层不成立的问题。存在即代表文档读不顺，写入必须先修好。"""
        return [i for i in self.issues if i.is_error]

    @property
    def warnings(self) -> list[Issue]:
        """读到了本工具不认识的东西，但原样保留了。文档仍然可用。"""
        return [i for i in self.issues if not i.is_error]

    # ---------------------------------------------------------------- 加载

    @classmethod
    def load(cls, repo: str | Path, spec_dir: str | Path | None = None) -> "Document":
        doc = cls()
        folder = Path(spec_dir) if spec_dir else Path(repo) / DOC_DIR_NAME
        doc.spec_dir = folder
        if not folder.is_dir():
            doc.issues.append(Issue(str(folder), 0, "找不到 mind-spec/ 目录"))
            return doc

        paths = [p for p in folder.glob(f"*{SUFFIX}") if p.stem not in SKIP_STEMS]
        if not any(p.stem == ENTRY_STEM for p in paths):
            doc.issues.append(Issue(DOC_DIR_NAME, 0, f"缺少入口文件 {ENTRY_FILE}"))
        # 入口在前，其余按文件名排序，保证加载顺序不影响树形。
        paths.sort(key=lambda p: (p.stem != ENTRY_STEM, p.stem))

        for path in paths:
            roots, issues = parse_text(path.read_text(encoding="utf-8"), path.name)
            doc.issues.extend(issues)
            for root in roots:
                doc._merge(root)

        doc.flagged = read_pending(folder / PENDING_FILE)
        doc.conflicts, doc.unknown = read_review(folder / REVIEW_FILE)
        doc.check()
        return doc

    def _merge(self, node: Node) -> None:
        if not node.id:
            # id 缺失已在解析阶段报错；仍然挂进树里，保住结构。
            if node.parent_type is None:
                self.roots.append(node)
            for child in node.children:
                self._merge(child)
            return

        files = self._files.setdefault(node.id, set())
        existing = self.nodes.get(node.id)

        if existing is None:
            if (
                node.parent_type is None
                and node.file != ENTRY_FILE
                and node.type != "constraint"
            ):
                # 不认识的类型无从判断它该不该在入口声明，只提示；认识的类型照旧报错。
                level = WARNING if node.type not in TYPES else ERROR
                self.issues.append(
                    Issue(
                        node.file,
                        node.line,
                        f"顶格节点 #{node.id} 在入口 {ENTRY_FILE} 里没有声明，"
                        "它会成为独立顶层；确认是否应在入口里声明",
                        level,
                    )
                )
            self.nodes[node.id] = node
            files.add(node.file)
            if node.parent_type is None:
                self.roots.append(node)
            for child in node.children:
                self._merge(child)
            return

        if node.file in files:
            self.issues.append(
                Issue(node.file, node.line, f"id #{node.id} 在同一文件里重复出现")
            )
        files.add(node.file)
        self._merge_into(existing, node)
        for child in node.children:
            self._merge(child)

    def _merge_into(self, base: Node, other: Node) -> None:
        """把分片里的节点并进入口里的同名节点。冲突一律报告，不静默取舍。"""
        if other.type != base.type:
            self.issues.append(
                Issue(
                    other.file,
                    other.line,
                    f"#{base.id} 类型不一致：{base.file} 是 {base.type}，这里是 {other.type}",
                )
            )
        if other.name != base.name:
            self.issues.append(
                Issue(
                    other.file,
                    other.line,
                    f"#{base.id} 名称不一致：{base.file} 是 {base.name!r}，这里是 {other.name!r}",
                )
            )
        for key, value in other.fields.items():
            if key in base.fields and base.fields[key] != value:
                self.issues.append(
                    Issue(
                        other.file,
                        other.line,
                        f"#{base.id} 的字段 {key} 与 {base.file} 冲突："
                        f"{base.fields[key]!r} / {value!r}",
                    )
                )
            base.fields[key] = value
        for target in other.links:
            if target not in base.links:
                base.links.append(target)
        # 顺序也要并：不认识的写法必须留在原位，否则写回时会挪位。
        for item in other.tail:
            if item not in base.tail:
                base.tail.append(item)
        if other.desc is not None:
            if base.desc is not None and base.desc != other.desc:
                self.issues.append(
                    Issue(
                        other.file,
                        other.line,
                        f"#{base.id} 的 desc 与 {base.file} 冲突",
                    )
                )
            base.desc = other.desc
        base.children.extend(other.children)

    # ---------------------------------------------------------------- 校验

    def check(self) -> None:
        """重新确定父子类型，再校验字段白名单、类型嵌套与引用可解析性。

        白名单只约束写入侧：读到不认识的字段或类型，报提示而不是错误，
        文档照常可用——新版工具写出的文档，旧版工具必须读得动。
        """
        self.parents = {}
        for root in self.roots:
            for node in root.walk():
                for child in node.children:
                    child.parent_type = node.type
                    self.parents[child.id] = node.id

        for root in self.roots:
            for node in root.walk():
                allowed_fields = known_fields(node.type)
                if allowed_fields is not None:
                    for key in node.fields:
                        if key not in allowed_fields:
                            hint = ", ".join(sorted(allowed_fields)) or "无"
                            self.issues.append(
                                Issue(
                                    node.file,
                                    node.line,
                                    f"{node.type} 不支持字段 {key}（允许：{hint}）；"
                                    "已原样保留，但写入侧不接受它",
                                    WARNING,
                                )
                            )

                # 类型嵌套：父子任一侧不认识就跳过——不知道规则不等于不合法。
                if node.parent_type is not None:
                    allowed = allowed_children(node.parent_type)
                    if allowed is not None and node.type in TYPES:
                        if node.type not in allowed:
                            hint = ", ".join(sorted(allowed)) or "无"
                            self.issues.append(
                                Issue(
                                    node.file,
                                    node.line,
                                    f"{node.parent_type} 下不能放 {node.type}（允许：{hint}）",
                                )
                            )

                for target in node.links:
                    if target not in self.nodes:
                        self.issues.append(
                            Issue(node.file, node.line, f"引用 #{target} 不存在")
                        )

    # ---------------------------------------------------------------- 查询

    def all_nodes(self) -> list[Node]:
        result: list[Node] = []
        for root in self.roots:
            result.extend(root.walk())
        return result

    def backlinks(self, node_id: str) -> list[Node]:
        """谁引用了这个节点。"""
        return [n for n in self.all_nodes() if node_id in n.links]

    def status(self, node: Node) -> str:
        """状态是派生量，不存字段。

        判定顺序：冲突 → 待核对（pending 或 review）→ 有 refs 的看 verified →
        没有 refs 的跟随最近的、带 refs 的祖先 → 都没有就是「未绑定」。

        「跟随祖先」是必要的：一个元素节点自己没绑代码，它靠所属页面被失效检测覆盖；
        页面变脏时它不可能还是「已核对」。而既没绑代码、也没有带 refs 的祖先的节点
        （约束、产物），失效检测根本管不到它——那必须说出来，不能混进「已核对」。
        """
        if node.id in self.conflicts:
            return "冲突"
        if node.id in self.flagged or node.id in self.unknown:
            return "待核对"
        if node.fields.get("refs"):
            return "已核对" if node.fields.get("verified") else "待核对"
        anchor = self.nearest_bound(node.id)
        if anchor is None:
            return "未绑定"
        return self.status(anchor)

    def nearest_bound(self, node_id: str) -> Node | None:
        """最近的、带 refs 的祖先。没有则返回 None。"""
        seen: set[str] = set()
        current = self.parents.get(node_id)
        while current and current not in seen:
            seen.add(current)
            node = self.nodes.get(current)
            if node is None:
                return None
            if node.fields.get("refs"):
                return node
            current = self.parents.get(current)
        return None

    def reason(self, node: Node) -> str:
        """为什么是这个状态。给人看原因，不只给一个红点。"""
        if node.id in self.conflicts:
            return self.conflicts[node.id]
        if node.id in self.unknown:
            return self.unknown[node.id]
        if node.id in self.flagged:
            return self.flagged[node.id]
        if node.fields.get("refs"):
            if node.fields.get("verified"):
                who = node.fields.get("verified_by")
                return f"核对于 {node.fields['verified']}" + (f"，执行者 {who}" if who else "")
            return "从未核对"
        anchor = self.nearest_bound(node.id)
        if anchor is None:
            return "没有 refs，也没有带 refs 的祖先：失效检测覆盖不到它"
        return f"自身没有 refs，跟随 #{anchor.id}：{self.reason(anchor)}"


# -------------------------------------------------------------------- pending


def read_pending(path: Path) -> dict[str, str]:
    """从 pending 文件读回核对状态：节点 id -> 所属小节。

    条目以 `node #id` 开头，所属小节由最近的 `## 标题` 决定。
    """
    flagged: dict[str, str] = {}
    if not path.is_file():
        return flagged

    section = ""
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line.startswith("## "):
            section = line[3:].strip()
            continue
        if not line.startswith("node #"):
            continue
        rest = line[len("node #") :]
        node_id = rest.split()[0] if rest.split() else ""
        if node_id:
            flagged[node_id] = section or "待核对"
    return flagged


def read_review(path: Path) -> tuple[dict[str, str], dict[str, str]]:
    """从 review 文件读回待裁决条目：冲突 id -> 摘要，无法判断 id -> 摘要。"""
    from . import review

    entries = review.read(path)
    conflicts = {e.node_id: _summarise(e) for e in entries.get(review.KIND_CONFLICT, [])}
    unknown = {e.node_id: _summarise(e) for e in entries.get(review.KIND_UNKNOWN, [])}
    return conflicts, unknown


def _summarise(entry) -> str:
    for key in ("doc", "code", "reason", "evidence"):
        value = entry.fields.get(key)
        if value:
            return f"{key}：{value}"
    return entry.kind


# -------------------------------------------------------------------- 渲染


def render(node: Node, indent: int = 0) -> list[str]:
    """把节点子树渲染回大纲格式。show 命令用它输出，格式与源文件一致。

    不认识的写法按 Node.tail 逐字吐回，位置不变——渲染结果再喂回解析器，
    必须得到同一棵树。
    """
    lines = [render_head(indent, node.type, node.name, node.id, node.fields, node.links, node.tail)]
    if node.desc is not None:
        lines.append(f"{' ' * (indent + 2)}desc \"{escape(node.desc)}\"")
    for child in node.children:
        lines.extend(render(child, indent + 2))
    return lines
