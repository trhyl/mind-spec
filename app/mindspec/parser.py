"""行式大纲解析器。

语法：

    缩进 2 空格 = 层级；顺序 = 从上到下
    行首第一个词 = 类型
    类型之后到 # 之前 = 名称（不需要引号，名称含空格也没问题）
    #id = 稳定标识
    #id 之后是 key=value，顺序不敏感
    -> #id = 引用
    缩进后行首是 # = 注释
    #!mind-spec <n> = 格式版本声明（可选）
    desc "..." = 自由描述（唯一可手改的部分），必须紧跟所属节点行、
                  写在它的子节点之前，缩进比节点深 2 格；
                  内容里的双引号写成 \\"，反斜杠写成 \\\\

结构层（缩进、类型、id、父子关系、引用、key=value）只能由工具改；
描述层（desc 引号内的文字）可以由人直接手改。

读取宽松、写入严格：

    读：不认识的类型 / 字段 / 写法 / 整行语句 → 原样保留 + 报提示，文档照常可用
    写：新增类型或字段必须本工具认识，否则由 writer 拒绝

「原样保留」不是口号，是三条实现约束：
  1. 未知 token 记进 Node.tail，写回时逐字吐回，顺序不变
  2. 不认识的整行语句不进入树，但也不报错——它留在文件里，
     而写入只动目标行，所以它不会被顺手重排或删掉
  3. 不认识的类型不做字段与嵌套校验（不知道规则 ≠ 都不允许）
"""

from __future__ import annotations

import re

from .model import ERROR, SUPPORTED_FORMAT_VERSION, WARNING, Issue, Node, TYPES

ID_RE = re.compile(r"^#([A-Za-z0-9][A-Za-z0-9_.\-]*)$")
# 「像类型名」：字母开头、只含字母数字下划线连字符。
# 只有像类型名的未知词才可能是新版本新增的节点类型。
TYPE_LIKE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_\-]*$")
# 读取侧放宽字段名的字符集：将来可能出现 data-foo= / x.y= 之类的写法。
FIELD_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_.\-]*)=(.*)$")
# 写入侧仍只允许规范字段名，见 writer.check_field。
STRICT_FIELD_RE = re.compile(r"^[a-z][a-z0-9_]*$")
DESC_START_RE = re.compile(r'^desc(?=[\s"]|$)')
DESC_RE = re.compile(r'^desc\s+"((?:[^"\\]|\\.)*)"\s*$')
DIRECTIVE_RE = re.compile(r"^#!\s*mind-spec\s+(\d+)\s*$")
# 字段值可以带引号（含空格与转义）；其余按空白切分。
TOKEN_RE = re.compile(r'[A-Za-z_][A-Za-z0-9_.\-]*="(?:[^"\\]|\\.)*"|\S+')

# tail 里每一项的种类
T_FIELD = "field"
T_LINK = "link"
T_RAW = "raw"


def unescape(text: str) -> str:
    """把 \\" 与 \\\\ 还原。只处理这两个转义，别的反斜杠原样保留。"""
    return re.sub(r'\\(["\\])', r"\1", text)


def escape(text: str) -> str:
    """写回时转义，保证渲染结果能被同一个解析器读回。"""
    return text.replace("\\", "\\\\").replace('"', '\\"')


def quote_value(value: str) -> str:
    """字段值的写法：含空格、引号、反斜杠或为空时加引号并转义。"""
    if value == "" or any(ch.isspace() for ch in value) or '"' in value or "\\" in value:
        return f'"{escape(value)}"'
    return value


def unquote_value(raw: str) -> str:
    if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
        return unescape(raw[1:-1])
    return raw


def render_head(
    indent: int,
    typ: str,
    name: str,
    node_id: str,
    fields: dict[str, str],
    links: list[str],
    tail: list[tuple[str, str]] | None = None,
) -> str:
    """渲染节点行。

    tail 记录 #id 之后各项的原始顺序，写回时按它吐回去——不认识的写法
    因此留在原位，不会被挪到行尾。没在 tail 里的字段与引用（新增的）追加在末尾。
    """
    head = f"{' ' * indent}{typ} {name}  #{node_id}"
    done_fields: set[str] = set()
    done_links: set[str] = set()
    for kind, key in tail or []:
        if kind == T_FIELD:
            if key in fields and key not in done_fields:
                head += f"  {key}={quote_value(fields[key])}"
                done_fields.add(key)
        elif kind == T_LINK:
            if key in links and key not in done_links:
                head += f"  -> #{key}"
                done_links.add(key)
        else:
            head += f"  {key}"  # 不认识的写法，逐字吐回
    for key, value in fields.items():
        if key not in done_fields:
            head += f"  {key}={quote_value(value)}"
    for target in links:
        if target not in done_links:
            head += f"  -> #{target}"
    return head


