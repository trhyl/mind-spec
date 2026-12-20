"""写入侧冒烟测试：直接运行 python3 app/tests/write_smoke.py，不依赖第三方库。

覆盖三件事：
  1. 结构层只能经由工具改，且只动目标行（注释、空行、其余节点原样保留）
  2. 非法改动必须被拒绝，且真实文件一个字节都不动（先校验再落盘）
  3. 核对结论的三条出路：agree 写 verified、conflict/unknown 写 review、裁决由人做
"""

from __future__ import annotations

import contextlib
import io
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mindspec import cli  # noqa: E402
from mindspec.document import Document  # noqa: E402

HERE = Path(__file__).resolve().parent
SAMPLE = HERE / "mind-spec"

PASSED = 0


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


def fresh() -> Path:
    """一份干净的样例副本，返回仓库根目录。"""
    root = Path(tempfile.mkdtemp())
    shutil.copytree(SAMPLE, root / "mind-spec")
    return root


def texts(root: Path) -> dict[str, str]:
    return {p.name: p.read_text(encoding="utf-8") for p in (root / "mind-spec").glob("*")}


def clean(root: Path) -> bool:
    return not Document.load(root).errors


# ---- 1. 只动目标行 ---------------------------------------------------------

root = fresh()
before = texts(root)
code, _ = run("add", "--id", "files.batch.card.menu", "--type", "element", "--name",
              "更多菜单", "--under", "files.batch.card", "--field", "kind=button",
              "--desc", "行尾「⋯」", str(root))
check("add 成功", code == 0)
after = texts(root)
check("只改了目标文件", set(after) - set(before) == set() and after["index.mspec"] == before["index.mspec"])
check("注释与空行原样保留", after["files.mspec"].startswith(before["files.mspec"].splitlines()[0]))
check("新节点写进正确位置", "      element 更多菜单  #files.batch.card.menu  kind=button" in after["files.mspec"])
check("desc 紧跟节点行", '        desc "行尾「⋯」"' in after["files.mspec"])
check("写完仍零问题", clean(root))

# 父节点在分片里已有子节点 → 新子节点落分片；父节点只在入口 → 落入口
code, _ = run("add", "--id", "files.titlebar.search", "--type", "element", "--name",
              "搜索框", "--under", "files.titlebar", str(root))
check("父节点有子节点时落分片", code == 0 and "#files.titlebar.search" in texts(root)["files.mspec"])
code, _ = run("add", "--id", "devices.titlebar", "--type", "region", "--name",
              "标题栏", "--under", "devices", str(root))
check("父节点无子节点时落主出现处（入口）", code == 0 and "#devices.titlebar" in texts(root)["index.mspec"])

# --before / --after 决定顺序
code, _ = run("add", "--id", "files.batch.first", "--type", "element", "--name", "首项",
              "--under", "files.batch", "--before", "files.batch.card", str(root))
lines = texts(root)["files.mspec"].splitlines()
check("before 插到指定兄弟之前",
      code == 0 and lines.index("    element 首项  #files.batch.first")
      < lines.index("    element 批次卡片  #files.batch.card"))

# 顶格约束落到 constraints.mspec
code, _ = run("add", "--id", "c-empty", "--type", "constraint", "--name", "空态要有提示",
              "--desc", "任何列表为空时都要给一句话", str(root))
check("顶格约束落 constraints.mspec", code == 0 and "#c-empty" in texts(root)["constraints.mspec"])

# ---- 2. 改字段 / 名称 / 描述 / 引用 -----------------------------------------

code, _ = run("set", "files.batch", "--name", "批次列表", "--field", "layout=grid",
              "--desc", "卡片网格", str(root))
text = texts(root)["files.mspec"]
check("改名与改字段", code == 0 and "region 批次列表  #files.batch  layout=grid" in text)
check("设置 desc", '    desc "卡片网格"' in text)
code, _ = run("set", "files.batch.card.tap", "--link", "#c-route", "--unlink",
              "#files.batch.overlay", str(root))
check("加引用去引用", code == 0 and "-> #c-route" in texts(root)["files.mspec"]
      and "-> #files.batch.overlay" not in texts(root)["files.mspec"])
