"""结构层的唯一写入通道：按行做外科手术式改动，只动目标行。

三条硬约束：

1. **只改目标行。** 注释、空行、字段顺序、其余节点一律原样保留——不重排、
   不重写整份文件。人手改过的东西不能被工具顺手格式化掉。
2. **先校验再落盘。** 改动先写进临时目录重新解析校验，校验不通过就整体放弃，
   真实文件一个字节都不动。
3. **不替人做决定。** 删节点时如果还有节点引用它，直接拒绝并列出引用方，
   不自动解除引用；改 id 会同步更新所有引用，但要不要连子节点一起改由人指定。

写入侧严格、读取侧宽松（见 model.py 的「前向兼容」）：

- 要**新增**一个类型或字段，必须本工具认识，否则拒绝——防拼写错误。
- 文档里**已有**的不认识的东西，一律原样保留：不重排、不删除、不改写。
  所以新版工具写出的文档，旧版工具仍然能安全地改别的节点。

一个 id 可以在多个文件里出现（入口声明 + 分片补详情），所以每个改动都要先
决定改哪一处：优先改「已经带有这个内容」的那一处；找不到就改主出现处
（入口优先）；多处都有就报错要求人用 --file 指定。
"""

from __future__ import annotations

import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from .document import ENTRY_FILE, ENTRY_STEM, SKIP_STEMS, SUFFIX, Document
from .model import Node, TYPES, known_fields
from .parser import (
    DESC_START_RE,
    ID_RE,
    STRICT_FIELD_RE,
    T_LINK,
    escape,
    parse_text,
    render_head,
)

CONSTRAINT_FILE = "constraints.mspec"


class WriteError(RuntimeError):
    """写入被拒绝。消息直接给人看，不做二次包装。"""


# ---------------------------------------------------------------- 校验小工具


def check_id(node_id: str, what: str = "id") -> str:
    if not ID_RE.match(f"#{node_id}"):
        raise WriteError(
            f"非法 {what} {node_id!r}：只能用字母、数字、下划线、点、连字符，且以字母或数字开头"
        )
    return node_id


def check_type(typ: str) -> str:
    if typ not in TYPES:
        raise WriteError(
            f"未知类型 {typ!r}，允许：{', '.join(sorted(TYPES))}。"
            "文档里已有的未知类型会被原样保留，但本工具不能新建它。"
        )
    return typ


def check_name(name: str) -> str:
    name = name.strip()
    if not name:
        raise WriteError("名称不能为空")
    if "#" in name:
        raise WriteError(f"名称不能含 #（{name!r}）：# 之后会被解析成 id 与字段")
    if "\n" in name or "\r" in name:
        raise WriteError("名称不能换行")
    return name


def check_field(key: str, value: str) -> tuple[str, str]:
    if not STRICT_FIELD_RE.match(key):
        raise WriteError(
            f"非法字段名 {key!r}：写入侧只接受小写字母、数字、下划线，且以字母开头"
        )
    if "\n" in value or "\r" in value:
        raise WriteError(f"字段 {key} 的值不能换行")
    return key, value


def check_fields(typ: str, fields: dict[str, str]) -> None:
    """写入的字段必须是该类型认识的。

    读取侧对未知字段只提示，但写入侧必须拒绝——否则一个拼写错误
    （`verifed=`）会被当成「新版才有的字段」原样存下来，永远不生效。
    """
    allowed = known_fields(typ)
    if allowed is None:
        raise WriteError(
            f"类型 {typ!r} 本工具不认识，无从判断字段是否合法；"
            "文档里已有的未知类型会被原样保留，但本工具不能改它的字段"
        )
    for key, value in fields.items():
        check_field(key, value)
        if key not in allowed:
            hint = ", ".join(sorted(allowed)) or "无"
            raise WriteError(
                f"{typ} 不支持字段 {key}（允许：{hint}）。"
                "文档里已有的未知字段会被原样保留，但本工具不能新增它。"
            )


def require_known_type(typ: str, node_id: str) -> None:
    if typ not in TYPES:
        raise WriteError(
            f"#{node_id} 的类型 {typ!r} 本工具不认识，不能改它的结构。"
            "它会被原样保留；要改它请升级工具。"
        )


