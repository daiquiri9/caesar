"""grouper.group_api_interfaces 单元测试

纯确定性规则：无 LLM 依赖，输入接口列表 → 检查分组结果。
"""

from grouper import group_api_interfaces
from models import InterfaceInfo


def _make_iface(name: str, file: str = "lib.c") -> InterfaceInfo:
    return InterfaceInfo(
        name=name,
        description="",
        file=file,
        type="api",
    )


class TestCRUDGrouping:
    """CRUD 生命周期分组"""

    def test_set_get_remove_list(self):
        ifaces = [
            _make_iface("attr_set"),
            _make_iface("attr_get"),
            _make_iface("attr_remove"),
            _make_iface("attr_list"),
        ]
        groups = group_api_interfaces(ifaces)
        assert len(groups) == 1
        names = {i.name for i in groups[0].interfaces}
        assert names == {"attr_set", "attr_get", "attr_remove", "attr_list"}

    def test_partial_crud(self):
        """只有 set+get 也应分组"""
        ifaces = [_make_iface("cap_set"), _make_iface("cap_get")]
        groups = group_api_interfaces(ifaces)
        assert len(groups) == 1
        assert len(groups[0].interfaces) == 2


class TestFdPairing:
    """xxx / xxxf 配对"""

    def test_path_fd_pair(self):
        ifaces = [
            _make_iface("attr_get"),
            _make_iface("attr_getf"),
        ]
        groups = group_api_interfaces(ifaces)
        # 应合并为 1 组
        assert len(groups) == 1
        assert len(groups[0].interfaces) == 2


class TestPrefixGrouping:
    """前缀聚合"""

    def test_common_prefix(self):
        ifaces = [
            _make_iface("attr_copy_file"),
            _make_iface("attr_copy_fd"),
            _make_iface("attr_copy_action"),
            _make_iface("attr_copy_check_permissions"),
        ]
        groups = group_api_interfaces(ifaces)
        # 前缀 attr_copy 应聚合为 1 组
        assert len(groups) == 1


class TestSingletonGroup:
    """落单接口自成一组"""

    def test_single(self):
        ifaces = [_make_iface("standalone_func")]
        groups = group_api_interfaces(ifaces)
        assert len(groups) == 1
        assert groups[0].interfaces[0].name == "standalone_func"


class TestMixedGrouping:
    """混合场景：CRUD + 落单"""

    def test_crud_plus_singleton(self):
        ifaces = [
            _make_iface("attr_set"),
            _make_iface("attr_get"),
            _make_iface("other_func"),
        ]
        groups = group_api_interfaces(ifaces)
        assert len(groups) == 2
        group_names = {g.interfaces[0].name for g in groups if len(g.interfaces) == 1}
        assert "other_func" in group_names


# ============================================================
# 跨工具集成分组
# ============================================================

class TestCrossToolWorkflows:
    """group_cross_tool_workflows: 跨工具集成测试组"""

    def test_basic_integration(self, tmp_path):
        """LLM 返回的工作流应匹配为集成组"""
        from unittest.mock import MagicMock

        from grouper import group_cross_tool_workflows
        from models import InterfaceCatalog

        # 创建 prompt 文件
        prompt_path = tmp_path / "grouper_integration.md"
        prompt_path.write_text("{{INTERFACES_SUMMARY}}")

        # 构建 catalog
        iface_a = InterfaceInfo(name="setfattr", type="cli", description="Set xattr")
        iface_b = InterfaceInfo(name="getfattr", type="cli", description="Get xattr")
        catalog = InterfaceCatalog(project="attr", interfaces=[iface_a, iface_b])

        # Mock LLM
        llm = MagicMock()
        llm.chat_json.return_value = {
            "workflows": [{
                "name": "set_get_roundtrip",
                "tools": ["setfattr", "getfattr"],
                "description": "Set then get to verify",
                "workflow_steps": "setfattr → getfattr → verify",
            }]
        }

        groups = group_cross_tool_workflows(catalog, llm, str(tmp_path))
        assert len(groups) == 1
        assert groups[0].name == "integration_set_get_roundtrip"
        assert groups[0].group_type == "integration"
        assert len(groups[0].interfaces) == 2

    def test_skip_unmatched_tools(self, tmp_path):
        """LLM 返回的工具名不存在时应跳过该组"""
        from unittest.mock import MagicMock

        from grouper import group_cross_tool_workflows
        from models import InterfaceCatalog

        prompt_path = tmp_path / "grouper_integration.md"
        prompt_path.write_text("{{INTERFACES_SUMMARY}}")

        iface_a = InterfaceInfo(name="setfattr", type="cli", description="Set xattr")
        catalog = InterfaceCatalog(project="attr", interfaces=[iface_a])

        llm = MagicMock()
        llm.chat_json.return_value = {
            "workflows": [{
                "name": "bad_workflow",
                "tools": ["setfattr", "nonexistent"],
                "description": "Should be skipped",
            }]
        }

        groups = group_cross_tool_workflows(catalog, llm, str(tmp_path))
        assert len(groups) == 0

    def test_no_prompt_returns_empty(self, tmp_path):
        """无 prompt 文件时返回空"""
        from unittest.mock import MagicMock

        from grouper import group_cross_tool_workflows
        from models import InterfaceCatalog

        catalog = InterfaceCatalog(project="test", interfaces=[])
        groups = group_cross_tool_workflows(catalog, MagicMock(), str(tmp_path))
        assert groups == []

    def test_load_integration_prompt(self, tmp_path):
        """_load_integration_prompt: 存在时加载，不存在时空"""
        from grouper import _load_integration_prompt

        # 不存在时返回空
        assert _load_integration_prompt(str(tmp_path)) == ""

        # 存在时返回内容
        p = tmp_path / "grouper_integration.md"
        p.write_text("hello {{VAR}}")
        assert _load_integration_prompt(str(tmp_path)) == "hello {{VAR}}"