def parse_text(text: str, filename: str) -> tuple[list[Node], list[Issue]]:
    """解析一个文件，返回顶层节点与问题列表。"""
    issues: list[Issue] = []
    roots: list[Node] = []
    stack: list[tuple[int, Node]] = []
    # 不认识的整行语句的缩进。它下面的行同样原样保留，不并入任何节点。
    barriers: list[int] = []

    for lineno, raw in enumerate(text.splitlines(), start=1):
        stripped = raw.strip()
        if not stripped:
            continue

        if stripped.startswith("#!"):
            match = DIRECTIVE_RE.match(stripped)
            if match:
                version = int(match.group(1))
                if version > SUPPORTED_FORMAT_VERSION:
                    issues.append(
                        Issue(
                            filename,
                            lineno,
                            f"文档声明格式版本 {version}，本工具只支持到 "
                            f"{SUPPORTED_FORMAT_VERSION}；已拒绝读写，请升级工具",
                        )
                    )
                continue
            issues.append(
                Issue(filename, lineno, "不认识的指令行，已原样保留", WARNING)
            )
            continue
        if stripped.startswith("#"):
            continue

        leading = raw[: len(raw) - len(raw.lstrip())]
        indent = len(leading)

        while barriers and indent <= barriers[-1]:
            barriers.pop()
        if barriers:
            issues.append(
                Issue(
                    filename,
                    lineno,
                    "位于不认识的语句之下，整行原样保留，未并入任何节点",
                    WARNING,
                )
            )
            continue

        if "\t" in leading:
            issues.append(Issue(filename, lineno, "缩进不能用 Tab，请用 2 个空格"))
            continue
        if indent % 2:
            issues.append(
                Issue(filename, lineno, f"缩进必须是 2 的倍数，当前 {indent} 个空格")
            )
            continue

        if DESC_START_RE.match(stripped):
            _attach_desc(stripped, indent, filename, lineno, stack, issues)
            continue

        # 不认识的整行语句：类型不认识，且行里没有可用的 #id。
        # 有 #id 的算「未知类型的节点」，进树；没有的无法安全归位，只保留。
        if not _looks_like_node(stripped):
            issues.append(
                Issue(
                    filename,
                    lineno,
                    f"不认识的语句（{stripped.split()[0]!r} 开头，且没有 #id），"
                    "已原样保留，未进入结构树；写入不会动它",
                    WARNING,
                )
            )
            barriers.append(indent)
            continue

        node, node_issues = _parse_node_line(stripped, filename, lineno)
        issues.extend(node_issues)

        if stack and indent > stack[-1][0] + 2:
            issues.append(
                Issue(
                    filename,
                    lineno,
                    f"缩进跳级：上一行缩进 {stack[-1][0]}，当前 {indent}",
                )
            )
        while stack and stack[-1][0] >= indent:
            stack.pop()
        parent = stack[-1][1] if stack else None
        if parent is None and indent > 0:
            issues.append(Issue(filename, lineno, "首个节点必须顶格"))
        node.parent_type = parent.type if parent else None
        (parent.children if parent else roots).append(node)
        stack.append((indent, node))

    return roots, issues


def _looks_like_node(line: str) -> bool:
    """这行能不能当节点看。

    认识的类型一律当节点（哪怕写坏了，也要报结构错误而不是悄悄丢掉）。

    不认识的类型要当节点，必须同时满足四条——否则正文里碰巧出现的 #id
    会被误当成节点，进而报出「id 重复」这类错误，把整份文档卡住：

      1. 类型像标识符（不是 `note:` 这种带标点的词）
      2. 名称非空
      3. # 后面第一个 token 是合法 #id
      4. #id 之后的每个 token 都是 key=value 或 -> #id

    第 4 条是安全边界：不认识的类型 + 不认识的写法，宁可整行当「不认识的语句」
    原样保留，也不进树。进树就意味着可能被引用、被校验、被写入牵连。
    """
    parts = line.split(None, 1)
    typ = parts[0]
    if typ in TYPES:
        return True
    if not TYPE_LIKE_RE.match(typ):
        return False
    tail = parts[1] if len(parts) > 1 else ""
    cut = tail.find("#")
    if cut == -1 or not tail[:cut].strip():
        return False
    tokens = TOKEN_RE.findall(tail[cut:])
    if not tokens or not ID_RE.match(tokens[0]):
        return False
    i = 1
    while i < len(tokens):
        if tokens[i] == "->":
            if i + 1 >= len(tokens) or not ID_RE.match(tokens[i + 1]):
                return False
            i += 2
            continue
        if not FIELD_RE.match(tokens[i]):
            return False
        i += 1
    return True


