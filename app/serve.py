"""mind-spec 本地服务：脑图渲染 + 写回文档。

写操作全部走 `mindspec.writer`，与 CLI 同一条通道——结构层不会被前端写坏。

    python3 app/serve.py [repo] [--spec DIR] [--port PORT]

不带参数时接着上次打开的仓库；端口固定 57521，启动时会先关掉占用它的旧进程。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mindspec import git, stale, writer  # noqa: E402
from mindspec.document import DOC_DIR_NAME, SUFFIX, Document  # noqa: E402
from mindspec.model import COMMON_FIELDS, TYPES, allowed_children  # noqa: E402

WEB = Path(__file__).resolve().parent / "web"
LOGO = Path(__file__).resolve().parents[1] / "doc" / "logo.svg"

# 固定端口：每次启动都会先强制关掉占着它的旧进程，再自己接管。
PORT = 57521

# 已关联的本地仓库清单。放在平台仓库内的缓存目录里，已被 .gitignore 忽略：
# 里面是本机绝对路径，不该进版本控制。
STORE = Path(__file__).resolve().parent / ".cache" / "repos.json"

# 文件选择一次最多列这么多条：仓库再大也不至于把页面卡住。
MAX_FILES = 20000

# 撤销栈最多留这么多步，且总大小不超过这个数——文档很大时也不至于把临时目录撑爆。
HISTORY_LIMIT = 50
HISTORY_BYTES = 32 * 1024 * 1024

# 给人看的类型名。前端按这个显示，后端仍用模型里的类型名。
TYPE_LABELS = {
    "product": "产物",
    "page": "页面",
    "overlay": "浮层",
    "region": "区域",
    "element": "元素 · Action",
    "capability": "能力",
    "event": "事件",
    "constraint": "约束",
}


def node_json(doc: Document, node) -> dict:
    return {
        "id": node.id,
        "type": node.type,
        "name": node.name,
        "fields": node.fields,
        "links": node.links,
        "desc": node.desc,
        "status": doc.status(node),
        "reason": doc.reason(node),
        "file": node.file,
        "line": node.line,
        "raw": [value for kind, value in node.tail if kind == "raw"],
        "children": [node_json(doc, child) for child in node.children],
    }


def build(repo: str, spec: str | None) -> dict:
    doc = Document.load(repo, spec)

    pending: dict = {}
    try:
        report = stale.analyse(doc, Path(repo))
        # 用实时结果覆盖文档目录里那份可能过期的 pending 文件。
        doc.flagged.update(report.flagged())
        pending = {
            "behind": report.behind,
            "uncovered": report.uncovered,
            "dirty": report.dirty,
            "notes": report.notes,
            "alien": [[node.id, why] for node, why in report.alien],
        }
    except Exception as exc:  # 不是 git 仓库等情况：状态退回文件里的清单
        pending = {"error": str(exc)}

    nodes = doc.all_nodes()
    counts: dict[str, int] = {}
    for node in nodes:
        counts[doc.status(node)] = counts.get(doc.status(node), 0) + 1

    backlinks = {
        node.id: [
            {"id": other.id, "type": other.type, "name": other.name}
            for other in doc.backlinks(node.id)
        ]
        for node in nodes
        if doc.backlinks(node.id)
    }

    types = {
        typ: {
            "label": TYPE_LABELS.get(typ, typ),
            "fields": sorted(spec_["fields"]),
            "children": sorted(allowed_children(typ) or []),
        }
        for typ, spec_ in TYPES.items()
    }

    return {
        "repo": str(repo),
        "spec": str(doc.spec_dir),
        "roots": [node_json(doc, root) for root in doc.roots],
        "total": len(nodes),
        "counts": counts,
        "errors": [{"file": i.file, "line": i.line, "message": i.message} for i in doc.errors],
        "warnings": [{"file": i.file, "line": i.line, "message": i.message} for i in doc.warnings],
        "pending": pending,
        "backlinks": backlinks,
        "types": types,
        "common_fields": sorted(COMMON_FIELDS),
    }


class Conflict(RuntimeError):
    """撤销会盖掉之后的改动：先让人确认，不要默默回滚。"""


class History:
    """编辑器的撤销 / 重做栈。

    每次写入**前后**各拍一次文档目录的快照：写入被 writer 拒绝时文件一个字节
    没动，自然不留历史；写入成功才记一步。快照落在系统临时目录里，按文档目录
    路径区分，所以服务重启、页面刷新都不会丢——误删之后还能找回来。

    撤销前会核对「当前文件 == 那一步之后的样子」。对不上说明文档被手改或被别的
    工具动过，这时不静默回滚，抛 Conflict 让人确认。
    """

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        key = hashlib.sha1(str(folder.resolve()).encode("utf-8")).hexdigest()[:12]
        self.root = Path(tempfile.gettempdir()) / f"mind-spec-undo-{key}"
        self.undo_dir = self.root / "undo"
        self.redo_dir = self.root / "redo"
        for path in (self.undo_dir, self.redo_dir):
            path.mkdir(parents=True, exist_ok=True)

    def snapshot(self) -> dict[str, str]:
        if not self.folder.is_dir():
            return {}
        return {
            p.name: p.read_text(encoding="utf-8")
            for p in sorted(self.folder.iterdir())
            if p.is_file()
        }

    @staticmethod
    def _restore(folder: Path, files: dict[str, str]) -> None:
        for path in folder.iterdir():
            if path.is_file() and path.name not in files:
                path.unlink()  # 那一步新建出来的文件，回退时一并删掉
        for name, text in files.items():
            (folder / name).write_text(text, encoding="utf-8")

    def _entries(self, kind: str) -> list[Path]:
        return sorted((self.undo_dir if kind == "undo" else self.redo_dir).glob("*.json"))

    def _top(self, kind: str) -> tuple[Path, dict] | None:
        entries = self._entries(kind)
        if not entries:
            return None
        try:
            return entries[-1], json.loads(entries[-1].read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            entries[-1].unlink(missing_ok=True)
            return None

    def _prune(self) -> None:
        entries = self._entries("undo")
        while entries and (
            len(entries) > HISTORY_LIMIT
            or (len(entries) > 1 and sum(p.stat().st_size for p in entries) > HISTORY_BYTES)
        ):
            entries.pop(0).unlink(missing_ok=True)

    def push(self, action: str, node_id: str | None, before: dict, after: dict) -> None:
        for path in self._entries("redo"):
            path.unlink(missing_ok=True)  # 新的写入让重做栈失效
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        entry = {"action": action, "id": node_id, "at": datetime.now().strftime("%H:%M:%S"),
                 "before": before, "after": after}
        (self.undo_dir / f"{stamp}.json").write_text(
            json.dumps(entry, ensure_ascii=False), encoding="utf-8")
        self._prune()

    def state(self) -> dict:
        def brief(kind: str) -> dict | None:
            top = self._top(kind)
            if not top:
                return None
            _, entry = top
            return {"action": entry.get("action"), "id": entry.get("id"), "at": entry.get("at")}

        return {
            "undo": len(self._entries("undo")),
            "redo": len(self._entries("redo")),
            "next_undo": brief("undo"),
            "next_redo": brief("redo"),
        }

    def _step(self, kind: str, force: bool) -> dict:
        top = self._top(kind)
        if not top:
            raise RuntimeError("没有可撤销的操作" if kind == "undo" else "没有可重做的操作")
        path, entry = top
        want = entry["after"] if kind == "undo" else entry["before"]
        if self.snapshot() != want and not force:
            raise Conflict(
                "文档在这次操作之后被改过（可能是手改，或被别的工具写过）。"
                "继续会把那些改动一起盖掉——确认后重试。"
            )
        self._restore(self.folder, entry["before"] if kind == "undo" else entry["after"])
        path.rename((self.redo_dir if kind == "undo" else self.undo_dir) / path.name)
        return {"action": entry.get("action"), "id": entry.get("id"), "at": entry.get("at")}

    def undo(self, force: bool = False) -> dict:
        return self._step("undo", force)

    def redo(self, force: bool = False) -> dict:
        return self._step("redo", force)


def _applescript_str(text: str) -> str:
    """把任意文本安全地放进 AppleScript 字符串字面量里。"""
    return text.replace("\\", "\\\\").replace('"', '\\"')


def pick_folder(prompt: str, start: str | None = None) -> str | None:
    """调起 macOS 的 Finder 文件夹选择框，返回 POSIX 路径；用户取消返回 None。

    只在 macOS 上可用——别的系统没有 Finder，调用方应当让人直接填路径。
    提示词与起始目录都由服务端给，不接受前端传进来的字符串。
    """
    if sys.platform != "darwin":
        raise RuntimeError("只有 macOS 能调起 Finder 选择文件夹，请直接填路径")
    parts = [f'with prompt "{_applescript_str(prompt)}"']
    if start and Path(start).is_dir():
        parts.append(f'default location (POSIX file "{_applescript_str(start)}")')
    script = "POSIX path of (choose folder " + " ".join(parts) + ")"
    try:
        done = subprocess.run(
            ["osascript", "-e", script], capture_output=True, text=True, timeout=300)
    except FileNotFoundError:
        raise RuntimeError("找不到 osascript，调不起 Finder，请直接填路径") from None
    except subprocess.TimeoutExpired:
        raise RuntimeError("选择框等太久了，直接填路径吧") from None
    if done.returncode != 0:
        if "cancel" in (done.stderr or "").lower():
            return None
        raise RuntimeError((done.stderr or "调起 Finder 失败").strip())
    return (done.stdout or "").strip() or None


class RepoStore:
    """已关联的本地仓库清单。

    只记录「仓库路径 + 文档目录」这一对，不往业务仓库里写任何东西：关联一个仓库
    不等于初始化它，仓库里没有 `mind-spec/` 也照样记下来，界面上标成「无文档」。
    """

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or STORE
        # 上次打开的是哪个仓库：下次不带参数启动就接着用它。
        self.state_path = self.path.parent / "state.json"

    # ---- 上次打开的仓库 ----

    def remember(self, repo: str, spec: str | None) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(
            json.dumps({"repo": repo, "spec": spec or None}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")

    def last(self) -> dict | None:
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        repo = raw.get("repo") if isinstance(raw, dict) else None
        if not isinstance(repo, str) or not repo.strip():
            return None
        spec = raw.get("spec")
        return {
            "repo": repo,
            "spec": spec if isinstance(spec, str) and spec.strip() else None,
        }

    # ---- 存取 ----

    def load(self) -> list[dict]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        if not isinstance(raw, list):
            return []
        entries = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            repo = item.get("repo")
            if not isinstance(repo, str) or not repo.strip():
                continue
            spec = item.get("spec")
            entries.append({
                "repo": repo,
                "spec": spec if isinstance(spec, str) and spec.strip() else None,
            })
        return entries

    def save(self, entries: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(entries, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # ---- 校验 ----

    @staticmethod
    def _checked(repo: str, spec: str | None) -> dict:
        """把输入规整成绝对路径；路径不存在就拒绝，让人先看清自己填了什么。"""
        if not repo or not repo.strip():
            raise ValueError("先填仓库路径")
        path = Path(repo.strip()).expanduser()
        if not path.is_dir():
            raise ValueError(f"找不到这个文件夹：{path}")
        folder = None
        if spec and spec.strip():
            folder = Path(spec.strip()).expanduser()
            if not folder.is_dir():
                raise ValueError(f"找不到文档目录：{folder}")
        return {
            "repo": str(path.resolve()),
            "spec": str(folder.resolve()) if folder else None,
        }

    def find(self, repo: str, spec: str | None) -> dict | None:
        for entry in self.load():
            if entry["repo"] == repo and entry["spec"] == (spec or None):
                return entry
        return None

    # ---- 改动 ----

    def add(self, repo: str, spec: str | None) -> dict:
        entry = self._checked(repo, spec)
        entries = self.load()
        if self.find(entry["repo"], entry["spec"]):
            raise ValueError("这个仓库已经在清单里了")
        entries.append(entry)
        self.save(entries)
        return entry

    def ensure(self, repo: str, spec: str | None) -> None:
        """服务启动时把当前仓库记进清单——不校验，免得启动就失败。"""
        entry = {"repo": repo, "spec": spec or None}
        entries = self.load()
        if self.find(entry["repo"], entry["spec"]):
            return
        entries.append(entry)
        self.save(entries)

    def view(self, current: dict | None = None) -> list[dict]:
        """给人看的清单：带仓库名、有没有文档、是不是当前。"""
        out = []
        for entry in self.load():
            folder = Path(entry["spec"]) if entry["spec"] else Path(entry["repo"]) / DOC_DIR_NAME
            out.append({
                "repo": entry["repo"],
                "spec": entry["spec"],
                "name": Path(entry["repo"]).name or entry["repo"],
                "doc": folder.is_dir() and any(folder.glob(f"*{SUFFIX}")),
                "current": bool(
                    current
                    and entry["repo"] == current.get("repo")
                    and entry["spec"] == (current.get("spec") or None)
                ),
            })
        return out


class Api:
    """把前端的动作翻译成 writer 调用。"""

    def __init__(self, repo: str, spec: str | None, store: RepoStore | None = None) -> None:
        self.store = store or RepoStore()
        self.use(repo, spec)

    def use(self, repo: str, spec: str | None) -> None:
        """把服务绑到另一个仓库上。撤销栈按文档目录分开存，切换不会互相影响。"""
        self.repo = repo
        self.spec = spec
        self.folder = Path(spec) if spec else Path(repo) / DOC_DIR_NAME
        self.history = History(self.folder)

    # ---- 本地仓库清单 ----

    def repos(self) -> dict:
        current = {"repo": self.repo, "spec": self.spec}
        return {"repos": self.store.view(current), "current": current}

    def add_repo(self, body: dict) -> dict:
        entry = self.store.add(body.get("repo") or "", body.get("spec") or None)
        return {"repo": entry["repo"], "spec": entry["spec"]}

    def pick_repo(self, body: dict) -> dict:
        """调起 Finder 选一个文件夹，只把路径回给前端填进输入框——这里不落清单。

        起始目录用当前仓库的上一级：多数时候要加的仓库就在它旁边。
        """
        start = str(Path(self.repo).parent) if self.repo else None
        return {"path": pick_folder("选择本地仓库", start)}

    def switch_repo(self, body: dict) -> dict:
        """只切到清单里的仓库：清单是唯一来源，避免切到一个没被关联的路径。"""
        entry = self.store.find(body.get("repo") or "", body.get("spec") or None)
        if entry is None:
            raise ValueError("这个仓库不在清单里")
        self.use(entry["repo"], entry["spec"])
        self.store.remember(entry["repo"], entry["spec"])
        return {"repo": entry["repo"], "spec": entry["spec"]}


    def payload(self) -> dict:
        data = build(self.repo, self.spec)
        data["history"] = self.history.state()
        return data

    def files(self) -> dict:
        """仓库里可选的代码路径，给前端挑 refs 用。

        refs 存的是仓库相对路径（见 stale.refs_of），所以这里给的就是同一口径：
        git 追踪的 + 未忽略的未追踪文件；不是 git 仓库时退化成遍历目录。
        """
        repo = Path(self.repo)
        spec_dir = Path(self.spec) if self.spec else repo / "mind-spec"

        paths: set[str] = set()
        if git.is_repo(repo):
            try:
                out = git.run(repo, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
                paths.update(p for p in out.split("\0") if p)
            except git.GitError:
                pass
        if not paths:
            for path in repo.rglob("*"):
                rel = path.relative_to(repo)
                if path.is_file() and not any(part.startswith(".") for part in rel.parts):
                    paths.add(rel.as_posix())

        # 说明书自己不是被核对的代码，别让它出现在候选里。
        try:
            prefix = spec_dir.resolve().relative_to(repo.resolve()).as_posix() + "/"
            paths = {p for p in paths if not p.startswith(prefix)}
        except ValueError:
            pass  # 文档目录不在仓库里

        doc = Document.load(self.repo, self.spec)
        used: dict[str, int] = {}
        for node in doc.all_nodes():
            for ref in stale.refs_of(node):
                used[ref] = used.get(ref, 0) + 1

        files = sorted(paths)
        return {
            "files": files[:MAX_FILES],
            "truncated": len(files) > MAX_FILES,
            "used": used,
            "scopes": stale.scopes_of(doc),
        }

    def _mutate(self, action: str, body: dict, run) -> dict:
        """跑一次写入，并记进撤销栈。

        writer 拒绝时文件不会动，所以只在前后快照真的不一样时才记一步。
        """
        before = self.history.snapshot()
        result = run()
        after = self.history.snapshot()
        if after != before:
            self.history.push(action, result.get("id") or body.get("id"), before, after)
        return result

    def add(self, body: dict) -> dict:
        typ = body["type"]
        under = body.get("under") or None
        name = body["name"].strip()
        node_id = body.get("id") or self._fresh_id(typ, under)
        fields = body.get("fields") or {}

        def run() -> dict:
            writer.apply(
                self.folder,
                lambda sheet: sheet.add(
                    node_id=node_id,
                    typ=typ,
                    name=name,
                    parent_id=under,
                    fields=fields,
                    desc=body.get("desc") or None,
                ),
            )
            return {"id": node_id}

        return self._mutate("新增", body, run)

    def update(self, body: dict) -> dict:
        node_id = body["id"]
        desc = body.get("desc")

        def run() -> dict:
            writer.apply(
                self.folder,
                lambda sheet: sheet.update(
                    node_id,
                    name=body.get("name"),
                    typ=body.get("type"),
                    set_fields=body.get("set_fields") or None,
                    unset_fields=body.get("unset_fields") or None,
                    desc=desc if desc else None,
                    clear_desc=desc == "",
                ),
            )
            return {"id": node_id}

        return self._mutate("修改", body, run)

    def move(self, body: dict) -> dict:
        def run() -> dict:
            writer.apply(
                self.folder,
                lambda sheet: sheet.move(
                    body["id"], under=body["under"],
                    before=body.get("before"), after=body.get("after"),
                ),
            )
            return {"id": body["id"]}

        return self._mutate("移动", body, run)

    def remove(self, body: dict) -> dict:
        def run() -> dict:
            writer.apply(self.folder, lambda sheet: sheet.remove(body["id"]))
            return {"id": body["id"]}

        return self._mutate("删除", body, run)

    def undo(self, body: dict) -> dict:
        return self.history.undo(bool(body.get("force")))

    def redo(self, body: dict) -> dict:
        return self.history.redo(bool(body.get("force")))

    def _fresh_id(self, typ: str, under: str | None) -> str:
        taken = {node.id for node in Document.load(self.repo, self.spec).all_nodes()}
        base = f"{under}.{typ}" if under else typ
        candidate, n = base, 1
        while candidate in taken:
            n += 1
            candidate = f"{base}-{n}"
        return candidate


def make_handler(api: Api):
    actions = {
        "/api/add": api.add,
        "/api/update": api.update,
        "/api/move": api.move,
        "/api/remove": api.remove,
        "/api/undo": api.undo,
        "/api/redo": api.redo,
    }
    # 仓库清单的动作用另一套返回：只回清单，不重读当前文档。
    repo_actions = {
        "/api/repos/add": api.add_repo,
        "/api/repos/switch": api.switch_repo,
        "/api/repos/pick": api.pick_repo,
    }

    class Handler(BaseHTTPRequestHandler):
        def _send(self, data: bytes, content_type: str, code: int = 200) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _json(self, obj: dict, code: int = 200) -> None:
            self._send(json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8", code)

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path == "/api/doc":
                self._json(api.payload())
            elif path == "/api/files":
                self._json(api.files())
            elif path == "/api/repos":
                self._json(api.repos())
            elif path == "/logo.svg":
                if not LOGO.is_file():
                    self.send_error(404)
                    return
                self._send(LOGO.read_bytes(), "image/svg+xml")
            elif path in ("/", "/index.html"):
                # 每次现读：改完页面刷新即可，不必重启服务。
                self._send((WEB / "index.html").read_bytes(), "text/html; charset=utf-8")
            else:
                self.send_error(404)

        def do_POST(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            action = actions.get(path)
            repo_action = repo_actions.get(path)
            if action is None and repo_action is None:
                self.send_error(404)
                return
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            if repo_action is not None:
                try:
                    result = repo_action(body)
                except Exception as exc:  # 路径不存在、不在清单里：把原因原样给人
                    self._json({"error": str(exc)}, 400)
                    return
                self._json({**api.repos(), "result": result})
                return
            try:
                result = action(body)
            except Conflict as exc:  # 会盖掉别的改动：让前端问一句
                self._json({"error": str(exc), "conflict": True}, 409)
                return
            except Exception as exc:  # 写入被拒：把原因原样给人
                self._json({"error": str(exc)}, 400)
                return
            payload = api.payload()
            payload["result"] = result
            self._json(payload)

        def log_message(self, *args) -> None:  # 安静一点
            pass

    return Handler


def free_port(port: int) -> list[int]:
    """把占着这个端口的进程强制关掉，返回被关掉的 PID。

    端口是固定的：后启动的人说了算，不然每次都得先手动找旧进程。
    只动「正在监听这个端口」的进程，不碰别的。
    """
    try:
        done = subprocess.run(
            ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
            capture_output=True, text=True, timeout=10)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return []  # 没有 lsof：只能靠下面的重试，绑不上再说
    pids = [int(p) for p in done.stdout.split() if p.isdigit() and int(p) != os.getpid()]
    for pid in pids:
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass  # 已经自己退了，或者不属于当前用户
    return pids


def bind(port: int, handler) -> ThreadingHTTPServer:
    """绑端口；旧进程刚被杀时端口可能还没释放，所以重试几次。"""
    for attempt in range(20):
        try:
            return ThreadingHTTPServer(("127.0.0.1", port), handler)
        except OSError:
            if attempt == 19:
                raise
            time.sleep(0.1)
    raise RuntimeError("unreachable")


def main() -> int:
    parser = argparse.ArgumentParser(description="mind-spec 本地服务")
    parser.add_argument("repo", nargs="?", help="仓库路径；省略时用上次打开的仓库")
    parser.add_argument("--spec", help="文档目录，默认为 <repo>/mind-spec")
    parser.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args()

    killed = free_port(args.port)
    if killed:
        print(f"已关闭占用 {args.port} 端口的进程：{', '.join(map(str, killed))}")

    # 清单里存绝对路径：启动参数可能是相对路径或带 ~，前端切换时按绝对路径找回来。
    if args.repo:
        repo = str(Path(args.repo).expanduser().resolve())
        spec = str(Path(args.spec).expanduser().resolve()) if args.spec else None
    else:
        # 不带参数就是「接着上次那个」；从没启动过就看当前目录。
        last = RepoStore().last()
        repo = last["repo"] if last else str(Path.cwd())
        spec = last["spec"] if last else None
        if args.spec:
            spec = str(Path(args.spec).expanduser().resolve())

    api = Api(repo, spec)
    api.store.ensure(repo, spec)
    api.store.remember(repo, spec)

    payload = api.payload()
    server = bind(args.port, make_handler(api))
    print(f"http://127.0.0.1:{args.port}/  ·  {payload['spec']}")
    print(f"{payload['total']} 个节点 · 错误 {len(payload['errors'])} · 提示 {len(payload['warnings'])}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
