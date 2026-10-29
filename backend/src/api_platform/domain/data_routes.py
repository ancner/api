"""Routes, bound methods and reserved fields (ADR-047); pure rules, no storage or HTTP.

A route is the outermost address (``/api/v1/{route}``). Methods are bound to it
(``/api/v1/{route}/{method}``) and the data models underneath are chosen by the ``model``
parameter. What a route can do is decided by its capabilities, which also decide the
reserved fields (``id`` always; ``status`` and ``claim_count`` with a status).
"""

import re
from dataclasses import dataclass, field
from typing import Literal

from api_platform.domain.data_rules import DataValidationError

Access = Literal["members", "key", "public"]
ACCESS: tuple[Access, ...] = ("members", "key", "public")
Group = Literal["submit", "claim", "read", "edit", "manage"]
# Who may call: one access mode per group. ``manage`` methods are always managers only.
# ``edit`` covers update/upsert/increment; delete-type methods (``manage``) are managers only.
ACCESS_GROUPS: tuple[str, ...] = ("submit", "claim", "read", "edit")

CODE_PATTERN = re.compile(r"^[a-z][a-z0-9_-]{2,31}$")

# Names a user field may not use: they are filled by the platform.
RESERVED_FIELDS = frozenset({"id", "status", "created_at", "updated_at", "claim_count", "version"})

# First path segments already served by fixed routes; a route may never shadow them.
RESERVED_ROUTE_CODES = frozenset(
    {
        "auth",
        "me",
        "users",
        "roles",
        "permissions",
        "audit",
        "audit-events",
        "tokens",
        "sessions",
        "devices",
        "tasks",
        "presence",
        "data-types",
        "data-records",
        "data-claims",
        "data-statistics",
        "data-publications",
        "data-routes",
        "public",
        "health",
        "docs",
        "openapi",
    }
)

CAPABILITIES = ("status", "claimable", "editable")


@dataclass(frozen=True)
class MethodSpec:
    name: str
    label: str
    group: Group
    needs: frozenset[str]
    implemented: bool
    summary: str


def _m(
    name: str,
    label: str,
    group: Group,
    summary: str,
    needs: tuple[str, ...] = (),
    implemented: bool = True,
) -> MethodSpec:
    return MethodSpec(name, label, group, frozenset(needs), implemented, summary)


CATALOG: dict[str, MethodSpec] = {
    spec.name: spec
    for spec in (
        _m("create", "新增", "submit", "新增一条数据，返回编号"),
        _m("batchCreate", "批量新增", "submit", "一次新增多条（最多100条，逐条成败）"),
        _m("get", "查询单条", "read", "按编号取一条完整数据"),
        _m("list", "列表查询", "read", "分页查询，可按状态和时间筛选，返回列表字段"),
        _m("count", "计数", "read", "按状态和时间统计条数"),
        _m("schema", "接口说明", "read", "返回模型字段、可用方法和状态列表"),
        _m("stateStats", "状态统计", "read", "各状态的条数", ("status",)),
        _m("updateState", "更新状态", "claim", "把某条数据改为指定状态", ("status",)),
        _m("batchUpdateState", "批量更新状态", "manage", "批量改状态（仅管理员）", ("status",)),
        _m("claim", "领取", "claim", "按规则领取一条，返回编号和字段", ("status", "claimable")),
        _m("release", "放回", "claim", "把领取的数据放回未使用", ("status", "claimable")),
        _m(
            "update",
            "修改",
            "edit",
            "按编号局部修改字段（可带 version 防止覆盖他人修改）",
            ("editable",),
        ),
        _m(
            "upsert",
            "新增或修改",
            "edit",
            "按唯一字段有则改无则增（模型须按字段去重）",
            ("editable",),
        ),
        _m("increment", "原子加减", "edit", "对数字字段加减一个数", ("editable",)),
        _m("delete", "删除", "manage", "按编号删除（仅管理员）", ("editable",)),
        _m("batchDelete", "批量删除", "manage", "按编号批量删除（仅管理员）", ("editable",)),
        _m("clear", "清空", "manage", "清空某模型全部数据（仅管理员，需确认）", ("editable",)),
        _m("exists", "是否存在", "read", "按去重字段判断数据是否已存在"),
        _m("import", "批量导入", "manage", "批量导入多条（最多200条，重复的跳过并汇总，仅管理员）"),
        _m("export", "导出", "read", "按编号顺序分批导出完整数据（每批最多100条，用 after 翻页）"),
        _m("search", "搜索", "read", "在列表显示字段的内容里按关键字搜索"),
    )
}
# Callers using older names keep working on the built-in route.
ALIASES = {"submit": "create", "result": "updateState"}

NEED_TEXT = {
    "status": "路由没有开启“状态”",
    "claimable": "路由没有开启“可领取”",
    "editable": "路由没有开启“可修改”",
}


# Storage knows four fixed states; a route may rename them (code + label) for its own use.
BASE_STATES: tuple[str, ...] = ("unused", "used", "disabled", "succeeded")
STATE_CODE_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,23}$")
LEASE_RANGE = (10, 604800)  # seconds a claimed record may stay claimed before it comes back


def default_states() -> dict[str, dict[str, str]]:
    return {
        "unused": {"code": "unused", "label": "未使用"},
        "used": {"code": "used", "label": "已使用"},
        "disabled": {"code": "disabled", "label": "已禁用"},
        "succeeded": {"code": "succeeded", "label": "已成功"},
    }


QUEUE_STATES: dict[str, dict[str, str]] = {
    "unused": {"code": "pending", "label": "待处理"},
    "used": {"code": "processing", "label": "处理中"},
    "disabled": {"code": "failed", "label": "失败"},
    "succeeded": {"code": "done", "label": "已完成"},
}


