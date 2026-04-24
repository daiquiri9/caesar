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
