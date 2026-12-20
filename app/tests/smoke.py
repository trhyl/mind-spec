"""冒烟测试：直接运行 python3 app/tests/smoke.py，不依赖第三方库。

两份样例各有用处：
  mind-spec/          移动端形状的真实样例，验证跨文件合并与失效检测的数据形状
  mind-spec-generic/  构造的通用样例（Web + 非界面服务），
                      验证类型体系不依赖任何一种平台
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mindspec.document import Document, render  # noqa: E402
from mindspec.parser import parse_text  # noqa: E402

HERE = Path(__file__).resolve().parent


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        print(f"失败：{name} {detail}")
        raise SystemExit(1)
    print(f"通过：{name}")


def issues_of(text: str, filename: str = "bad.mspec") -> str:
    """把一段文本走完整条校验链，返回拼起来的问题信息。"""
    doc = Document()
    roots, issues = parse_text(text, filename)
    doc.issues.extend(issues)
    for root in roots:
        doc._merge(root)
    doc.check()
    return " | ".join(i.message for i in doc.issues)


# ---- 移动端形状的样例：跨文件按 id 合并，且零问题 ----------------------

doc = Document.load(HERE)
check("样例零问题", not doc.issues, "; ".join(str(i) for i in doc.issues))
check(
    "顶层是产物与约束",
    [r.id for r in doc.roots] == ["hi-transfer", "c-route"],
    str([r.id for r in doc.roots]),
)

files = doc.nodes["files"]
check("入口字段保留", files.fields.get("kind") == "tab-root")
check("分片子树合并进来", len(files.children) == 3)
check("分片的引用并入", "c-route" in files.links)
check("批次列表的布局字段", doc.nodes["files.batch"].fields.get("layout") == "list")
check(
    "事件引用可解析",
    "files.batch.overlay" in doc.nodes["files.batch.card.tap"].links,
)
check("引用目标存在", "files.batch.overlay" in doc.nodes)
check(
    "元素可以嵌套元素",
    doc.nodes["files.batch.card.share"].parent_type == "element",
)
check("反向引用", [n.id for n in doc.backlinks("c-route")] == ["files"])
check("状态派生：全部待核对", doc.status(files) == "待核对")
check("节点总数", len(doc.nodes) == 19, f"实际 {len(doc.nodes)}")

# ---- 通用样例：Web 前端 + 非界面服务 ------------------------------------

gen = Document.load(HERE, HERE / "mind-spec-generic")
check("通用样例零问题", not gen.issues, "; ".join(str(i) for i in gen.issues))
check(
    "一个仓库两个产物",
    [r.id for r in gen.roots] == ["admin", "api", "c-money"],
    str([r.id for r in gen.roots]),
)
check(
    "产物记录形态与技术栈",
    gen.nodes["api"].fields.get("kind") == "service"
    and gen.nodes["api"].fields.get("stack") == "go",
    str(gen.nodes["api"].fields),
)
check("产物声明代码范围", gen.nodes["admin"].fields.get("scope") == "admin/src/")
check(
    "事件可以挂在能力下",
    gen.nodes["api.create-order.request"].parent_type == "capability",
)
check(
    "浮层可以挂在区域下",
    gen.nodes["admin.orders.list.refund-confirm"].parent_type == "region",
)
check(
    "跨产物引用",
    "api.create-order" in gen.nodes["api.stock-sync.tick"].links,
)
check(
    "约束被两个产物引用",
    sorted(n.id for n in gen.backlinks("c-money")) == ["admin.orders", "api.create-order"],
    str([n.id for n in gen.backlinks("c-money")]),
)
check("通用样例节点总数", len(gen.nodes) == 18, f"实际 {len(gen.nodes)}")

# ---- desc 转义：写得进去，读得回来 --------------------------------------

escaped = 'product x  #x\n  page y  #y\n    desc "含 \\"引号\\" 与反斜杠 \\\\"\n'
roots, issues = parse_text(escaped, "esc.mspec")
want = '含 "引号" 与反斜杠 \\'
check("转义 desc 可解析", not issues and roots[0].children[0].desc == want, str(issues))
rendered = "\n".join(render(roots[0]))
roots2, issues2 = parse_text(rendered, "esc.mspec")
check(
    "渲染后能读回同一个值",
    not issues2 and roots2[0].children[0].desc == want,
    rendered,
)

# ---- 错误必须被报出来，而不是静默吞掉 ----------------------------------

messages = issues_of(
    """\
product 某应用  #app
  page 首页  #home  kind=entry
    element 卡片  #home.card
      event 点击  #home.card.tap  -> #nope
  page 重复  #home
"""
)
check("page 下不能放 element", "page 下不能放 element" in messages, messages)
check("引用不存在会报", "引用 #nope 不存在" in messages, messages)
check("同文件 id 重复会报", "重复出现" in messages, messages)

messages = issues_of(
    """\
product p  #p
  page 首页  #home
    region 列表  #home.list
      event 点击  #home.list.tap
        region 套娃  #home.list.tap.deep
"""
)
check("叶子不能再装东西", "event 下不能放 region" in messages, messages)

messages = issues_of(
    """\
product p  #p  kind=app  bogus=1
  page 首页  #home
    region 列表  #home.list
      element 卡片  #home.list.card
    desc "挂错地方"
"""
)
check("未知字段会报", "product 不支持字段 bogus" in messages, messages)
check("desc 缩进错位会报", "desc 的缩进应为" in messages, messages)

print("\n全部通过")
