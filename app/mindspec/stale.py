"""失效检测：按 refs + verified + git diff 算出哪些节点可能过期。

verified 存 commit sha，不存日期。日期粒度会把同一个文件同一天的多次提交
重复计入——在实测仓库里这占了 40.3% 的（文件 × 提交）对。

refs 只绑节点自己直接用的文件，不绑共享基础层。把 import 依赖闭包也绑上，
漏报几乎不变，但每次提交要核对的节点数从均值 1.3 涨到 4.4、p90 从 4 涨到 11，
清单因此失去意义。残留的漏报由「未被任何节点覆盖的改动」一节兜住。

「未覆盖改动」只在文档声明的 scope 内统计（product 节点的 scope 字段）。
没声明 scope 时不做路径过滤——宁可多列，也不靠猜哪些路径算产品代码。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import git
from .document import Document
from .model import TYPES, Node


def refs_of(node: Node) -> list[str]:
    raw = node.fields.get("refs", "")
    return [p.strip() for p in raw.split(",") if p.strip()]


def scopes_of(doc: Document) -> list[str]:
    """文档声明的代码范围：product 节点的 scope 字段，逗号分隔的路径前缀。"""
    out: list[str] = []
    for node in doc.nodes.values():
        if node.type != "product":
            continue
        raw = node.fields.get("scope", "")
        out.extend(p.strip() for p in raw.split(",") if p.strip())
    return out


def _in_scope(path: str, scopes: list[str]) -> bool:
    """没声明 scope 时一律算在内（不过滤）。"""
    if not scopes:
        return True
    return any(path.startswith(prefix) for prefix in scopes)


@dataclass
class StaleReport:
    baseline: str | None = None
    # 基准落后 HEAD 多少个提交。积压越多，精准检测越接近全量核对，要让人看得见。
    behind: int | None = None
    never: list[Node] = field(default_factory=list)
    changed: list[tuple[Node, int, str]] = field(default_factory=list)
    broken: list[tuple[Node, list[str]]] = field(default_factory=list)
    uncovered: list[tuple[str, int]] = field(default_factory=list)
    dirty: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    # 本工具不认识的类型：能检出它变了，但写不回结论（写入侧拒绝）。
    # 放进待核对清单会让人以为核完就能归零，所以单列一节说明。
    alien: list[tuple[Node, str]] = field(default_factory=list)

    def flagged(self) -> dict[str, str]:
        """节点 id -> 原因。只含本工具能核对的节点。"""
        out: dict[str, str] = {}
        for node in self.never:
            out[node.id] = "从未核对"
        for node, count, _ in self.changed:
            out[node.id] = f"代码已变更（{count} 次提交）"
        for node, missing in self.broken:
            out[node.id] = f"refs 失效（{len(missing)} 个文件不存在）"
        return out


def _distance(repo: Path, sha: str) -> int:
    try:
        return int(git.run(repo, "rev-list", "--count", f"{sha}..HEAD").strip() or 0)
    except git.GitError:
        return 0


def analyse(doc: Document, repo: Path, since: str | None = None) -> StaleReport:
    report = StaleReport()
    if not git.is_repo(repo):
        report.notes.append("不是 git 仓库，无法做失效检测")
        return report

    all_refs: set[str] = set()
    verified: list[str] = []

    for node in doc.nodes.values():
        paths = refs_of(node)
        if not paths:
            continue
        all_refs.update(paths)

        missing = [p for p in paths if not git.exists_at_head(repo, p)]

        # 不认识的类型：能检出它变了，但写不回结论。单列一节，
        # 免得清单看起来「核完就能归零」而实际永远归不了零。
        if node.type not in TYPES:
            if missing:
                why = f"refs 失效（{len(missing)} 个文件不存在）"
            elif not node.fields.get("verified"):
                why = "从未核对"
            else:
                base = git.resolve(repo, node.fields["verified"])
                if base is not None and set(git.changed_files(repo, base)) & set(paths):
                    why = "代码已变更"
                else:
                    why = "无需核对"
            report.alien.append((node, why))
            continue

        if missing:
            report.broken.append((node, missing))

        raw = node.fields.get("verified")
        if not raw:
            report.never.append(node)
            continue
        base = git.resolve(repo, raw)
        if base is None:
            report.notes.append(f"#{node.id} 的 verified={raw} 在仓库里找不到，按从未核对处理")
            report.never.append(node)
            continue

        verified.append(base)
        if set(git.changed_files(repo, base)) & set(paths):
            count = git.count_commits_touching(repo, base, paths)
            latest = (git.commits_touching(repo, base, paths, limit=1) or [""])[0]
            report.changed.append((node, count, latest))

    # 「未覆盖改动」的基准：显式指定，否则取最旧的 verified。
    if since:
        report.baseline = git.resolve(repo, since)
        if report.baseline is None:
            report.notes.append(f"--since {since} 在仓库里找不到")
    elif verified:
        report.baseline = max(verified, key=lambda sha: _distance(repo, sha))

    scopes = scopes_of(doc)
    if report.baseline:
        report.behind = _distance(repo, report.baseline)
        changed = git.changed_files(repo, report.baseline)
        for path in changed:
            if path in all_refs or not _in_scope(path, scopes):
                continue
            if not git.exists_at_head(repo, path):
                continue
            count = git.count_commits_touching(repo, report.baseline, [path])
            report.uncovered.append((path, count))
        report.uncovered.sort(key=lambda item: (-item[1], item[0]))

    report.dirty = [
        p for p in git.dirty_files(repo) if p in all_refs or _in_scope(p, scopes)
    ]
    return report


def render(report: StaleReport, repo: Path) -> str:
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    lines = [
        "# 待核对清单",
        f"# 生成于 {stamp} · 仓库 {repo.name}",
        "# 本文件由 mind-spec pending 生成，可整体删除后重算。",
    ]
    if report.baseline and report.behind is not None:
        lines.append(f"# 基准 {report.baseline[:7]}，已落后 {report.behind} 个提交")
        if report.behind > 10:
            lines.append(
                "# 积压超过约 10 个提交后，精准检测会退化成接近全量核对；"
                "建议尽早核对。"
            )
    lines.append("")

    def section(title: str) -> None:
        lines.append(f"## {title}")

    if report.never:
        section("从未核对")
        for node in report.never:
            lines.append(f"node #{node.id}  {node.type}  {node.name}")
        lines.append("")

    if report.changed:
        section("代码已变更")
        for node, count, latest in report.changed:
            paths = ",".join(refs_of(node))
            lines.append(
                f"node #{node.id}  {node.type}  {node.name}  refs={paths}  "
                f"{count} 次提交，最近 {latest}"
            )
        lines.append("")

    if report.broken:
        section("refs 失效")
        for node, missing in report.broken:
            lines.append(f"node #{node.id}  缺失文件：{', '.join(missing)}")
        lines.append("")

    if report.alien:
        section("本工具不认识的类型")
        lines.append("# 这些节点的类型本工具不认识：能检出它变了，但写不回核对结论。")
        lines.append("# 不要去核对它们——升级工具后再处理。")
        for node, why in report.alien:
            lines.append(f"node #{node.id}  {node.type}  {node.name}  {why}")
        lines.append("")

    if report.uncovered:
        section("未被任何节点覆盖的改动")
        lines.append("# 这些文件不在任何节点的 refs 里，改动不会让节点自动变脏。")
        lines.append("# 核对时请判断它们是否影响某个节点；影响的话补进该节点的 refs。")
        lines.append("# 范围由 product 节点的 scope 字段决定；没声明 scope 时不做过滤。")
        for path, count in report.uncovered:
            lines.append(f"file {path}  {count} 次提交")
        lines.append("")

    if report.dirty:
        section("工作区未提交改动")
        lines.append("# 尚未提交，无法用 commit sha 定位，核对前先确认这些改动。")
        for path in report.dirty:
            lines.append(f"file {path}")
        lines.append("")

    for note in report.notes:
        lines.append(f"# 注意：{note}")

    if not (report.never or report.changed or report.broken or report.alien):
        lines.append("# 没有需要核对的节点。")
    return "\n".join(lines) + "\n"
