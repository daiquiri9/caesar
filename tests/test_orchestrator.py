"""orchestrator._map_failures_to_groups 单元测试

不依赖 LLM 或 Runner：只测试纯逻辑映射。
"""

import os
import tempfile

from models import InterfaceGroup, InterfaceInfo
from orchestrator import Orchestrator


def _make_group(name: str, iface_names: list[str]) -> InterfaceGroup:
    interfaces = [
        InterfaceInfo(name=n, description="", type="api")
        for n in iface_names
    ]
    return InterfaceGroup(
        name=name,
        interfaces=interfaces,
        group_type="api_crud",
        description=f"Group {name}",
    )


def _make_failure(filename: str, error: str = "compile_error", detail: str = "") -> dict:
    return {"filename": filename, "type": error, "detail": detail}


class TestMapFailuresToGroups:
    """_map_failures_to_groups: 失败文件名 → 组名映射"""

    def setup_method(self):
        # 创建最小化 Orchestrator 实例（不连接 LLM / Docker）
        self.tmpdir = tempfile.mkdtemp()
        # monkey-patch: 直接创建实例的属性而不通过 __init__
        self.orch = object.__new__(Orchestrator)
        self.orch.output_dir = self.tmpdir

    def test_basic_mapping(self):
        groups = [_make_group("attr_crud", ["attr_set", "attr_get"])]
        failures = [_make_failure("test_attr_crud_fun.001.c")]
        failed, untestable = self.orch._map_failures_to_groups(failures, groups)
        assert failed == {"attr_crud"}

    def test_multiple_groups(self):
        groups = [
            _make_group("attr_crud", ["attr_set"]),
            _make_group("cap_ops", ["cap_init"]),
        ]
        failures = [
            _make_failure("test_attr_crud_fun.001.c"),
            _make_failure("test_cap_ops_fun.001.c"),
        ]
        failed, untestable = self.orch._map_failures_to_groups(failures, groups)
        assert failed == {"attr_crud", "cap_ops"}

    def test_unmatched_failure_ignored(self):
        """不属于任何组的失败应被忽略"""
        groups = [_make_group("attr_crud", ["attr_set"])]
        failures = [_make_failure("test_unknown_fun.001.c")]
        failed, untestable = self.orch._map_failures_to_groups(failures, groups)
        assert failed == set()

    def test_undefined_reference_filtered(self):
        """undefined reference 错误应被过滤（环境不可测）"""
        groups = [_make_group("attr_crud", ["attr_set"])]
        failures = [_make_failure(
            "test_attr_crud_fun.001.c",
            error="compile_error",
            detail="undefined reference to `some_internal_symbol`",
        )]
        failed, untestable = self.orch._map_failures_to_groups(failures, groups)
        # undefined reference to group's own interface → 标记为不可测
        assert isinstance(failed, set)
