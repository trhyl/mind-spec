"""节点模型与类型体系。

类型体系只回答一件事：这份说明书要记什么。它必须对任何产物形态成立
（界面产品、非界面服务、库、命令行工具），所以规则按两条独立的线划分：

1. 包含关系 —— 谁装谁：

     product     装 page / capability
     page        装 region
     overlay     装 region
     region      装 region / element
     element     装 element
     capability  装 region

2. 可挂载 —— 谁都能有：

     overlay     浮层挂在它所属的界面上下文上，不属于「包含」。
     event       触发源可以是用户动作、生命周期或外部系统，
                 所以元素、区域、页面、能力下面都可以有事件。
     constraint  边界是被多处共享的规则，不属于某个模块。

event 与 constraint 是叶子，不能再装东西；overlay 是唯一「可挂载且还能继续装」的类型。

两条线分开，是为了规则能一句话说清，校验报错时也能指出到底是哪条不成立。

扩展性约定（详见 docstring 末尾的「前向兼容」）：
类型与字段的白名单只约束**写入**，不约束**读取**。读到一个不认识的东西，
原样保留 + 报提示，绝不报错、绝不丢。
"""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field as dc_field

# 本工具能正确读写的格式版本。文档用 `#!mind-spec <n>` 声明自己的版本；
# 声明高于此值时，本工具拒绝读写——宁可停下，也不要用旧规则去改一份新文档。
SUPPORTED_FORMAT_VERSION = 1

# 每类允许的子类型与专属字段。
# children 只写「包含关系」，可挂载类型另见 MOUNTABLE。
TYPES: dict[str, dict[str, set[str]]] = {
    # 一个可交付产物：应用、站点、服务、库、命令行工具都算。
    #   kind  产物形态，自由文本。建议值：app / web / miniapp / desktop /
    #         service / sdk / cli / lib。不设枚举，新形态不会被挡在外面。
    #   stack 技术栈，逗号分隔。生成方从仓库读出后写进来，人据此核对判断对不对。
    #   scope 本产物的代码范围，逗号分隔的路径前缀，用于过滤「未被覆盖的改动」。
    "product": {"children": {"page", "capability"}, "fields": {"kind", "stack", "scope"}},
    # 一个可独立到达的界面单元：页面、窗口、面板、屏。
    #   kind  形态或角色，自由文本（根视图 / 次级视图 / 详情 …）
    #   route 如何到达它，自由文本（路由路径 / 路由名 / 窗口名）
    "page": {"children": {"region"}, "fields": {"kind", "route"}},
    # 挂在界面上下文上的浮层：弹窗、抽屉、菜单、气泡。不是路由。
    "overlay": {"children": {"region"}, "fields": set()},
    # 界面内的容器或区域。子节点顺序有意义（从上到下）。
    #   layout 布局形态，自由文本
    "region": {"children": {"region", "element"}, "fields": {"layout"}},
    # 可见或可交互的元素。元素可以嵌套元素（卡片里的按钮）。
    #   kind 元素形态，自由文本
    "element": {"children": {"element"}, "fields": {"kind"}},
    # 非界面能力：服务、接口、后台任务、推送、存储、第三方集成、对端页面。
    # 能力可能有界面（对端落地页），所以允许装 region；纯后台能力不装就是了。
    #   kind 能力形态，自由文本
    "capability": {"children": {"region"}, "fields": {"kind"}},
    # 一个触发与它的效果。
    #   trigger 触发条件，自由文本（用户动作 / 生命周期 / 定时 / 外部消息）
    #   effect  效果，自由文本，一行
    "event": {"children": set(), "fields": {"trigger", "effect"}},
    # 被多处引用的规则与边界。
    "constraint": {"children": set(), "fields": set()},
}

# 任何类型都允许挂的子类型。
MOUNTABLE = {"overlay", "event", "constraint"}

# 叶子类型：不能再装任何东西，连可挂载类型也不行。
LEAF = {"event", "constraint"}

# 任何类型都允许的字段。
#   refs        关联的代码路径，逗号分隔，用于失效检测
#   verified    上一次与代码核对通过的 commit sha，由工具写入
#   verified_by 谁给出的核对结论，由工具写入。人据此判断该不该信这条结论
COMMON_FIELDS = {"refs", "verified", "verified_by"}


def allowed_children(node_type: str) -> set[str] | None:
    """某类型下允许出现的子类型。类型不认识时返回 None——读不了规则，不做判断。"""
    spec = TYPES.get(node_type)
    if spec is None:
        return None
    if node_type in LEAF:
        return set()
    return spec["children"] | MOUNTABLE


def known_fields(node_type: str) -> set[str] | None:
    """某类型允许的字段。类型不认识时返回 None——无从判断，不等于「都不允许」。"""
    spec = TYPES.get(node_type)
    if spec is None:
        return None
    return spec["fields"] | COMMON_FIELDS


@dataclass
class Node:
    """一个节点。id 全局唯一，改名不改 id。"""

    id: str
    type: str
    name: str
    fields: dict[str, str] = dc_field(default_factory=dict)
    links: list[str] = dc_field(default_factory=list)  # -> #id 引用
    desc: str | None = None  # 自由描述，唯一可手改的部分
    children: list["Node"] = dc_field(default_factory=list)
    parent_type: str | None = None
    file: str = ""
    line: int = 0
    # #id 之后各项的原始顺序：("field", key) / ("link", target) / ("raw", 原文)。
    # 不认识的写法以 raw 记在这里，写回时逐字吐回——旧工具绝不能把新版本才有的
    # 语义抹掉，也不能顺手把字段顺序重排。
    tail: list[tuple[str, str]] = dc_field(default_factory=list)

    def walk(self):
        yield self
        for child in self.children:
            yield from child.walk()


ERROR = "error"
WARNING = "warning"


@dataclass
class Issue:
    """一条校验问题。绝不自动修复，只报告。

    level 区分两件事：
      error    结构层不成立，文档读不顺，写入必须先修好
      warning  读到了本工具不认识的东西，但原样保留了，文档仍然可用
    """

    file: str
    line: int
    message: str
    level: str = ERROR

    @property
    def is_error(self) -> bool:
        return self.level == ERROR

    def __str__(self) -> str:
        where = f"{self.file}:{self.line}" if self.line else self.file
        return f"{where}: {self.message}"


# ---------------------------------------------------------------- 前向兼容
#
# 节点会不断长出新属性，所以白名单只能约束写入侧：
#
#   读：不认识的字段 / 类型 / 写法 → 原样保留 + warning，文档照常可用
#   写：要新增一个字段或类型 → 必须本工具认识，否则拒绝（防拼写错误）
#   改：只动目标行，其余行一个字节都不碰，所以不认识的行也不会被顺手重排
#
# 三条合起来的效果：新版工具写出的文档，旧版工具能读、能看、能安全地改别的节点，
# 唯一不能做的是「也写一个它不认识的字段」——那本来就该由新版工具来写。
