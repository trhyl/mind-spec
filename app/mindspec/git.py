"""git 能力。只读，从不修改业务仓库。"""

from __future__ import annotations

import subprocess
from pathlib import Path


class GitError(RuntimeError):
    pass


def run(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True
    )
    if proc.returncode != 0:
        raise GitError(proc.stderr.strip() or f"git {' '.join(args)} 失败")
    return proc.stdout


def is_repo(repo: Path) -> bool:
    try:
        return run(repo, "rev-parse", "--is-inside-work-tree").strip() == "true"
    except (GitError, FileNotFoundError):
        return False


def head_sha(repo: Path) -> str:
    return run(repo, "rev-parse", "--short", "HEAD").strip()


def resolve(repo: Path, rev: str) -> str | None:
    """把一个 revision 解析成短 sha；不存在则返回 None。"""
    try:
        return run(repo, "rev-parse", "--verify", "--short", f"{rev}^{{commit}}").strip()
    except GitError:
        return None


def changed_files(repo: Path, base: str, head: str = "HEAD") -> list[str]:
    out = run(repo, "diff", "--name-only", f"{base}..{head}")
    return [line for line in out.splitlines() if line]


def commits_touching(
    repo: Path, base: str, paths: list[str], head: str = "HEAD", limit: int = 3
) -> list[str]:
    """触及这些路径的提交，格式 `sha date`，最近在前。"""
    if not paths:
        return []
    out = run(
        repo,
        "log",
        f"-{limit}",
        "--format=%h %ad",
        "--date=short",
        f"{base}..{head}",
        "--",
        *paths,
    )
    return [line for line in out.splitlines() if line]


def count_commits_touching(
    repo: Path, base: str, paths: list[str], head: str = "HEAD"
) -> int:
    if not paths:
        return 0
    out = run(repo, "rev-list", "--count", f"{base}..{head}", "--", *paths)
    return int(out.strip() or 0)


def exists_at_head(repo: Path, path: str) -> bool:
    try:
        run(repo, "cat-file", "-e", f"HEAD:{path}")
        return True
    except GitError:
        return False


def dirty_files(repo: Path) -> list[str]:
    """已追踪文件的未提交改动。"""
    out = run(repo, "status", "--porcelain", "--untracked-files=no")
    return [line[3:].strip() for line in out.splitlines() if line.strip()]


def tracked_files(repo: Path) -> set[str]:
    return set(run(repo, "ls-files").splitlines())
