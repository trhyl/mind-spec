"""mind-spec 本地服务：脑图渲染 + 写回文档。

写操作全部走 `mindspec.writer`，与 CLI 同一条通道——结构层不会被前端写坏。

    python3 app/serve.py /path/to/repo [--spec DIR] [--port 8791]
"""

from __future__ import annotations

import argparse
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mindspec import stale, writer  # noqa: E402
from mindspec.document import Document  # noqa: E402
from mindspec.model import COMMON_FIELDS, TYPES, allowed_children  # noqa: E402

WEB = Path(__file__).resolve().parent / "web"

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


class Api:
    """把前端的动作翻译成 writer 调用。"""

    def __init__(self, repo: str, spec: str | None) -> None:
        self.repo = repo
        self.spec = spec
        self.folder = Path(spec) if spec else Path(repo) / "mind-spec"

    def payload(self) -> dict:
        return build(self.repo, self.spec)

    def add(self, body: dict) -> dict:
        typ = body["type"]
        under = body.get("under") or None
        name = body["name"].strip()
        node_id = body.get("id") or self._fresh_id(typ, under)
        fields = body.get("fields") or {}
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

    def update(self, body: dict) -> dict:
        node_id = body["id"]
        desc = body.get("desc")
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

    def move(self, body: dict) -> dict:
        writer.apply(
            self.folder,
            lambda sheet: sheet.move(
                body["id"], under=body["under"],
                before=body.get("before"), after=body.get("after"),
            ),
        )
        return {"id": body["id"]}

    def remove(self, body: dict) -> dict:
        writer.apply(self.folder, lambda sheet: sheet.remove(body["id"]))
        return {"id": body["id"]}

    def _fresh_id(self, typ: str, under: str | None) -> str:
        taken = {node.id for node in Document.load(self.repo, self.spec).all_nodes()}
        base = f"{under}.{typ}" if under else typ
        candidate, n = base, 1
        while candidate in taken:
            n += 1
            candidate = f"{base}-{n}"
        return candidate


def make_handler(api: Api):
    index = (WEB / "index.html").read_bytes()
    actions = {
        "/api/add": api.add,
        "/api/update": api.update,
        "/api/move": api.move,
        "/api/remove": api.remove,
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
            elif path in ("/", "/index.html"):
                self._send(index, "text/html; charset=utf-8")
            else:
                self.send_error(404)

        def do_POST(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            action = actions.get(path)
            if action is None:
                self.send_error(404)
                return
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            try:
                result = action(body)
            except Exception as exc:  # 写入被拒：把原因原样给人
                self._json({"error": str(exc)}, 400)
                return
            payload = api.payload()
            payload["result"] = result
            self._json(payload)

        def log_message(self, *args) -> None:  # 安静一点
            pass

    return Handler


def main() -> int:
    parser = argparse.ArgumentParser(description="mind-spec 本地服务")
    parser.add_argument("repo", help="仓库路径")
    parser.add_argument("--spec", help="文档目录，默认为 <repo>/mind-spec")
    parser.add_argument("--port", type=int, default=8791)
    args = parser.parse_args()

    api = Api(args.repo, args.spec)
    payload = api.payload()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(api))
    print(f"http://127.0.0.1:{args.port}/  ·  {payload['spec']}")
    print(f"{payload['total']} 个节点 · 错误 {len(payload['errors'])} · 提示 {len(payload['warnings'])}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