# 把引用加回去，后面用它验证「改 id 会同步所有引用」
run("set", "files.batch.card.tap", "--link", "#files.batch.overlay", str(root))
code, _ = run("set", "files.batch", "--clear-desc", str(root))
check("清除 desc", code == 0 and "卡片网格" not in texts(root)["files.mspec"])

# 字段只写在带该字段的那一处
code, _ = run("set", "files", "--field", "refs=a.ets,b.ets", str(root))
check("跨文件字段写到带 refs 的那一处",
      code == 0 and "refs=a.ets,b.ets" in texts(root)["index.mspec"]
      and "refs=a.ets" not in texts(root)["files.mspec"])

# 改 id 同步所有引用；cascade 连带子节点
code, out = run("set", "files.batch", "--new-id", "files.group", "--cascade", str(root))
text = texts(root)["files.mspec"]
check("改 id 成功", code == 0)
check("子节点 id 一并改", "#files.group.card.share.tap" in text and "#files.batch." not in text)
check("引用同步改", "-> #files.group.overlay" in text)

# 描述层手改不被工具破坏
path = root / "mind-spec" / "files.mspec"
path.write_text(
    path.read_text(encoding="utf-8").replace("每个批次一张卡片", "人手改过的描述"),
    encoding="utf-8",
)
code, _ = run("set", "files.group", "--field", "layout=list", str(root))
check("手改 desc 不被工具覆盖", code == 0 and "人手改过的描述" in texts(root)["files.mspec"])

# ---- 3. 拒绝与回滚 ---------------------------------------------------------

root = fresh()
snapshot = texts(root)

code, out = run("add", "--id", "files", "--type", "page", "--name", "重复", "--under",
                "hi-transfer", str(root))
check("重复 id 被拒绝", code == 1 and "已存在" in out)

code, out = run("add", "--id", "x1", "--type", "widget", "--name", "X", "--under",
                "files", str(root))
check("未知类型被拒绝", code == 1 and "未知类型" in out)

code, out = run("add", "--id", "x2", "--type", "element", "--name", "带#号", "--under",
                "files.batch", str(root))
check("名称含 # 被拒绝", code == 1 and "不能含 #" in out)

code, out = run("add", "--id", "x3", "--type", "element", "--name", "X", "--under",
                "files.batch", "--link", "#nope", str(root))
check("引用不存在被拒绝并回滚", code == 1 and "引用 #nope 不存在" in out)

code, out = run("add", "--id", "x4", "--type", "region", "--name", "套娃", "--under",
                "files.batch.card.tap", str(root))
check("类型嵌套不成立被拒绝并回滚", code == 1 and "event 下不能放 region" in out)

code, out = run("rm", "files.batch.overlay", str(root))
check("删被引用的节点被拒绝", code == 1 and "还有节点在引用它" in out)

code, out = run("set", "files", "--file", "nope.mspec", "--field", "kind=x", str(root))
check("指定不存在的文件被拒绝", code == 1 and "不在 nope.mspec" in out)

code, out = run("set", "files", "--file", "files.mspec", "--name", "X", str(root))
check("改名称时 --file 无意义被拒绝", code == 1 and "所有出现处" in out)

check("所有拒绝都没有改动真实文件", texts(root) == snapshot)

# 脏文档拒绝写入
dirty = fresh()
(dirty / "mind-spec" / "index.mspec").write_text(
    (dirty / "mind-spec" / "index.mspec").read_text(encoding="utf-8").replace(
        "  page 设备页", "  region 设备页"), encoding="utf-8")
code, out = run("add", "--id", "x5", "--type", "element", "--name", "X", "--under",
                "files.batch", str(dirty))
check("文档有校验错误时拒绝写入", code == 1 and "先修到零错误" in out)

# ---- 4. 移动与删除 ---------------------------------------------------------

root = fresh()
code, _ = run("move", "files.titlebar", "--under", "files.batch", str(root))
text = texts(root)["files.mspec"]
check("合法移动成功", code == 0)
moved = [ln for ln in text.splitlines() if "#files.titlebar" in ln]
check("移动后缩进重排", len(moved) == 1 and moved[0].startswith("    region 顶部标题栏"),
      str(moved))
