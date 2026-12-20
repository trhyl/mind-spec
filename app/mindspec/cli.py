"""mind-spec 命令行。

Agent 的唯一入口：不做文本解析、不做文本写入，只调这里。
结构层（缩进、类型、id、父子关系、引用、key=value）只能经由 add / set / move / rm 改动；
描述层（desc 引号内的文字）可以由人直接手改。

写入命令的共同约束：
- 文档当前必须零校验问题，否则拒绝写入
- 改动先在临时目录重新校验，不通过就整体放弃，真实文件不动
- 只动目标行，不重排无关内容
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from . import git, review, stale, writer
from .document import DOC_DIR_NAME, ENTRY_FILE, SUFFIX, Document, render
from .model import SUPPORTED_FORMAT_VERSION


class CliError(RuntimeError):
    pass


def _spec_dir(args: argparse.Namespace) -> Path:
    return Path(args.spec) if args.spec else Path(args.repo) / DOC_DIR_NAME


def _load(args: argparse.Namespace) -> Document:
    return Document.load(Path(args.repo), args.spec)


def _warn(doc: Document) -> None:
    """把问题打出来。error 与 warning 分开标注——warning 不代表文档不可用。"""
    for issue in doc.errors:
        print(f"错误：{issue}", file=sys.stderr)
    for issue in doc.warnings:
        print(f"提示：{issue}", file=sys.stderr)


def _pairs(values: list[str] | None, what: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in values or []:
        if "=" not in raw:
            raise CliError(f"{what} 要写成 key=value，实际是 {raw!r}")
        key, value = raw.split("=", 1)
        out[key.strip()] = value
    return out


def _who(by: str | None) -> str:
    who = by or os.environ.get("MINDSPEC_BY") or ""
    if not who:
        print(
            "警告：没有记录核对执行者（--by 或环境变量 MINDSPEC_BY），"
            "已写成「未署名」；人据此判断该不该信这条结论。",
            file=sys.stderr,
        )
        return "未署名"
    return who


# ---------------------------------------------------------------- 初始化


def cmd_init(args: argparse.Namespace) -> int:
    """建出文档目录与空入口。

    没有这条命令，初始化会卡在第一步：写入要求文档零错误，而空目录缺入口文件
    本身就是错误。Agent 不该为了绕过它去手写文件。
    """
    spec_dir = _spec_dir(args)
    entry = spec_dir / ENTRY_FILE
    if spec_dir.exists() and any(spec_dir.glob(f"*{SUFFIX}")):
        raise CliError(f"{spec_dir} 里已经有文档了；补节点用 add / set，不要重新初始化")

    spec_dir.mkdir(parents=True, exist_ok=True)
    entry.write_text(
        "# mind-spec 入口骨架\n"
        "# 只放骨架：产物节点 + 界面单元与能力清单。区域与元素细节写在各分片里，\n"
        "# 两边用同一个 #id 衔接。\n"
        f"#!mind-spec {SUPPORTED_FORMAT_VERSION}\n",
        encoding="utf-8",
    )
    print(f"已创建 {entry}")
    print("接下来用 mind-spec add 写产物节点；写完骨架先给人确认，再补细节。")
    return 0


# ---------------------------------------------------------------- 只读命令


def cmd_check(args: argparse.Namespace) -> int:
    doc = _load(args)
    for issue in doc.errors:
        print(f"错误  {issue}")
    for issue in doc.warnings:
        print(f"提示  {issue}")

    if doc.errors:
        print(f"\n{len(doc.errors)} 个错误，{len(doc.warnings)} 个提示")
        return 1
    if doc.warnings and args.strict:
        print(f"\n0 个错误，{len(doc.warnings)} 个提示（--strict：提示也算不通过）")
        return 1
    tail = f"，{len(doc.warnings)} 个提示（原样保留，不影响使用）" if doc.warnings else ""
    print(f"通过：{len(doc.nodes)} 个节点，{len(doc.roots)} 个顶层{tail}")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    doc = _load(args)
    _warn(doc)
    nodes = doc.all_nodes()
    if args.type:
        nodes = [n for n in nodes if n.type == args.type]
    if args.status:
        nodes = [n for n in nodes if doc.status(n) == args.status]
    for node in nodes:
        print(f"{node.id:<22} {node.type:<11} {doc.status(node):<4} {node.name}")
    print(f"{len(nodes)} 个节点", file=sys.stderr)
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    doc = _load(args)
    _warn(doc)
    node = doc.nodes.get(args.id)
    if node is None:
        print(f"找不到节点 #{args.id}", file=sys.stderr)
        return 1
    print("\n".join(render(node)))

    print()
    print(f"状态：{doc.status(node)}（{doc.reason(node)}）")
    back = doc.backlinks(args.id)
    if back:
        print(f"被 {len(back)} 处引用：")
        for other in back:
            print(f"  {other.id}  {other.type}  {other.name}")
    if node.fields.get("refs"):
        print(f"refs：{node.fields['refs']}")
    return 0


def cmd_pending(args: argparse.Namespace) -> int:
    doc = _load(args)
    _warn(doc)
    repo = Path(args.repo)
    report = stale.analyse(doc, repo, args.since)
    text = stale.render(report, repo)

    flagged = report.flagged()
    print(f"从未核对          {len(report.never)}")
    print(f"代码已变更        {len(report.changed)}")
    print(f"refs 失效         {len(report.broken)}")
    print(f"未覆盖的改动文件  {len(report.uncovered)}")
    print(f"工作区未提交改动  {len(report.dirty)}")
    if report.alien:
        print(f"不认识的类型      {len(report.alien)}（能检出变更，但本工具写不回结论）")
    if report.behind is not None:
        print(f"基准已落后        {report.behind} 个提交")
    for note in report.notes:
        print(f"注意：{note}", file=sys.stderr)

    if args.dry_run:
        print()
        print(text, end="")
        return 0

    out = Path(args.out) if args.out else (doc.spec_dir or repo) / "pending"
    out.write_text(text, encoding="utf-8")
    print(f"\n已写入 {out}（{len(flagged)} 个节点待核对）")
    return 0


# ---------------------------------------------------------------- 写入命令


def _report(changed: list[str], spec_dir: Path) -> None:
    if not changed:
        print("没有内容变化")
        return
    for name in changed:
        print(f"已写入 {spec_dir / name}")


def _sync_review(spec_dir: Path, rename: dict[str, str]) -> None:
    if not rename:
        return
    path = spec_dir / review.REVIEW_FILE
    if not path.is_file():
        return
    entries = review.read(path)
    if review.rename_ids(entries, rename):
        review.write(path, entries)
        print(f"已同步 {path.name} 里的节点 id")


def cmd_add(args: argparse.Namespace) -> int:
    spec_dir = _spec_dir(args)
    fields = _pairs(args.field, "--field")
    changed, _ = writer.apply(
        spec_dir,
        lambda sheet: sheet.add(
            node_id=args.id,
            typ=args.type,
            name=args.name,
            parent_id=args.under,
            fields=fields,
            links=args.link,
            desc=args.desc,
            before=args.before,
            after=args.after,
            file=args.file,
        ),
    )
    _report(changed, spec_dir)
    print(f"已新增 #{args.id}（{args.type} {args.name}），状态为待核对")
    return 0


def cmd_set(args: argparse.Namespace) -> int:
    spec_dir = _spec_dir(args)
    fields = _pairs(args.field, "--field")
    changed, rename = writer.apply(
        spec_dir,
        lambda sheet: sheet.update(
            args.id,
            name=args.name,
            typ=args.type,
            new_id=args.new_id,
            cascade=args.cascade,
            set_fields=fields,
            unset_fields=args.unset,
            add_links=args.link,
            remove_links=args.unlink,
            desc=args.desc,
            clear_desc=args.clear_desc,
            file=args.file,
        ),
    )
    _report(changed, spec_dir)
    if rename:
        _sync_review(spec_dir, rename)
        print(f"id 已改：{', '.join(f'#{o} → #{n}' for o, n in rename.items())}")
        print("提示：pending 是算出来的，重跑 mind-spec pending 即可刷新")
    return 0


def cmd_move(args: argparse.Namespace) -> int:
    spec_dir = _spec_dir(args)
    changed, _ = writer.apply(
        spec_dir,
        lambda sheet: sheet.move(
            args.id, under=args.under, before=args.before, after=args.after, file=args.file
        ),
    )
    _report(changed, spec_dir)
    print(f"已把 #{args.id} 移到 #{args.under} 下")
    return 0


def cmd_rm(args: argparse.Namespace) -> int:
    spec_dir = _spec_dir(args)
    changed, _ = writer.apply(spec_dir, lambda sheet: sheet.remove(args.id))
    _report(changed, spec_dir)
    print(f"已删除 #{args.id} 及其子树")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    spec_dir = _spec_dir(args)
    repo = Path(args.repo)
    doc = Document.load(repo, spec_dir)
    if doc.errors:
        for issue in doc.errors:
            print(issue, file=sys.stderr)
        raise CliError("文档当前有校验错误，先修到零错误再核对")
    _warn(doc)
    node = doc.nodes.get(args.id)
    if node is None:
        raise CliError(f"找不到节点 #{args.id}")

    path = spec_dir / review.REVIEW_FILE
    entries = review.read(path)
    by = _who(args.by)

    if args.result == "agree":
        if review.has_conflict(entries, args.id):
            raise CliError(
                f"#{args.id} 有未裁决的冲突，Agent 不能自己判定为一致。"
                "先由人裁决：mind-spec resolve <id> --decision adopt-code|keep-doc"
            )
        if not git.is_repo(repo):
            raise CliError("不是 git 仓库，无法确定核对基准 commit")
        refs = stale.refs_of(node)
        anchor = doc.nearest_bound(args.id)
        if not refs and anchor is None:
            raise CliError(
                f"#{args.id} 没有 refs，也没有带 refs 的祖先，无从核对。"
                "先补 refs：mind-spec set <id> --field refs=<代码路径>"
            )
        if not refs:
            print(
                f"提示：#{args.id} 自身没有 refs，状态跟随 #{anchor.id}；"
                "只有它的代码变更才会让它重新变脏。",
                file=sys.stderr,
            )
        dirty = set(git.dirty_files(repo)) & set(refs)
        if dirty and not args.allow_dirty:
            raise CliError(
                "refs 指向的文件有未提交改动：\n"
                + "\n".join(f"  {p}" for p in sorted(dirty))
                + "\n写入 HEAD sha 会让核对结论指向一个不含这些改动的提交。"
                "先提交，或确认后加 --allow-dirty。"
            )
        sha = git.head_sha(repo)

        changed, _ = writer.apply(
            spec_dir,
            lambda sheet: sheet.update(
                args.id,
                set_fields={"verified": sha, "verified_by": by},
                prefer=lambda n: "refs" in n.fields,
            ),
        )
        cleared = review.clear(entries, args.id)
        if cleared:
            review.write(path, entries)
        _report(changed, spec_dir)
        print(f"#{args.id} 已核对通过，verified={sha}（执行者 {by}）")
        if cleared:
            print(f"已清掉 {len(cleared)} 条「无法判断」记录")
        return 0

    if args.result == "conflict":
        entry = review.record(
            entries,
            review.KIND_CONFLICT,
            args.id,
            by=by,
            fields={"doc": args.doc or "", "code": args.code or "", "evidence": args.evidence or ""},
        )
        review.write(path, entries)
        print(f"已记录冲突提案（{entry.at}，执行者 {by}），文档未改动。")
        print("等 人裁决：mind-spec resolve <id> --decision adopt-code|keep-doc")
        return 0

    entry = review.record(
        entries,
        review.KIND_UNKNOWN,
        args.id,
        by=by,
        fields={"reason": args.reason or "", "evidence": args.evidence or ""},
    )
    review.write(path, entries)
    print(f"已记录「无法判断」（{entry.at}，执行者 {by}），节点保持待核对。")
    print("无法判断是一等公民：宁可留着，不要编一个「一致」出来。")
    return 0


def cmd_resolve(args: argparse.Namespace) -> int:
    spec_dir = _spec_dir(args)
    doc = Document.load(Path(args.repo), spec_dir)
    if args.id not in doc.nodes:
        raise CliError(f"找不到节点 #{args.id}")

    path = spec_dir / review.REVIEW_FILE
    entries = review.read(path)
    by = _who(args.by)
    archived = review.resolve(entries, args.id, decision=args.decision, by=by, note=args.note or "")
    review.write(path, entries)

    print(f"已裁决 #{args.id}：{args.decision}（{archived.at}，裁决人 {by}）")
    if args.decision == "adopt-code":
        print("文档需要改成代码的样子：用 mind-spec set 改，或手改 desc，然后重新核对。")
    else:
        print("文档保留。可以重新核对：mind-spec verify <id> --result agree")
    return 0


# ---------------------------------------------------------------- 参数


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("repo", nargs="?", default=".", help="仓库路径")
    common.add_argument(
        "--spec", help="文档目录，默认为 <repo>/mind-spec；用于在不写入业务仓库的情况下试跑"
    )

    # 需要「id 在前、repo 在后」的命令单独声明，避免 repo 抢走第一个位置参数。
    def with_id(sub, name: str, help_text: str):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("id", help="节点 id，不带 #")
        p.add_argument("repo", nargs="?", default=".", help="仓库路径")
        p.add_argument(
            "--spec", help="文档目录，默认为 <repo>/mind-spec；用于在不写入业务仓库的情况下试跑"
        )
        return p

    parser = argparse.ArgumentParser(prog="mind-spec", description="产品结构文档工具")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser(
        "init", parents=[common], help="创建文档目录与空入口（首次初始化用）"
    ).set_defaults(func=cmd_init)

    check_parser = sub.add_parser(
        "check", parents=[common], help="校验格式与引用完整性；报行号，不自动修复"
    )
    check_parser.add_argument(
        "--strict",
        action="store_true",
        help="把提示也算作不通过（用于要求零未知内容的场景）",
    )
    check_parser.set_defaults(func=cmd_check)

    list_parser = sub.add_parser("list", parents=[common], help="列出节点")
    list_parser.add_argument("--type", help="按类型筛选")
    list_parser.add_argument("--status", help="按状态筛选：待核对 / 已核对 / 冲突 / 未绑定")
    list_parser.set_defaults(func=cmd_list)

    with_id(sub, "show", "打印某节点的完整子树").set_defaults(func=cmd_show)

    pending_parser = sub.add_parser(
        "pending", parents=[common], help="按 refs + verified + git diff 生成待核对清单"
    )
    pending_parser.add_argument("--since", help="未覆盖改动的基准 revision")
    pending_parser.add_argument("--out", help="输出路径，默认为文档目录下的 pending")
    pending_parser.add_argument("--dry-run", action="store_true", help="只打印，不写文件")
    pending_parser.set_defaults(func=cmd_pending)

    add_parser = sub.add_parser(
        "add", parents=[common], help="新增节点（结构层写入）"
    )
    add_parser.add_argument("--id", required=True, help="新节点 id，不带 #")
    add_parser.add_argument("--type", required=True, help="节点类型")
    add_parser.add_argument("--name", required=True, help="节点名称")
    add_parser.add_argument("--under", help="父节点 id；不给则顶格")
    add_parser.add_argument("--field", action="append", help="字段 key=value，可重复")
    add_parser.add_argument("--link", action="append", help="引用 #id，可重复")
    add_parser.add_argument("--desc", help="自由描述，一行")
    add_parser.add_argument("--before", help="插到这个兄弟节点之前")
    add_parser.add_argument("--after", help="插到这个兄弟节点之后")
    add_parser.add_argument("--file", help="写进哪个文件，默认按规则选")
    add_parser.set_defaults(func=cmd_add)

    set_parser = with_id(sub, "set", "改节点（结构层写入）")
    set_parser.add_argument("--name", help="改名称")
    set_parser.add_argument("--type", help="改类型")
    set_parser.add_argument("--new-id", help="改 id，并同步所有引用")
    set_parser.add_argument(
        "--cascade", action="store_true", help="改 id 时连子节点的 id 前缀一起改"
    )
    set_parser.add_argument("--field", action="append", help="设置字段 key=value，可重复")
    set_parser.add_argument("--unset", action="append", help="删除字段 key，可重复")
    set_parser.add_argument("--link", action="append", help="加引用 #id，可重复")
    set_parser.add_argument("--unlink", action="append", help="去引用 #id，可重复")
    set_parser.add_argument("--desc", help="设置描述")
    set_parser.add_argument("--clear-desc", action="store_true", help="删除描述")
    set_parser.add_argument("--file", help="改哪一处出现，默认按规则选")
    set_parser.set_defaults(func=cmd_set)

    move_parser = with_id(sub, "move", "把节点移到另一个父节点下")
    move_parser.add_argument("--under", required=True, help="新父节点 id")
    move_parser.add_argument("--before", help="放到这个兄弟节点之前")
    move_parser.add_argument("--after", help="放到这个兄弟节点之后")
    move_parser.add_argument("--file", help="移动哪一处出现")
    move_parser.set_defaults(func=cmd_move)

    with_id(sub, "rm", "删除节点及其子树；还有节点引用它时拒绝").set_defaults(func=cmd_rm)

    verify_parser = with_id(sub, "verify", "写回核对结论")
    verify_parser.add_argument(
        "--result", required=True, choices=["agree", "conflict", "unknown"], help="核对结论"
    )
    verify_parser.add_argument("--by", help="执行者；默认取环境变量 MINDSPEC_BY")
    verify_parser.add_argument("--doc", help="冲突时：文档是怎么写的")
    verify_parser.add_argument("--code", help="冲突时：代码实际是什么样")
    verify_parser.add_argument("--evidence", help="依据：读了哪个文件哪一段")
    verify_parser.add_argument("--reason", help="无法判断时：为什么判断不了")
    verify_parser.add_argument(
        "--allow-dirty", action="store_true", help="refs 有未提交改动时仍然写入"
    )
    verify_parser.set_defaults(func=cmd_verify)

    resolve_parser = with_id(sub, "resolve", "人裁决冲突或无法判断的条目")
    resolve_parser.add_argument(
        "--decision", required=True, choices=list(review.DECISIONS), help="裁决"
    )
    resolve_parser.add_argument("--by", help="裁决人；默认取环境变量 MINDSPEC_BY")
    resolve_parser.add_argument("--note", help="裁决说明")
    resolve_parser.set_defaults(func=cmd_resolve)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (CliError, writer.WriteError, review.ReviewError, git.GitError) as exc:
        print(f"拒绝：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