def _attach_desc(
    line: str,
    indent: int,
    filename: str,
    lineno: int,
    stack: list[tuple[int, Node]],
    issues: list[Issue],
) -> None:
    match = DESC_RE.match(line)
    if not match:
        issues.append(
            Issue(filename, lineno, 'desc 必须写成 desc "内容"，且内容不能跨行')
        )
        return
    if not stack:
        issues.append(Issue(filename, lineno, "desc 前面没有所属节点"))
        return
    owner = stack[-1][1]
    # desc 必须紧跟它的节点行、写在子节点之前：解析器按「最近入栈的节点」归属，
    # 缩进不对齐就意味着它可能挂错节点。挂错是静默错误，必须报出来。
    expected = stack[-1][0] + 2
    if indent != expected:
        issues.append(
            Issue(
                filename,
                lineno,
                f"desc 的缩进应为 {expected}（比所属节点 #{owner.id} 深 2 格），"
                f"当前 {indent}；desc 必须紧跟所属节点行，写在它的子节点之前",
            )
        )
        return
    if owner.desc is not None:
        issues.append(Issue(filename, lineno, f"节点 #{owner.id} 出现了两条 desc"))
        return
    owner.desc = unescape(match.group(1))


def _parse_node_line(
    line: str, filename: str, lineno: int
) -> tuple[Node, list[Issue]]:
    issues: list[Issue] = []
    parts = line.split(None, 1)
    typ = parts[0]
    tail_text = parts[1] if len(parts) > 1 else ""

    if typ not in TYPES:
        issues.append(
            Issue(
                filename,
                lineno,
                f"不认识的类型 {typ!r}：节点与子树原样保留，但不对它做字段与嵌套校验；"
                "写入侧不接受这个类型",
                WARNING,
            )
        )

    cut = tail_text.find("#")
    if cut == -1:
        name, rest = tail_text.strip(), ""
    else:
        name, rest = tail_text[:cut].strip(), tail_text[cut:]

    node_id = ""
    fields: dict[str, str] = {}
    links: list[str] = []
    tail: list[tuple[str, str]] = []

    tokens = TOKEN_RE.findall(rest)
    if tokens:
        id_match = ID_RE.match(tokens[0])
        if id_match:
            node_id = id_match.group(1)
        else:
            issues.append(Issue(filename, lineno, f"非法 id {tokens[0]!r}"))

        i = 1
        while i < len(tokens):
            token = tokens[i]
            if token == "->":
                if i + 1 >= len(tokens):
                    issues.append(Issue(filename, lineno, "-> 后面缺少 #id"))
                    i += 1
                    continue
                target = ID_RE.match(tokens[i + 1])
                if target:
                    links.append(target.group(1))
                    tail.append((T_LINK, target.group(1)))
                else:
                    issues.append(
                        Issue(
                            filename,
                            lineno,
                            f"-> 后面必须是 #id，实际是 {tokens[i + 1]!r}",
                        )
                    )
                i += 2
                continue

            field_match = FIELD_RE.match(token)
            if not field_match:
                # 不认识的写法：保留原文与位置，写回时逐字吐回。
                tail.append((T_RAW, token))
                issues.append(
                    Issue(
                        filename,
                        lineno,
                        f"不认识的写法 {token!r}，已原样保留；"
                        "本工具只认识 key=value 与 -> #id",
                        WARNING,
                    )
                )
                i += 1
                continue
            key, raw_value = field_match.group(1), field_match.group(2)
            value = unquote_value(raw_value)
            if key in fields:
                issues.append(Issue(filename, lineno, f"字段 {key} 重复"))
            fields[key] = value
            tail.append((T_FIELD, key))
            i += 1

    if not name:
        issues.append(Issue(filename, lineno, "缺少名称"))
    if not node_id:
        issues.append(Issue(filename, lineno, "缺少 #id"))

    node = Node(
        id=node_id,
        type=typ,
        name=name,
        fields=fields,
        links=links,
        file=filename,
        line=lineno,
        tail=tail,
    )
    return node, issues