def check_desc(desc: str) -> str:
    if "\n" in desc or "\r" in desc:
        raise WriteError("desc 不能换行：一行一个 desc，长内容不属于这里")
    return desc


def check_link(target: str) -> str:
    target = target.lstrip("#")
    return check_id(target, "引用 id")


def indent_of(line: str) -> int:
    return len(line) - len(line.lstrip())


# ---------------------------------------------------------------- 数据结构


@dataclass
class Occurrence:
    """某个 id 在某个文件里的一次出现。"""

    node: Node
    file: str
    line: int  # 1-based
    indent: int
    parent_id: str | None

    @property
    def index(self) -> int:  # 0-based
        return self.line - 1

    @property
    def key(self) -> tuple[str, int]:
        return (self.file, self.line)


@dataclass
class Edit:
    """一次行级改动：把 [start, end) 换成 lines。"""

    file: str
    start: int
    end: int
    lines: list[str] = field(default_factory=list)


class Sheet:
    """一个文档目录的原始行，加上每个 id 的出现处索引。"""

    def __init__(self, spec_dir: Path) -> None:
        self.spec_dir = spec_dir
        self.files: dict[str, list[str]] = {}
        self.trailing_newline: dict[str, bool] = {}
        self.occs: dict[str, list[Occurrence]] = {}
        self.order: list[Occurrence] = []
        # 本工具不认识的整行语句（1-based 行号）。它们不在树里，
        # 但删除或移动块时会被缩进扫描连带波及——必须单独盯住。
        self.alien: dict[str, set[int]] = {}

        paths = [p for p in spec_dir.glob(f"*{SUFFIX}") if p.stem not in SKIP_STEMS]
        # 与 Document.load 保持同一加载顺序：入口在前。
        paths.sort(key=lambda p: (p.stem != ENTRY_STEM, p.stem))
        for path in paths:
            text = path.read_text(encoding="utf-8")
            self.files[path.name] = text.splitlines()
            self.trailing_newline[path.name] = text.endswith("\n")
            roots, issues = parse_text(text, path.name)
            self.alien[path.name] = {
                i.line for i in issues if not i.is_error and "不认识的语句" in i.message
            }
            for root in roots:
                self._index(root, path.name, self.files[path.name], None)

    def _index(self, node: Node, file: str, lines: list[str], parent_id: str | None) -> None:
        occ = Occurrence(node, file, node.line, indent_of(lines[node.line - 1]), parent_id)
        self.occs.setdefault(node.id, []).append(occ)
        self.order.append(occ)
        for child in node.children:
            self._index(child, file, lines, node.id)

    # ------------------------------------------------------------ 定位

    def require(self, node_id: str) -> list[Occurrence]:
        occs = self.occs.get(node_id)
        if not occs:
            raise WriteError(f"找不到节点 #{node_id}")
        return occs

    def pick(
        self,
        node_id: str,
        *,
        prefer=None,
        what: str = "",
        file: str | None = None,
    ) -> Occurrence:
        """决定改哪一处出现。规则见模块开头。"""
        occs = self.require(node_id)
        if file:
            name = file if file.endswith(SUFFIX) else file + SUFFIX
            hits = [o for o in occs if o.file == name]
            if not hits:
                where = ", ".join(sorted({o.file for o in occs}))
                raise WriteError(f"#{node_id} 不在 {name} 里；它出现在：{where}")
            return hits[0]
        if len(occs) == 1:
            return occs[0]
        if prefer is not None:
            hits = [o for o in occs if prefer(o.node)]
            if len(hits) == 1:
                return hits[0]
            if len(hits) > 1:
                where = ", ".join(sorted({o.file for o in hits}))
                raise WriteError(
                    f"#{node_id} 在多个文件里都有{what}，请用 --file 指定改哪一处：{where}"
                )
        return occs[0]

    def block_end(self, occ: Occurrence) -> int:
        """节点块的最后一行之后（0-based 开区间上界）。

        块 = 节点行 + 它下面所有缩进更深的非空行。行尾空行不算进块，
        免得删节点时把下一段前面的空行一起吃掉。
        """
        lines = self.files[occ.file]
        end = occ.index + 1
        i = end
        while i < len(lines):
            if not lines[i].strip():
                i += 1
                continue
            if indent_of(lines[i]) <= occ.indent:
                break
            end = i + 1
            i += 1
        return end

    def desc_index(self, occ: Occurrence) -> int | None:
        """desc 所在行。注释可以夹在节点行与 desc 之间，所以要扫，不能假定是下一行。"""
        lines = self.files[occ.file]
        for i in range(occ.index + 1, self.block_end(occ)):
            if indent_of(lines[i]) == occ.indent + 2 and DESC_START_RE.match(lines[i].strip()):
                return i
        return None

    def subtree_ids(self, occ: Occurrence) -> set[str]:
        return {n.id for n in occ.node.walk()}

    def guard_alien(self, file: str, start: int, end: int, what: str) -> None:
        """[start, end) 0-based 行范围内不能有不认识的整行语句。

        删除会丢掉它，移动会改它的缩进——两种都是替新版本改语义。
        """
        hits = sorted(line for line in self.alien.get(file, set()) if start < line <= end)
        if hits:
            raise WriteError(
                f"{what}的范围里有本工具不认识的整行语句（{file} 第 "
                f"{', '.join(str(n) for n in hits)} 行），"
                "不知道它的语义，不能连带删除或移动。请升级工具。"
            )

    # ------------------------------------------------------------ 落盘

    def commit(self, edits: list[Edit]) -> list[str]:
        """把改动落到临时目录重新校验，通过才写回真实文件。返回被改动的文件名。"""
        real: list[Edit] = []
        for e in edits:
            current = self.files[e.file][e.start : e.end]
            if current != e.lines:
                real.append(e)
        if not real:
            return []

        by_file: dict[str, list[Edit]] = {}
        for e in real:
            by_file.setdefault(e.file, []).append(e)

        new_files: dict[str, list[str]] = {}
        for name, group in by_file.items():
            group.sort(key=lambda e: (e.start, e.end))
            for a, b in zip(group, group[1:]):
                if a.end > b.start:
                    raise WriteError("内部错误：改动范围重叠，已放弃")
            lines = list(self.files[name])
            # 从后往前应用，前面的行号不受影响。
            for e in reversed(group):
                lines[e.start : e.end] = e.lines
            new_files[name] = lines

        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            for path in self.spec_dir.iterdir():
                if path.is_file():
                    shutil.copy2(path, tmpdir / path.name)
            for name, lines in new_files.items():
                (tmpdir / name).write_text(self._text(name, lines), encoding="utf-8")
            doc = Document.load(tmpdir.parent, tmpdir)
            # 只有 error 拦写入。warning 是「读到了不认识的东西」，
            # 挡住写入就等于旧工具无法维护新文档——那正是要避免的。
            if doc.errors:
                detail = "\n".join(f"  {issue}" for issue in doc.errors)
                raise WriteError(f"改动会让文档校验不通过，已整体放弃：\n{detail}")

        for name, lines in new_files.items():
            (self.spec_dir / name).write_text(self._text(name, lines), encoding="utf-8")
        return sorted(new_files)

    def _text(self, name: str, lines: list[str]) -> str:
        text = "\n".join(lines)
        if self.trailing_newline.get(name, True):
            text += "\n"
        return text

    # ------------------------------------------------------------ 增

    def add(
        self,
        *,
        node_id: str,
        typ: str,
        name: str,
        parent_id: str | None = None,
        fields: dict[str, str] | None = None,
        links: list[str] | None = None,
        desc: str | None = None,
        before: str | None = None,
        after: str | None = None,
        file: str | None = None,
    ) -> list[Edit]:
        check_id(node_id)
        check_type(typ)
        name = check_name(name)
        if node_id in self.occs:
            raise WriteError(f"id #{node_id} 已存在；新增节点请换一个 id")
        fields = dict(fields or {})
        check_fields(typ, fields)
        links = [check_link(t) for t in (links or [])]
        if desc is not None:
            check_desc(desc)
        if before and after:
            raise WriteError("--before 与 --after 只能给一个")

        if parent_id is None:
            target_file = file or (
                CONSTRAINT_FILE if typ == "constraint" else ENTRY_FILE
            )
            target_file = (
                target_file if target_file.endswith(SUFFIX) else target_file + SUFFIX
            )
            if target_file not in self.files:
                # 允许新建分片文件；顶格节点是否合法由校验把关。
                self.files[target_file] = []
                self.trailing_newline[target_file] = True
            parent_occ = None
            indent = 0
        else:
            parent_occ = self.pick(
                parent_id, prefer=lambda n: bool(n.children), what="子节点"
            )
            require_known_type(parent_occ.node.type, parent_id)
            if file:
                name_ = file if file.endswith(SUFFIX) else file + SUFFIX
                hits = [o for o in self.require(parent_id) if o.file == name_]
                if not hits:
                    raise WriteError(f"#{parent_id} 不在 {name_} 里")
                parent_occ = hits[0]
            target_file = parent_occ.file
            indent = parent_occ.indent + 2

        lines = self.files[target_file]
        head = render_head(indent, typ, name, node_id, fields, links)
        new_lines = [head]
        if desc is not None:
            new_lines.append(f"{' ' * (indent + 2)}desc \"{escape(desc)}\"")

        if before or after:
            sib_id = before or after
            sibs = [o for o in self.require(sib_id) if o.file == target_file]
            if not sibs:
                raise WriteError(f"#{sib_id} 不在 {target_file} 里，无法定位插入位置")
            sib = sibs[0]
            if sib.parent_id != parent_id:
                raise WriteError(
                    f"#{sib_id} 不是 #{parent_id} 的直接子节点，不能用它定位插入位置"
                    if parent_id
                    else f"#{sib_id} 不是顶格节点，不能用它定位插入位置"
                )
            pos = sib.index if before else self.block_end(sib)
        elif parent_occ is None:
            pos = len(lines)
        else:
            pos = self.block_end(parent_occ)

        return [Edit(target_file, pos, pos, new_lines)]

    # ------------------------------------------------------------ 改

    def update(
        self,
        node_id: str,
        *,
        name: str | None = None,
        typ: str | None = None,
        new_id: str | None = None,
        cascade: bool = False,
        set_fields: dict[str, str] | None = None,
        unset_fields: list[str] | None = None,
        add_links: list[str] | None = None,
        remove_links: list[str] | None = None,
        desc: str | None = None,
        clear_desc: bool = False,
        file: str | None = None,
        prefer=None,
    ) -> tuple[list[Edit], dict[str, str]]:
        """返回（改动列表, id 改名映射）。

        prefer 用来覆盖字段出现处的选择规则（比如写 verified 时优先写到带 refs 的那一处）。
        """
        occs = self.require(node_id)
        require_known_type(occs[0].node.type, node_id)
        set_fields = dict(set_fields or {})
        unset_fields = list(unset_fields or [])
        add_links = [check_link(t) for t in (add_links or [])]
        remove_links = [check_link(t) for t in (remove_links or [])]
        target_type = typ if typ is not None else occs[0].node.type
        if set_fields:
            check_fields(target_type, set_fields)
        # 删一个本工具不认识的字段，等于替新版本决定它的语义——不做。
        unknown_unset = [k for k in unset_fields if k not in (known_fields(target_type) or set())]
        if unknown_unset:
            raise WriteError(
                f"不能删除本工具不认识的字段 {', '.join(unknown_unset)}："
                "不知道它的语义，删掉可能破坏新版本才有的信息。请升级工具。"
            )
        if name is not None:
            name = check_name(name)
        if typ is not None:
            check_type(typ)
        if desc is not None:
            check_desc(desc)
        if desc is not None and clear_desc:
            raise WriteError("--desc 与 --clear-desc 不能同时给")
        if not any(
            [
                name is not None,
                typ is not None,
                new_id,
                set_fields,
                unset_fields,
                add_links,
                remove_links,
                desc is not None,
                clear_desc,
            ]
        ):
            raise WriteError("没有要改的内容")

        # 改 id：同步所有引用；cascade 时连子节点 id 一起改。
        rename: dict[str, str] = {}
        if new_id:
            check_id(new_id, "新 id")
            if new_id != node_id:
                rename[node_id] = new_id
                if cascade:
                    prefix = node_id + "."
                    for oid in self.occs:
                        if oid.startswith(prefix):
                            rename[oid] = new_id + oid[len(node_id) :]
                for old, new in rename.items():
                    if new in self.occs and new not in rename:
                        raise WriteError(f"新 id #{new} 已被占用")
            elif cascade:
                raise WriteError("--new-id 与当前 id 相同")

        field_occ = link_occ = desc_occ = None
        selective = bool(set_fields or unset_fields or add_links or remove_links
                         or desc is not None or clear_desc)
        if file and not selective:
            raise WriteError(
                "--file 只在改字段、引用或描述时才有意义："
                "名称、类型、id 在所有出现处都必须一致，会一起改"
            )
        if set_fields or unset_fields:
            keys = set(set_fields) | set(unset_fields)
            field_occ = self.pick(
                node_id,
                prefer=prefer or (lambda n: any(k in n.fields for k in keys)),
                what="该字段",
                file=file,
            )
        if add_links or remove_links:
            targets = set(add_links) | set(remove_links)
            link_occ = self.pick(
                node_id,
                prefer=lambda n: any(t in n.links for t in targets),
                what="该引用",
                file=file,
            )
        if desc is not None or clear_desc:
            desc_occ = self.pick(
                node_id,
                prefer=lambda n: n.desc is not None,
                what=" desc",
                file=file,
            )

        edits: list[Edit] = []
        for occ in self.order:
            own = occ.node.id == node_id
            renamed = occ.node.id in rename
            link_renamed = any(t in rename for t in occ.node.links)
            touched = (
                own
                or renamed
                or link_renamed
                or occ is field_occ
                or occ is link_occ
                or occ is desc_occ
            )
            # 与本次改动无关的出现处一个字节都不碰——不重渲染、不比对。
            if not touched:
                continue

            nid = rename.get(occ.node.id, occ.node.id)
            typ_ = typ if (typ and own) else occ.node.type
            name_ = name if (name and own) else occ.node.name
            fields = dict(occ.node.fields)
            links = [rename.get(t, t) for t in occ.node.links]
            tail = [
                (kind, rename.get(key, key)) if kind == T_LINK else (kind, key)
                for kind, key in occ.node.tail
            ]
            if occ is field_occ:
                for key in unset_fields:
                    fields.pop(key, None)
                fields.update(set_fields)
            if occ is link_occ:
                for target in remove_links:
                    if target in links:
                        links.remove(target)
                for target in add_links:
                    if target not in links:
                        links.append(target)

            head = render_head(occ.indent, typ_, name_, nid, fields, links, tail)
            if head != self.files[occ.file][occ.index]:
                edits.append(Edit(occ.file, occ.index, occ.index + 1, [head]))

            if occ is desc_occ:
                at = self.desc_index(occ)
                if clear_desc:
                    if at is None:
                        raise WriteError(f"#{node_id} 没有 desc，无需清除")
                    edits.append(Edit(occ.file, at, at + 1, []))
                else:
                    text = f"{' ' * (occ.indent + 2)}desc \"{escape(desc or '')}\""
                    if at is None:
                        edits.append(Edit(occ.file, occ.index + 1, occ.index + 1, [text]))
                    else:
                        edits.append(Edit(occ.file, at, at + 1, [text]))

        return edits, rename

    # ------------------------------------------------------------ 移

    def move(
        self,
        node_id: str,
        *,
        under: str,
        before: str | None = None,
        after: str | None = None,
        file: str | None = None,
    ) -> list[Edit]:
        occs = self.require(node_id)
        if len(occs) > 1 and not file:
            where = ", ".join(sorted({o.file for o in occs}))
            raise WriteError(
                f"#{node_id} 在多个文件里出现（{where}），移动会改变它的声明位置；"
                "请用 --file 指定要移动的那一处"
            )
        src = self.pick(node_id, file=file)
        require_known_type(src.node.type, node_id)

        if under == node_id or under in self.subtree_ids(src):
            raise WriteError(f"不能把 #{node_id} 移到它自己的子树里")
        parent_occs = self.require(under)
        require_known_type(parent_occs[0].node.type, under)
        same_file = [o for o in parent_occs if o.file == src.file]
        candidates = same_file or parent_occs
        with_children = [o for o in candidates if o.node.children]
        if len(with_children) > 1:
            where = ", ".join(sorted({o.file for o in with_children}))
            raise WriteError(f"#{under} 在多个文件里都有子节点，无法决定移到哪里：{where}")
        parent_occ = with_children[0] if with_children else candidates[0]

        target_file = parent_occ.file
        if before or after:
            sib_id = before or after
            sibs = [o for o in self.require(sib_id) if o.file == target_file]
            if not sibs:
                raise WriteError(f"#{sib_id} 不在 {target_file} 里，无法定位插入位置")
            sib = sibs[0]
            if sib.parent_id != under:
                raise WriteError(f"#{sib_id} 不是 #{under} 的直接子节点")
            if sib_id in self.subtree_ids(src):
                raise WriteError(f"#{sib_id} 在要移动的子树里，不能用它定位")
            pos = sib.index if before else self.block_end(sib)
        else:
            pos = self.block_end(parent_occ)

        src_end = self.block_end(src)
        self.guard_alien(src.file, src.index, src_end, f"移动 #{node_id} ")
        delta = (parent_occ.indent + 2) - src.indent
        block = self.files[src.file][src.index : src_end]
        moved = [
            (" " * max(0, indent_of(line) + delta) + line.lstrip()) if line.strip() else line
            for line in block
        ]
        return [
            Edit(src.file, src.index, src_end, []),
            Edit(target_file, pos, pos, moved),
        ]

    # ------------------------------------------------------------ 删

    def remove(self, node_id: str) -> list[Edit]:
        occs = self.require(node_id)
        doomed = {node_id}
        for occ in occs:
            doomed |= self.subtree_ids(occ)

        # 删掉本工具不认识的东西，等于替新版本决定它没用——不做。
        alien = sorted(
            {n.id for occ in occs for n in occ.node.walk() if n.type not in TYPES}
        )
        if alien:
            raise WriteError(
                f"要删的子树里有本工具不认识的类型（{', '.join('#' + i for i in alien)}），"
                "不知道它们的语义，不能连带删除。请升级工具。"
            )

        referrers = []
        for occ in self.order:
            if occ.node.id in doomed:
                continue
            hit = [t for t in occ.node.links if t in doomed]
            if hit:
                referrers.append((occ, hit))
        if referrers:
            detail = "\n".join(
                f"  #{o.node.id}（{o.file}）引用了 {', '.join('#' + t for t in hit)}"
                for o, hit in referrers
            )
            raise WriteError(
                "还有节点在引用它，先解除引用再删除（mind-spec set <id> --unlink #"
                f"{node_id}）：\n{detail}"
            )

        ranges: dict[str, list[tuple[int, int]]] = {}
        for occ in self.order:
            if occ.node.id in doomed:
                end = self.block_end(occ)
                self.guard_alien(occ.file, occ.index, end, f"删除 #{occ.node.id} ")
                ranges.setdefault(occ.file, []).append((occ.index, end))

        edits: list[Edit] = []
        for name, spans in ranges.items():
            spans.sort()
            merged: list[list[int]] = []
            for start, end in spans:
                if merged and start <= merged[-1][1]:
                    merged[-1][1] = max(merged[-1][1], end)
                else:
                    merged.append([start, end])
            edits.extend(Edit(name, s, e, []) for s, e in merged)
        return edits


# ---------------------------------------------------------------- 入口


def require_clean(spec_dir: Path) -> Document:
    """写入前文档必须没有 error。往一份已经读不顺的文档里写，只会越写越乱。

    warning 不拦写入：那是「读到了不认识的东西」，文档仍然可用。
    """
    doc = Document.load(spec_dir.parent, spec_dir)
    if doc.errors:
        detail = "\n".join(f"  {issue}" for issue in doc.errors)
        raise WriteError(f"文档当前有校验错误，先修到零错误再写入：\n{detail}")
    return doc


def apply(spec_dir: Path, build) -> tuple[list[str], dict[str, str]]:
    """跑一次改动：先要求文档干净，再让 build(sheet) 产出改动，校验通过才落盘。

    返回（被改动的文件名, id 改名映射）。
    """
    require_clean(spec_dir)
    sheet = Sheet(spec_dir)
    result = build(sheet)
    edits, rename = result if isinstance(result, tuple) else (result, {})
    changed = sheet.commit(edits)
    return changed, rename