check("子树跟着一起移动并重排",
      "      desc \"标题栏交给 HDS" in text, text)

snapshot = texts(root)
code, out = run("move", "files.titlebar", "--under", "hi-transfer", str(root))
check("非法移动被拒绝并回滚", code == 1 and texts(root) == snapshot)

code, out = run("move", "files.batch", "--under", "files.batch.card", str(root))
check("不能移进自己的子树", code == 1 and "自己的子树" in out)

code, _ = run("set", "files.batch.card.tap", "--unlink", "#files.batch.overlay", str(root))
code, _ = run("rm", "files.batch.overlay", str(root))
check("解除引用后可以删除", code == 0 and "#files.batch.overlay" not in texts(root)["files.mspec"])
check("删除后仍零问题", clean(root))

# ---- 5. 核对结论 ----------------------------------------------------------


def git_repo() -> Path:
    root = Path(tempfile.mkdtemp())
    (root / "src").mkdir()
    (root / "src" / "a.ets").write_text("one\n", encoding="utf-8")
    (root / "src" / "b.ets").write_text("two\n", encoding="utf-8")
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t"}
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=root, check=True, env={**dict(__import__("os").environ), **env})
    spec = root / "mind-spec"
    spec.mkdir()
    (spec / "index.mspec").write_text(
        "product demo  #demo  kind=app  scope=src/\n"
        "  page 首页  #home  refs=src/a.ets\n"
        "  page 详情  #detail  refs=src/b.ets\n",
        encoding="utf-8",
    )
    return root


root = git_repo()
code, out = run("verify", "home", "--result", "agree", "--by", "agent-x", str(root))
check("agree 写 verified 与 verified_by", code == 0 and "verified=" in texts(root)["index.mspec"]
      and "verified_by=agent-x" in texts(root)["index.mspec"])

code, out = run("verify", "detail", "--result", "conflict", "--by", "agent-x", str(root))
check("conflict 缺依据被拒绝", code == 1 and "必须写全" in out)

code, out = run("verify", "detail", "--result", "conflict", "--by", "agent-x",
                "--doc", "文档写：详情页有分享按钮", "--code", "代码里没有分享按钮",
                "--evidence", "src/b.ets:1-1", str(root))
review = (root / "mind-spec" / "review").read_text(encoding="utf-8")
check("conflict 写进 review", code == 0 and "## 冲突" in review and "node #detail" in review)
check("conflict 不改文档", "verified" not in texts(root)["index.mspec"].split("#detail")[1])

code, out = run("verify", "detail", "--result", "agree", "--by", "agent-x", str(root))
check("有未裁决冲突时 agree 被拒绝", code == 1 and "resolve" in out)

code, out = run("resolve", "detail", "--decision", "keep-doc", "--by", "人", str(root))
review = (root / "mind-spec" / "review").read_text(encoding="utf-8")
check("裁决归档到已裁决", code == 0 and "## 已裁决" in review and 'decision "keep-doc"' in review)
check("裁决后冲突小节清空", "## 冲突" not in review)

code, out = run("verify", "detail", "--result", "agree", "--by", "agent-x", str(root))
check("裁决后可以 agree", code == 0)

code, out = run("verify", "home", "--result", "unknown", "--by", "agent-x",
                "--reason", "页面由配置生成，源码里找不到模板", "--evidence", "src/a.ets",
                str(root))
doc = Document.load(root)
check("unknown 保持待核对", code == 0 and doc.status(doc.nodes["home"]) == "待核对")
check("unknown 写进 review", "## 无法判断" in (root / "mind-spec" / "review").read_text(encoding="utf-8"))

code, out = run("verify", "home", "--result", "agree", "--by", "agent-x", str(root))
doc = Document.load(root)
check("重新核对通过后清掉 unknown", code == 0 and doc.status(doc.nodes["home"]) == "已核对")

# 改 id 同步 review
code, _ = run("verify", "detail", "--result", "conflict", "--by", "agent-x",
              "--doc", "d", "--code", "c", "--evidence", "src/b.ets", str(root))
