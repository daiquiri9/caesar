"""Agent 间数据契约

定义 Agent 之间传递的核心数据结构，替代无类型 dict，
提供自动补全、字段验证和文档化功能。

使用 dataclass 而非 TypedDict 的原因：
- 支持默认值和 __post_init__ 验证
- 序列化/反序列化可用 dataclasses.asdict()
- 可作为 isinstance() 检查的类型
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass, field
from dataclasses import fields as dc_fields

from constants import GROUP_TYPE_CLI_OPTIONS, INTERFACE_TYPE_API

logger = logging.getLogger(__name__)


_warned_fields: set[tuple] = set()


def _warn_dropped_fields(cls: type, d: dict) -> None:
    """检测 from_dict 过程中将被丢弃的字段，开发期尽早暴露数据管道断裂。"""
    known = {f.name for f in dc_fields(cls)}
    extra = sorted(set(d.keys()) - known)
    if not extra:
        return
    key = (cls.__name__, tuple(extra))
    if key in _warned_fields:
        return
    _warned_fields.add(key)
    logger.warning(
        f"[数据契约] {cls.__name__}.from_dict: 丢弃未知字段 {extra}，"
        "请检查是否需要在 dataclass 中添加这些字段"
    )


# ============================================================
# Schema 生成（prompt 的唯一信源）
# ============================================================

# 类型 → 占位示例值
_TYPE_EXAMPLES: dict[str, object] = {
    "str": "example",
    "int": 0,
    "float": 0.0,
    "bool": False,
}


def schema_example(cls: type) -> dict:
    """从 dataclass 定义生成 JSON 示例 dict（供 prompt 注入）

    字段值用类型推断的占位值填充，list[dict] 生成 [{}] 占位。
    """
    import dataclasses

    example: dict = {}
    for f in dc_fields(cls):
        type_str = str(f.type).replace("typing.", "")
        if "list" in type_str.lower():
            example[f.name] = [{}]
        elif type_str in _TYPE_EXAMPLES:
            example[f.name] = _TYPE_EXAMPLES[type_str]
        elif f.default is not dataclasses.MISSING:
            example[f.name] = f.default
        else:
            example[f.name] = "example"
    return example


# ============================================================
# 接口分析结果 (Analyzer → Orchestrator → Designer/Reviewer)
# ============================================================
@dataclass
class InterfaceInfo:
    """单个接口信息

    type 字段区分接口类型：
    - "api": C 库函数（默认），测试生成 .c 文件
    - "cli": 命令行工具，测试生成 .sh 文件
    """
    name: str
    type: str = INTERFACE_TYPE_API
    file: str = ""
    params: list[dict] = field(default_factory=list)
    return_type: str = ""
    description: str = ""
    # CLI 专用字段
    command: str = ""           # 实际命令名（如 getfattr）
    options: list[dict] = field(default_factory=list)      # [{"flag": "-n", "long": "--name", "arg": "name", "desc": "..."}]
    subcommands: list[str] = field(default_factory=list)   # 子命令列表
    usage: str = ""             # 用法摘要
    manpage: str = ""           # man page 内容（CLI 专用）
    # Analyzer 扫描填充
    existing_coverage: dict | None = None  # 自带测试覆盖信息

    @classmethod
    def from_dict(cls, d: dict) -> InterfaceInfo:
        _warn_dropped_fields(cls, d)
        return cls(
            name=d.get("name", "unknown"),
            type=d.get("type", INTERFACE_TYPE_API),
            file=d.get("file", ""),
            params=d.get("params", []),
            return_type=d.get("return_type", ""),
            description=d.get("description", ""),
            command=d.get("command", ""),
            options=d.get("options", []),
            subcommands=d.get("subcommands", []),
            usage=d.get("usage", ""),
            manpage=d.get("manpage", ""),
            existing_coverage=d.get("existing_coverage"),
        )


@dataclass
class InterfaceCatalog:
    """接口清单 (interfaces.json 的结构化表示)"""
    project: str
    interfaces: list[InterfaceInfo] = field(default_factory=list)

    @classmethod
    def from_dict(cls, d: dict) -> InterfaceCatalog:
        return cls(
            project=d.get("project", "unknown"),
            interfaces=[
                InterfaceInfo.from_dict(i)
                for i in d.get("interfaces", [])
            ],
        )

    def to_dict(self) -> dict:
        return asdict(self)


# ============================================================
# 接口分组 (Grouper → Orchestrator → Designer)
# ============================================================
@dataclass
class InterfaceGroup:
    """接口分组 — 将关联的接口/选项合并为一个测试单元

    group_type:
    - "cli_options": CLI 选项按功能分组，每组生成一个 .sh
    - "api_lifecycle": API 按 CRUD 生命周期分组，每组生成一个 .c
    """
    name: str                                 # 组名如 "symlink_handling"
    interfaces: list[InterfaceInfo] = field(default_factory=list)
    group_type: str = GROUP_TYPE_CLI_OPTIONS
    description: str = ""                      # 分组说明
    lifecycle: str = ""                        # 依赖顺序描述
    options: list[dict] = field(default_factory=list)  # CLI 专用: 本组覆盖的选项

    @classmethod
    def from_dict(cls, d: dict) -> InterfaceGroup:
        _warn_dropped_fields(cls, d)
        return cls(
            name=d.get("name", ""),
            interfaces=[InterfaceInfo.from_dict(i) for i in d.get("interfaces", [])],
            group_type=d.get("group_type", GROUP_TYPE_CLI_OPTIONS),
            description=d.get("description", ""),
            lifecycle=d.get("lifecycle", ""),
            options=d.get("options", []),
        )

    def to_dict(self) -> dict:
        return asdict(self)


# ============================================================
# 测试文件信息 (Designer → Runner/Reviewer)
# ============================================================
@dataclass
class TestFileInfo:
    """单个测试文件信息"""
    filename: str
    type: str = "c"                    # "c" | "sh"
    dependencies: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, d: dict) -> TestFileInfo:
        _warn_dropped_fields(cls, d)
        return cls(
            filename=d.get("filename", ""),
            type=d.get("type", "c"),
            dependencies=d.get("dependencies", []),
        )


# ============================================================
# 审查问题 (Reviewer → Orchestrator → Designer)
# ============================================================
@dataclass
class ReviewIssue:
    """单个审查问题（所有 issue 均为必须修复的确定性缺陷）"""
    type: str                          # "coverage_gap" | "syntax" | "logic_error" | ...
    detail: str = ""
    file: str = ""
    interface: str = ""                # 涉及的接口名（覆盖性问题时必填）
    suggestion: str = ""               # 修复建议

    @classmethod
    def from_dict(cls, d: dict) -> ReviewIssue:
        _warn_dropped_fields(cls, d)
        return cls(
            type=d.get("type", "unknown"),
            detail=d.get("detail", ""),
            file=d.get("file", ""),
            interface=d.get("interface", ""),
            suggestion=d.get("suggestion", ""),
        )


@dataclass
class ReviewReport:
    """审查报告"""
    status: str                        # "pass" | "fail"
    total_issues: int = 0
    issues: list[ReviewIssue] = field(default_factory=list)

    @classmethod
    def from_dict(cls, d: dict) -> ReviewReport:
        return cls(
            status=d.get("status", "unknown"),
            total_issues=d.get("total_issues", 0),
            issues=[ReviewIssue.from_dict(i) for i in d.get("issues", [])],
        )

    def to_dict(self) -> dict:
        return asdict(self)


# ============================================================
# 测试执行结果 (Runner → Orchestrator)
# ============================================================
@dataclass
class TestResult:
    """单个测试执行结果"""
    filename: str
    success: bool = False
    phase: str = ""                    # "compile" | "run"
    exit_code: int = -1
    stdout: str = ""
    stderr: str = ""
    duration: float = 0.0              # 执行耗时（秒）

    @classmethod
    def from_dict(cls, d: dict) -> TestResult:
        _warn_dropped_fields(cls, d)
        return cls(
            filename=d.get("filename", "unknown"),
            success=d.get("success", False),
            phase=d.get("phase", ""),
            exit_code=d.get("exit_code", -1),
            stdout=d.get("stdout", ""),
            stderr=d.get("stderr", ""),
            duration=d.get("duration", 0.0),
        )

    @property
    def error_excerpt(self) -> str:
        """取 stderr 或 stdout 的前 1000 字符作为错误摘要"""
        return (self.stderr or self.stdout)[:1000]


@dataclass
class RunReport:
    """执行报告"""
    status: str                        # "pass" | "fail"
    results: list[TestResult] = field(default_factory=list)

    @classmethod
    def from_dict(cls, d: dict) -> RunReport:
        return cls(
            status=d.get("status", "unknown"),
            results=[TestResult.from_dict(r) for r in d.get("results", [])],
        )

    @property
    def passed(self) -> int:
        return sum(1 for r in self.results if r.success)

    @property
    def failed(self) -> int:
        return len(self.results) - self.passed

    @property
    def failures(self) -> list[TestResult]:
        return [r for r in self.results if not r.success]

    def to_dict(self) -> dict:
        return asdict(self)
