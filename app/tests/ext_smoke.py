"""前向兼容测试：直接运行 python3 app/tests/ext_smoke.py，不依赖第三方库。

要回答的问题只有一个：**新版工具写出的文档，旧版工具能不能安全地读和改。**

答案必须是「能」，而且要具体到三件事：
  1. 读得动 —— 不认识的东西不报错，文档照常可用
  2. 看得见 —— 不认识的东西原样保留，show 能渲染，往返不丢
  3. 不乱动 —— 只改目标行；不认识的语义不删、不移、不重排、不新增

第 3 条是重点。宽松读取本身不难，难的是「读得宽松」之后写入仍然安全。
"""

from __future__ import annotations

import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mindspec import cli  # noqa: E402
from mindspec.document import Document, render  # noqa: E402
from mindspec.parser import parse_text  # noqa: E402

PASSED = 0

# 一份「未来版本写出的文档」。里面有五类本工具不认识的东西：
#   1. 已知类型上的未知字段        owner=张三 / data-source=api
#   2. 未知写法（token）           @since=2
#   3. 未知类型（带 #id）          widget 悬浮球
#   4. 未知整行语句                note: ...
#   5. 未知整行语句下面的行        region 不该进树 #nope
FUTURE = """\
#!mind-spec 1
# 未来版本的文档：本工具只支持格式版本 1，但内容里有它不认识的东西

product 未来应用  #app  kind=app  stack=arkts  owner=张三
  page 首页  #home  route=/home  refs=src/home.ets  @since=2
    region 列表  #home.list  layout=list  data-source=api
      element 卡片  #home.list.card
        desc "左图右文"
    note: 这一行是未来版本才有的语句
      region 不该进树  #nope
  widget 悬浮球  #ball  refs=src/ball.ets
    region 球体  #ball.body
  page 详情  #detail  refs=src/detail.ets
constraint 金额统一用分  #c-money
"""


def check(name: str, condition: bool, detail: str = "") -> None:
    global PASSED
    if not condition:
        print(f"失败：{name} {detail}")
        raise SystemExit(1)
    PASSED += 1
    print(f"通过：{name}")