code, _ = run("set", "detail", "--new-id", "detail-v2", str(root))
review = (root / "mind-spec" / "review").read_text(encoding="utf-8")
check("改 id 同步 review", code == 0 and "node #detail-v2" in review and "node #detail " not in review)

# refs 有未提交改动时拒绝
(root / "src" / "a.ets").write_text("one\ntwo\n", encoding="utf-8")
code, out = run("verify", "home", "--result", "agree", "--by", "agent-x", str(root))
check("refs 有未提交改动时拒绝写入 verified", code == 1 and "--allow-dirty" in out)
code, out = run("verify", "home", "--result", "agree", "--by", "agent-x",
                "--allow-dirty", str(root))
check("--allow-dirty 放行", code == 0)

# ---- 6. 闭环：pending → 核对 → pending 归零 --------------------------------

root = git_repo()
code, out = run("pending", str(root))
check("初次 pending 标出全部节点", code == 0 and "2 个节点待核对" in out, out)
check("从未核对进清单", "## 从未核对" in (root / "mind-spec" / "pending").read_text(encoding="utf-8"))
run("verify", "home", "--result", "agree", "--by", "agent-x", str(root))
code, out = run("pending", str(root))
check("核对一个后只剩一个", code == 0 and "1 个节点待核对" in out, out)

# 代码变更后重新变脏
(root / "src" / "b.ets").write_text("two\nthree\n", encoding="utf-8")
subprocess.run(["git", "commit", "-qam", "change b"], cwd=root, check=True,
               env={**dict(__import__("os").environ),
                    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})
code, out = run("pending", str(root))
check("代码变更让已核对节点重新变脏", code == 0 and "1 个节点待核对" in out
      and "代码已变更" in out, out)

run("verify", "detail", "--result", "agree", "--by", "agent-x", str(root))
code, out = run("pending", str(root))
check("全部核对后清单归零", code == 0 and "0 个节点待核对" in out, out)
doc = Document.load(root)
check("带 refs 的节点读回为已核对",
      all(doc.status(doc.nodes[i]) == "已核对" for i in ("home", "detail")))
check("没有 refs 也没有带 refs 祖先的节点是「未绑定」",
      doc.status(doc.nodes["demo"]) == "未绑定", doc.status(doc.nodes["demo"]))

# ---- 7. 状态跟随祖先 -------------------------------------------------------

root = git_repo()
run("add", "--id", "home.titlebar", "--type", "region", "--name", "标题栏",
    "--under", "home", str(root))
run("add", "--id", "home.titlebar.search", "--type", "element", "--name", "搜索框",
    "--under", "home.titlebar", str(root))
doc = Document.load(root)
check("未绑定节点跟随祖先的状态",
      doc.status(doc.nodes["home.titlebar.search"]) == "待核对",
      doc.status(doc.nodes["home.titlebar.search"]))

run("verify", "home", "--result", "agree", "--by", "agent-x", str(root))
doc = Document.load(root)
check("祖先核对后子树跟着变为已核对",
      doc.status(doc.nodes["home.titlebar.search"]) == "已核对")

code, out = run("verify", "home.titlebar", "--result", "agree", "--by", "agent-x", str(root))
check("自身没有 refs 的节点可以核对", code == 0, out)

# 祖先代码变更 → 子树跟着变脏
(root / "src" / "a.ets").write_text("one\ntwo\n", encoding="utf-8")
subprocess.run(["git", "commit", "-qam", "change a"], cwd=root, check=True,
               env={**dict(__import__("os").environ),
                    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})
run("pending", str(root))
doc = Document.load(root)
check("祖先变脏后子树不再显示已核对",
      doc.status(doc.nodes["home.titlebar.search"]) == "待核对",
      doc.status(doc.nodes["home.titlebar.search"]))

# 无从核对的节点要拒绝，而不是给一个永久的「已核对」
root = git_repo()
code, out = run("verify", "demo", "--result", "agree", "--by", "agent-x", str(root))
check("既无 refs 也无带 refs 祖先的节点拒绝核对", code == 1 and "无从核对" in out, out)

print(f"\n全部通过（{PASSED} 项）")
