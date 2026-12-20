"""refs 粒度策略对比实验。

路径绑定（refs）能解决"页面自身代码变了"，解决不了"页面依赖的东西变了"。
这个实验量化两种策略的取舍：

    S1  页面级：每个页面 / 容器只绑它自己的文件
    S2  页面级 + 依赖闭包：再加上它 import 到的东西（相对路径 + 依赖模块的桶文件）

关键指标不是单纯的漏报或误报，而是**每次提交让多少个节点变脏**——
那是人的核对工作量。

用法：python3 app/tests/exp_refs.py <仓库路径>
"""

from __future__ import annotations

import re
import statistics
import subprocess
import sys
from pathlib import Path

# 页面级绑定：一个页面 / 容器绑一个文件。
PAGES: dict[str, str] = {
    "入口壳": "entry/src/main/ets/pages/Index.ets",
    "互传页": "feature-files/src/main/ets/FilesTab.ets",
    "设备页": "feature-devices/src/main/ets/DevicesTab.ets",
    "设置页": "feature-settings/src/main/ets/SettingsTab.ets",
    "会话详情": "feature-devices/src/main/ets/pages/ConversationDetail.ets",
    "全部图片": "feature-devices/src/main/ets/pages/ConversationImages.ets",
    "已接收文件": "feature-devices/src/main/ets/pages/ReceivedFilesPage.ets",
    "关于页": "feature-settings/src/main/ets/pages/AboutPage.ets",
    "政策页": "feature-settings/src/main/ets/pages/PolicyPage.ets",
    "本机信息 sheet": "feature-devices/src/main/ets/LocalInfoSheet.ets",
    "帮助 sheet": "feature-settings/src/main/ets/HelpSheet.ets",
    "对端落地页": "cap-network/src/main/ets/StaticAssets.ets",
}

FROM_RE = re.compile(r"from\s+'([^']+)'")


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True
    ).stdout


def resolve_relative(repo: Path, base: Path, spec: str) -> Path | None:
    target = (base.parent / spec).resolve()
    for candidate in (target.with_suffix(".ets"), target / "index.ets"):
        if candidate.is_file():
            return candidate
    return None


def closure(repo: Path, entry: Path, seen: set[Path]) -> None:
    """沿 export ... from './x' 递归展开一个桶文件。"""
    if entry in seen or not entry.is_file():
        return
    seen.add(entry)
    for spec in FROM_RE.findall(entry.read_text(encoding="utf-8", errors="ignore")):
        if not spec.startswith("."):
            continue
        nxt = resolve_relative(repo, entry, spec)
        if nxt:
            closure(repo, nxt, seen)


def imports_of(repo: Path, page: Path) -> set[Path]:
    """一个页面文件 import 到的仓库内文件。

    相对路径精确解析；包名（如 core_ui）走该模块的 index.ets 桶文件，
    桶文件用 export * 导出全部，等于整个模块——这是粒度变粗的根源。
    """
    found: set[Path] = set()
    if not page.is_file():
        return found
    for spec in FROM_RE.findall(page.read_text(encoding="utf-8", errors="ignore")):
        if spec.startswith("@"):
            continue  # 平台 kit
        if spec.startswith("."):
            target = resolve_relative(repo, page, spec)
            if target:
                found.add(target)
            continue
        module_dir = repo / spec.replace("_", "-")
        barrel = module_dir / "src/main/ets/index.ets"
        if barrel.is_file():
            closure(repo, barrel, found)
    return found


def rel(repo: Path, path: Path) -> str:
    return str(path.relative_to(repo))


def evaluate(repo: Path, refs: dict[str, set[str]], label: str) -> None:
    shas = git(repo, "rev-list", "HEAD").splitlines()
    dirty_counts: list[int] = []
    silent = 0
    silent_code = 0

    for sha in shas:
        files = set(git(repo, "show", "--name-only", "--format=", sha).splitlines()) - {""}
        dirty = [name for name, rs in refs.items() if files & rs]
        dirty_counts.append(len(dirty))
        if not dirty:
            silent += 1
            if any("src/main/ets/" in f for f in files):
                silent_code += 1

    counts = sorted(dirty_counts)
    p90 = counts[int(len(counts) * 0.9)]
    print(f"\n--- {label} ---")
    print(f"节点数                      {len(refs)}")
    print(f"平均每个节点绑定文件数      {statistics.mean(len(r) for r in refs.values()):.1f}")
    print(f"静默提交（无节点变脏）      {silent} / {len(shas)}  ({silent / len(shas):.1%})")
    print(f"  其中改了业务代码          {silent_code}  ({silent_code / len(shas):.1%})")
    print(f"每次提交变脏节点数          均值 {statistics.mean(dirty_counts):.2f}  "
          f"中位 {statistics.median(dirty_counts):.0f}  p90 {p90}  最大 {max(dirty_counts)}")


def main() -> int:
    repo = Path(sys.argv[1]).resolve()

    s1: dict[str, set[str]] = {}
    s2: dict[str, set[str]] = {}
    for name, page in PAGES.items():
        page_path = repo / page
        s1[name] = {page}
        deps = {rel(repo, p) for p in imports_of(repo, page_path)}
        s2[name] = {page} | deps

    print(f"仓库：{repo}")
    print(f"提交总数：{len(git(repo, 'rev-list', 'HEAD').splitlines())}")

    evaluate(repo, s1, "S1  页面级 refs")
    evaluate(repo, s2, "S2  页面级 + 依赖闭包 refs")

    print("\n--- S2 的绑定规模（按节点） ---")
    for name in sorted(s2, key=lambda n: -len(s2[n])):
        print(f"  {name:<16} {len(s2[name]):>3} 个文件")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