def run(*argv: str) -> tuple[int, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue() + err.getvalue()


def future_repo(text: str = FUTURE) -> Path:
    root = Path(tempfile.mkdtemp())
    spec = root / "mind-spec"
    spec.mkdir()
    (spec / "index.mspec").write_text(text, encoding="utf-8")
    return root


def index(root: Path) -> str:
    return (root / "mind-spec" / "index.mspec").read_text(encoding="utf-8")


def warnings_of(doc: Document) -> str:
    return " | ".join(i.message for i in doc.warnings)


# ---- 1. 读得动：不认识的东西不报错 ----------------------------------------

root = future_repo()
doc = Document.load(root)
check("未来文档零错误", not doc.errors, "; ".join(str(i) for i in doc.errors))

msgs = warnings_of(doc)
check("未知字段被提示", "product 不支持字段 owner" in msgs, msgs)
check("未知写法被提示", "不认识的写法 '@since=2'" in msgs, msgs)
check("未知类型被提示", "不认识的类型 'widget'" in msgs, msgs)
check("未知整行语句被提示", "不认识的语句" in msgs, msgs)
check("未知语句下的行被提示", "位于不认识的语句之下" in msgs, msgs)
check("提示不是错误", all(not i.is_error for i in doc.warnings))

# ---- 2. 看得见：原样保留，往返不丢 ----------------------------------------

check("未知字段进了模型", doc.nodes["app"].fields.get("owner") == "张三")
check("未知字段（连字符）进了模型", doc.nodes["home.list"].fields.get("data-source") == "api")
check("未知写法留在 tail", ("raw", "@since=2") in doc.nodes["home"].tail, str(doc.nodes["home"].tail))
check("未知类型节点在树里", doc.nodes["ball"].type == "widget")
check("未知类型的子树保留", "ball.body" in doc.nodes)
check("未知语句不进树", "nope" not in doc.nodes)
check("已知节点照常解析", doc.nodes["home.list.card"].desc == "左图右文")

# 渲染后再读回，必须得到同一棵树
text = "\n".join(render(doc.nodes["app"]))
# 渲染结果按入口文件解析，否则会被判成「分片里的顶格节点」
roots2, issues2 = parse_text(text, "index.mspec")
doc2 = Document()
for r in roots2:
    doc2._merge(r)
doc2.check()
check("渲染往返零错误", not doc2.errors, "; ".join(str(i) for i in doc2.errors))
check("渲染往返保留未知字段", doc2.nodes["app"].fields.get("owner") == "张三")
check("渲染往返保留未知写法", ("raw", "@since=2") in doc2.nodes["home"].tail)
check("渲染往返保留未知类型", doc2.nodes["ball"].type == "widget")
check(
    "渲染往返保留字段顺序",
    [key for _, key in doc2.nodes["home.list"].tail] == ["layout", "data-source"],
    str(doc2.nodes["home.list"].tail),
)

# 未知整行语句在 show 里看得到吗？——它不在树里，所以 show 不输出它；
# 但文件里一个字节都没少，这一条由下面的「不乱动」保证。
code, out = run("show", "home", str(root))
check("show 输出该节点子树", code == 0 and "region 列表" in out, out)
check("show 不泄漏别的分支", "#ball" not in out, out)
check("show 保留未知写法", "@since=2" in out, out)
code, out = run("show", "ball", str(root))
check("show 能渲染未知类型节点", code == 0 and "widget 悬浮球" in out, out)

# ---- 3. 不乱动：只改目标行 -------------------------------------------------

before = index(root)
code, out = run("add", "--id", "app.about", "--type", "page", "--name", "关于",
                "--under", "app", str(root))
after = index(root)
check("在别处新增节点成功", code == 0, out)
check("未知语句行一个字节没变", "    note: 这一行是未来版本才有的语句\n" in after)
check("未知语句下的行一个字节没变", "      region 不该进树  #nope\n" in after)
check("未知类型行一个字节没变", "  widget 悬浮球  #ball  refs=src/ball.ets\n" in after)
check("未知字段行一个字节没变", "  region 列表  #home.list  layout=list  data-source=api\n" in after)
check("未知写法行一个字节没变", "  page 首页  #home  route=/home  refs=src/home.ets  @since=2\n" in after)
check("只多了新节点那一行", len(after.splitlines()) == len(before.splitlines()) + 1)

# 改一个带未知字段的节点：未知字段必须留在原位
code, out = run("set", "home.list", "--field", "layout=grid", str(root))
after = index(root)
check("改已知字段成功", code == 0, out)
check(
    "未知字段留在原位",
    "    region 列表  #home.list  layout=grid  data-source=api\n" in after,
    after,
)

# 改一个带未知写法的节点：未知写法必须留下
code, out = run("set", "home", "--field", "kind=tab-root", str(root))
after = index(root)
check("改带未知写法的节点成功", code == 0, out)
check("未知写法仍在", "@since=2" in after, after)
check("已知字段没丢", "route=/home" in after and "refs=src/home.ets" in after, after)

# ---- 4. 写入侧严格：不能新增不认识的东西 ------------------------------------

snapshot = index(root)
code, out = run("set", "home", "--field", "owner=李四", str(root))
check("新增未知字段被拒绝", code == 1 and "不支持字段 owner" in out, out)

code, out = run("add", "--id", "x1", "--type", "widget", "--name", "新悬浮球",
                "--under", "app", str(root))
check("新增未知类型被拒绝", code == 1 and "未知类型" in out, out)

code, out = run("set", "home", "--unset", "owner", str(root))
check("删除未知字段被拒绝", code == 1 and "不认识的字段" in out, out)

code, out = run("set", "ball", "--name", "改名的悬浮球", str(root))
check("改未知类型节点被拒绝", code == 1 and "不认识" in out, out)

code, out = run("add", "--id", "ball.eye", "--type", "element", "--name", "眼睛",
                "--under", "ball", str(root))
check("在未知类型下新增子节点被拒绝", code == 1 and "不认识" in out, out)

code, out = run("rm", "ball", str(root))
check("删除未知类型子树被拒绝", code == 1 and "不认识的类型" in out, out)

code, out = run("move", "home", "--under", "detail", str(root))
check("移动含未知语句的块被拒绝", code == 1 and "不认识的整行语句" in out, out)

check("所有拒绝都没有改动真实文件", index(root) == snapshot)

# 拼写错误必须被拦住——这正是写入侧严格的意义
code, out = run("set", "home", "--field", "verifed=abc", str(root))
check("拼错的字段名被拒绝", code == 1 and "不支持字段 verifed" in out, out)

# ---- 5. 格式版本：高于本工具就拒绝读写 --------------------------------------

root_v2 = future_repo(FUTURE.replace("#!mind-spec 1", "#!mind-spec 2"))
doc_v2 = Document.load(root_v2)
check("高版本文档报错", any("格式版本 2" in i.message for i in doc_v2.errors),
      "; ".join(str(i) for i in doc_v2.issues))
code, out = run("add", "--id", "x2", "--type", "page", "--name", "X",
                "--under", "app", str(root_v2))
check("高版本文档拒绝写入", code == 1 and "格式版本" in out, out)

# ---- 6. check 的分级 -------------------------------------------------------

root = future_repo()
code, out = run("check", str(root))
check("只有提示时 check 通过", code == 0 and "0 个错误" not in out and "通过" in out, out)
code, out = run("check", "--strict", str(root))
check("--strict 让提示也算不通过", code == 1, out)

# ---- 7. 失效检测仍然覆盖未知类型节点 ---------------------------------------

env = {
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
}


def git_repo() -> Path:
    root = Path(tempfile.mkdtemp())
    (root / "src").mkdir()
    (root / "src" / "home.ets").write_text("one\n", encoding="utf-8")
    (root / "src" / "ball.ets").write_text("two\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=root, check=True,
                   env={**os.environ, **env})
    spec = root / "mind-spec"
    spec.mkdir()
    (spec / "index.mspec").write_text(
        "product demo  #demo  kind=app  scope=src/\n"
        "  page 首页  #home  refs=src/home.ets\n"
        "  widget 悬浮球  #ball  refs=src/ball.ets\n",
        encoding="utf-8",
    )
    return root


root = git_repo()
code, out = run("verify", "home", "--result", "agree", "--by", "agent-x", str(root))
check("已知类型节点可核对", code == 0, out)
code, out = run("verify", "ball", "--result", "agree", "--by", "agent-x", str(root))
check("未知类型节点拒绝写入 verified", code == 1 and "不认识" in out, out)

code, out = run("pending", str(root))
check("失效检测覆盖未知类型节点", "node #ball" in (root / "mind-spec" / "pending").read_text(encoding="utf-8"), out)

(root / "src" / "ball.ets").write_text("two\nthree\n", encoding="utf-8")
subprocess.run(["git", "commit", "-qam", "change ball"], cwd=root, check=True,
               env={**os.environ, **env})
code, out = run("pending", str(root))
check("未知类型节点的代码变更被检出",
      "node #ball" in (root / "mind-spec" / "pending").read_text(encoding="utf-8"), out)

# ---- 8. 边界：不认识的语句不会被误当成节点 ----------------------------------

root = future_repo(
    "product p  #p\n"
    "  page 首页  #home\n"
    "    note: 详见 #3.2 节\n"
    "  page 详情  #detail\n"
)
doc = Document.load(root)
check("正文里的 # 不被当成节点", "3.2" not in doc.nodes and len(doc.nodes) == 3, str(list(doc.nodes)))
check("未知语句只提示不报错", not doc.errors, "; ".join(str(i) for i in doc.errors))

# 未知类型 + 未知写法：整行保留，不进树。进树就可能被引用、被校验、被写入牵连。
root = future_repo(
    "product p  #p\n"
    "  page 首页  #home\n"
    "  widget 悬浮球  #ball  @since=2\n"
    "  page 详情  #detail\n"
)
doc = Document.load(root)
check("未知类型带未知写法不进树", "ball" not in doc.nodes, str(list(doc.nodes)))
check("已知节点不受影响", set(doc.nodes) == {"p", "home", "detail"}, str(list(doc.nodes)))
check("该情形零错误", not doc.errors, "; ".join(str(i) for i in doc.errors))
snapshot = index(root)
code, out = run("rm", "home", str(root))
check("删除不受影响", code == 0, out)
check("未知类型行仍在文件里", "  widget 悬浮球  #ball  @since=2\n" in index(root))

# 未知类型 + 规范写法：进树，但写入侧一律拒绝
root = future_repo(
    "product p  #p\n"
    "  page 首页  #home\n"
    "  widget 悬浮球  #ball  refs=src/ball.ets\n"
)
doc = Document.load(root)
check("未知类型带规范写法进树", "ball" in doc.nodes, str(list(doc.nodes)))
snapshot = index(root)
code, out = run("rm", "ball", str(root))
check("但不能删它", code == 1 and "不认识的类型" in out, out)
code, out = run("move", "home", "--under", "ball", str(root))
check("也不能移到它下面", code == 1 and "不认识" in out, out)
check("文件未被改动", index(root) == snapshot)

print(f"\n全部通过（{PASSED} 项）")
