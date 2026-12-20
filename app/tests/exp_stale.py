"""失效检测的可行性实验。

只读地分析一个真实仓库的 git 历史，回答三个问题：

    U1  verified 用日期够不够精确？
    U2  页面级 refs 的漏报有多严重？（静默提交占比）
    U3  页面级 refs 的误报有多严重？（纯装饰性改动占比）

用法：python3 app/tests/exp_stale.py <仓库路径>
"""

from __future__ import annotations

import re
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path

# 页面级 refs：一份现实的首期绑定方案，一个页面 / 容器绑一个文件。
PAGE_REFS = [
    "entry/src/main/ets/pages/Index.ets",
    "feature-files/src/main/ets/FilesTab.ets",
    "feature-devices/src/main/ets/DevicesTab.ets",
    "feature-settings/src/main/ets/SettingsTab.ets",
    "feature-devices/src/main/ets/pages/ConversationDetail.ets",
    "feature-devices/src/main/ets/pages/ConversationImages.ets",
    "feature-devices/src/main/ets/pages/ReceivedFilesPage.ets",
    "feature-settings/src/main/ets/pages/AboutPage.ets",
    "feature-settings/src/main/ets/pages/PolicyPage.ets",
    "feature-devices/src/main/ets/LocalInfoSheet.ets",
    "feature-settings/src/main/ets/HelpSheet.ets",
    "cap-network/src/main/ets/StaticAssets.ets",
]

COMMENT_RE = re.compile(r"^\s*(//|/\*|\*|\*/)")
IMPORT_RE = re.compile(r"^\s*(import|export)\b")
BLANK_RE = re.compile(r"^\s*$")


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True
    ).stdout


def report(title: str) -> None:
    print(f"\n{'=' * 68}\n{title}\n{'=' * 68}")


def main() -> int:
    repo = Path(sys.argv[1]).resolve()
    covered = set(PAGE_REFS)

    # ---------------------------------------------------------------- 基础
    report("基础事实")
    total_commits = int(git(repo, "rev-list", "--count", "HEAD"))
    all_ets = [
        f
        for f in git(repo, "ls-files", "*.ets").splitlines()
        if "src/main/ets/" in f
    ]
    print(f"提交总数            {total_commits}")
    print(f"src/main 下 ets 文件 {len(all_ets)}")
    print(f"页面级 refs 覆盖文件  {len(covered)}")
    print(f"文件覆盖率          {len(covered) / len(all_ets):.1%}")
    missing = [r for r in PAGE_REFS if r not in set(all_ets)]
    if missing:
        print(f"refs 指向不存在的文件 {missing}")

    # ---------------------------------------------------------------- U1
    report("U1  verified 用日期够不够精确")
    per_file_day: dict[tuple[str, str], list[str]] = defaultdict(list)
    head_re = re.compile(r"^([0-9a-f]{7,40}) (\d{4}-\d{2}-\d{2})$")
    sha = day = ""
    for line in git(
        repo, "log", "--format=%h %ad", "--date=short", "--name-only", "--", "*.ets"
    ).splitlines():
        line = line.strip()
        if not line:
            continue
        head = head_re.match(line)
        if head:
            sha, day = head.group(1), head.group(2)
        elif "src/main/ets/" in line:
            per_file_day[(line, day)].append(sha)

    multi = {k: v for k, v in per_file_day.items() if len(v) >= 2}
    shadowed = sum(len(v) - 1 for v in multi.values())
    total_pairs = sum(len(v) for v in per_file_day.values())
    print(f"同一文件同一天多次提交的文件-日组合  {len(multi)}")
    print(f"（文件 × 提交）对总数              {total_pairs}")
    print(f"会被日期粒度重复计入的（文件 × 提交）对  {shadowed}")
    print(
        f"占比                               {shadowed / total_pairs:.1%} "
        "（这些改动在 verified 之前已核对过，却仍会被判为变更）"
    )

    # ---------------------------------------------------------------- U2
    report("U2  漏报：静默提交")
    touched_covered = 0
    silent = 0
    silent_shas: list[str] = []
    for sha in git(repo, "rev-list", "HEAD").splitlines():
        files = set(
            git(repo, "show", "--name-only", "--format=", sha).splitlines()
        ) - {""}
        if files & covered:
            touched_covered += 1
        else:
            silent += 1
            silent_shas.append(sha)
    print(f"触及已覆盖文件的提交  {touched_covered}  ({touched_covered / total_commits:.1%})")
    print(f"静默提交（不触发任何节点过期）  {silent}  ({silent / total_commits:.1%})")

    # 静默提交里，有多少其实改了业务代码（而不只是文档、配置、资源）
    silent_code = 0
    silent_files: dict[str, int] = defaultdict(int)
    for sha in silent_shas:
        files = set(git(repo, "show", "--name-only", "--format=", sha).splitlines())
        code = [f for f in files if "src/main/ets/" in f]
        if code:
            silent_code += 1
            for f in code:
                silent_files[f] += 1
    print(f"  其中确实改了业务代码的  {silent_code}  ({silent_code / total_commits:.1%})")
    print("  这些提交改的文件（按出现次数）：")
    for path, count in sorted(silent_files.items(), key=lambda kv: -kv[1])[:12]:
        print(f"    {count:>2} 次  {path}")

    # ---------------------------------------------------------------- U3
    report("U3  误报：纯装饰性改动")
    cosmetic = 0
    judged = 0
    for sha in git(repo, "rev-list", "HEAD").splitlines():
        files = set(git(repo, "show", "--name-only", "--format=", sha).splitlines())
        hit = files & covered
        if not hit:
            continue
        for path in hit:
            diff = git(repo, "show", "--format=", "-U0", sha, "--", path)
            changed = [
                ln[1:]
                for ln in diff.splitlines()
                if (ln.startswith("+") or ln.startswith("-"))
                and not ln.startswith(("+++", "---"))
            ]
            if not changed:
                continue
            judged += 1
            if all(
                COMMENT_RE.match(c) or IMPORT_RE.match(c) or BLANK_RE.match(c)
                for c in changed
            ):
                cosmetic += 1
    print(f"审阅的（提交 × 覆盖文件）改动块  {judged}")
    print(f"其中纯注释 / import / 空行       {cosmetic}  ({cosmetic / judged:.1%})")

    # ---------------------------------------------------------------- 成本
    report("U4  git diff 成本")
    head = git(repo, "rev-parse", "--short", "HEAD").strip()
    root = git(repo, "rev-list", "--max-parents=0", "HEAD").splitlines()[0]
    for label, args in [
        ("全仓库 diff（首个提交..HEAD）", [f"{root}..HEAD"]),
        ("单个页面文件（首个提交..HEAD）", [f"{root}..HEAD", "--", PAGE_REFS[1]]),
    ]:
        start = time.perf_counter()
        git(repo, "diff", "--name-only", *args)
        print(f"{label:<34} {(time.perf_counter() - start) * 1000:7.1f} ms")

    # ---------------------------------------------------------------- 脏工作区
    report("工作区未提交改动")
    dirty = git(repo, "status", "--porcelain", "--untracked-files=no").splitlines()
    dirty_covered = [d for d in dirty if any(r in d for r in covered)]
    print(f"已追踪文件的未提交改动  {len(dirty)}")
    print(f"  其中落在已覆盖文件上  {len(dirty_covered)}")
    print("这些改动无法用 commit sha 定位，必须单独处理")

    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