@dataclass(frozen=True)
class Preset:
    code: str
    label: str
    summary: str
    status: bool
    claimable: bool
    editable: bool
    methods: tuple[str, ...]
    available: bool = True
    states: dict[str, dict[str, str]] | None = None
    lease_seconds: int | None = None


PRESETS: dict[str, Preset] = {
    p.code: p
    for p in (
        Preset(
            "pool",
            "账号/卡密池",
            "有状态（未使用/已使用/已禁用/已成功），可领取",
            True,
            True,
            False,
            ("create", "batchCreate", "get", "list", "count", "schema", "stateStats")
            + ("updateState", "batchUpdateState", "claim", "release"),
        ),
        Preset(
            "inbox",
            "收集箱",
            "只存数据，没有状态，可查询",
            False,
            False,
            False,
            ("create", "batchCreate", "get", "list", "count", "schema"),
        ),
        Preset(
            "table",
            "数据表",
            "可修改、可删除的数据表",
            False,
            False,
            True,
            ("create", "batchCreate", "get", "list", "count", "exists", "schema")
            + ("update", "upsert", "increment", "delete", "batchDelete"),
        ),
        Preset(
            "queue",
            "任务队列",
            "待处理 → 处理中 → 已完成/失败；领取后超时没回报会自动放回待处理",
            True,
            True,
            False,
            ("create", "batchCreate", "get", "list", "count", "schema", "stateStats")
            + ("updateState", "claim", "release"),
            states=QUEUE_STATES,
            lease_seconds=300,
        ),
        Preset(
            "custom", "自定义", "自己选择能力和方法", False, False, False, ("create", "get", "list")
        ),
    )
}


@dataclass(frozen=True)
class RouteSpec:
    """The validated, storage-independent shape of a route's configuration."""

    code: str
    name: str
    preset: str
    status: bool
    claimable: bool
    editable: bool
    methods: tuple[str, ...]
    access: dict[str, Access]
    public_rate_limit: int | None = None
    states: dict[str, dict[str, str]] = field(default_factory=default_states)
    lease_seconds: int | None = None

    def state_code(self, base: str) -> str:
        return self.states[base]["code"]

    def base_state(self, code: object) -> str | None:
        for base, entry in self.states.items():
            if entry["code"] == code:
                return base
        return None

    @property
    def capabilities(self) -> frozenset[str]:
        found = set()
        if self.status:
            found.add("status")
        if self.claimable:
            found.add("claimable")
        if self.editable:
            found.add("editable")
        return frozenset(found)


def method_problems(capabilities: frozenset[str], methods: tuple[str, ...]) -> list[str]:
    """Why each given method cannot be bound; empty when the binding is valid."""
    problems = []
    for name in methods:
        spec = CATALOG.get(name)
        if spec is None:
            problems.append(f"未知方法 {name}")
        elif not spec.implemented:
            problems.append(f"{name}：暂未提供")
        else:
            for need in sorted(spec.needs - capabilities):
                problems.append(f"{name}：{NEED_TEXT[need]}")
    return problems


def available_methods(capabilities: frozenset[str]) -> dict[str, str | None]:
    """Every catalogue method with the reason it cannot be bound (None = bindable)."""
    result: dict[str, str | None] = {}
    for name, spec in CATALOG.items():
        if not spec.implemented:
            result[name] = "暂未提供"
            continue
        missing = sorted(spec.needs - capabilities)
        result[name] = "；".join(NEED_TEXT[n] for n in missing) if missing else None
    return result


def validate_route(spec: RouteSpec) -> RouteSpec:
    """Raise DataValidationError unless the configuration is coherent."""
    if (
        not CODE_PATTERN.fullmatch(spec.code)
        or spec.code in RESERVED_ROUTE_CODES
        or not 1 <= len(spec.name) <= 100
        or spec.preset not in PRESETS
        or (spec.claimable and not spec.status)
        or len(set(spec.methods)) != len(spec.methods)
        or method_problems(spec.capabilities, spec.methods)
        or set(spec.access) != set(ACCESS_GROUPS)
        or not valid_states(spec.states)
        or (
            spec.lease_seconds is not None
            and (
                type(spec.lease_seconds) is not int
                or not spec.claimable
                or not LEASE_RANGE[0] <= spec.lease_seconds <= LEASE_RANGE[1]
            )
        )
        or any(mode not in ACCESS for mode in spec.access.values())
        or (
            spec.public_rate_limit is not None
            and (
                type(spec.public_rate_limit) is not int or not 1 <= spec.public_rate_limit <= 100000
            )
        )
    ):
        raise DataValidationError()
    return spec


def valid_states(states: dict[str, dict[str, str]]) -> bool:
    """All four base states present, with distinct codes and short labels."""
    if set(states) != set(BASE_STATES):
        return False
    codes = [entry.get("code", "") for entry in states.values()]
    return (
        set().union(*(set(entry) for entry in states.values())) == {"code", "label"}
        and all(STATE_CODE_PATTERN.fullmatch(code) for code in codes)
        and len(set(codes)) == len(codes)
        and all(1 <= len(entry["label"]) <= 20 for entry in states.values())
    )


def default_access() -> dict[str, Access]:
    return {"submit": "members", "claim": "members", "read": "members", "edit": "members"}


def settable_methods() -> frozenset[str]:
    """Methods whose caller access can be chosen per model (managers-only ones cannot)."""
    return frozenset(n for n, s in CATALOG.items() if s.implemented and s.group != "manage")


def closable_methods() -> frozenset[str]:
    """Every implemented method may be switched off for a model (managers-only ones too)."""
    return frozenset(n for n, s in CATALOG.items() if s.implemented)


def group_of(method: str) -> Group:
    return CATALOG[ALIASES.get(method, method)].group
