"""Designer Agent 单元测试

覆盖 _resolve_header_hint, _write_test_files, _extract_interface_from_filename
等核心函数，防止命名匹配 / 文件输出等基础功能断裂。
"""

import os
import tempfile
import threading

import pytest

from agents.designer import DesignerAgent
from constants import INTERFACE_TYPE_API, INTERFACE_TYPE_CLI, sanitize_name
from models import InterfaceCatalog, InterfaceInfo


# ============================================================
# Fixtures
# ============================================================

def _make_iface(name: str, iface_type: str = INTERFACE_TYPE_API, file: str = "") -> InterfaceInfo:
    """构造最小 InterfaceInfo"""
    return InterfaceInfo(
        name=name,
        type=iface_type,
        description="",
        file=file,
    )


def _make_catalog(interfaces: list[InterfaceInfo], project: str = "attr") -> InterfaceCatalog:
    """构造最小 InterfaceCatalog"""
    return InterfaceCatalog(project=project, interfaces=interfaces)


# ============================================================
# _resolve_header_hint
# ============================================================

class TestResolveHeaderHint:
    """_resolve_header_hint: 从接口信息推导头文件提示"""

    def test_direct_interface(self):
        """生成模式：传 interface 直接返回头文件提示"""
        iface = _make_iface("attr_get", file="include/attr/attributes.h")
        hint = DesignerAgent._resolve_header_hint(interface=iface)
        assert "attributes.h" in hint

    def test_cli_interface_returns_empty(self):
        """CLI 接口没有 file 字段，应返回空"""
        iface = _make_iface("attr", iface_type=INTERFACE_TYPE_CLI)
        hint = DesignerAgent._resolve_header_hint(interface=iface)
        assert hint == ""

    def test_filename_plain_prefix(self):
        """修复模式：test_<safe>_ 前缀"""
        catalog = _make_catalog([_make_iface("attr_get", file="include/attr.h")])
        hint = DesignerAgent._resolve_header_hint(
            catalog=catalog, filename="test_attr_get_fun.001.c"
        )
        assert "attr.h" in hint

    def test_filename_cli_prefix(self):
        """修复模式：test_cli_<safe>_ 前缀"""
        catalog = _make_catalog([_make_iface("attr_set", file="include/attr.h")])
        hint = DesignerAgent._resolve_header_hint(
            catalog=catalog, filename="test_cli_attr_set_fun.001.sh"
        )
        assert "attr.h" in hint

    def test_filename_api_prefix(self):
        """修复模式：test_api_<safe>_ 前缀"""
        catalog = _make_catalog([_make_iface("cap_init", file="sys/capability.h")])
        hint = DesignerAgent._resolve_header_hint(
            catalog=catalog, filename="test_api_cap_init_fun.001.c"
        )
        assert "capability.h" in hint

    def test_no_match_returns_empty(self):
        """文件名不匹配任何接口时，返回空"""
        catalog = _make_catalog([_make_iface("attr_get", file="include/attr.h")])
        hint = DesignerAgent._resolve_header_hint(
            catalog=catalog, filename="test_unrelated_fun.001.c"
        )
        assert hint == ""


# ============================================================
# _extract_interface_from_filename / _extract_category_from_filename
# ============================================================

class TestFilenameExtraction:
    """从文件名反推接口名和类别"""

    def setup_method(self):
        """构造一个最小 DesignerAgent（不需要 LLM）"""
        # 直接构造对象属性，不走 __init__
        self.agent = object.__new__(DesignerAgent)
        self.agent._valid_interfaces = {
            sanitize_name("attr_get"),
            sanitize_name("cap_set_flag"),
            sanitize_name("setfattr"),
        }

    def test_plain_api(self):
        """test_attr_get_fun.001.c → attr_get"""
        result = self.agent._extract_interface_from_filename("test_attr_get_fun.001.c")
        assert result == "attr_get"

    def test_cli_prefix(self):
        """test_cli_setfattr_abn.002.sh → setfattr"""
        result = self.agent._extract_interface_from_filename("test_cli_setfattr_abn.002.sh")
        assert result == "setfattr"

    def test_category_fun(self):
        """test_attr_get_fun.001.c → fun"""
        result = self.agent._extract_category_from_filename("test_attr_get_fun.001.c")
        assert result == "fun"

    def test_category_abn(self):
        """test_cap_set_flag_abn.003.c → abn"""
        result = self.agent._extract_category_from_filename("test_cap_set_flag_abn.003.c")
        assert result == "abn"


# ============================================================
# _write_test_files
# ============================================================

class TestWriteTestFiles:
    """_write_test_files: 测试用例文件写入"""

    def setup_method(self):
        self.tmpdir = tempfile.mkdtemp()
        self.agent = object.__new__(DesignerAgent)
        self.agent._write_lock = threading.Lock()
        self.agent._valid_interfaces = {"attr_get"}

    def test_writes_c_file(self):
        """C 文件应被写入并返回元数据"""
        test_cases = [{
            "id": "test_attr_get",
            "category": "fun",
            "interface": "attr_get",
            "code_type": "c",
            "code_content": "int main() { return 0; }",
        }]
        result = self.agent._write_test_files(test_cases, self.tmpdir)
        assert len(result) == 1
        assert result[0]["filename"].endswith(".c")
        filepath = os.path.join(self.tmpdir, result[0]["filename"])
        assert os.path.isfile(filepath)

    def test_writes_sh_file(self):
        """Shell 文件应被写入"""
        test_cases = [{
            "id": "test_setfattr",
            "category": "fun",
            "interface": "setfattr",
            "code_type": "sh",
            "code_content": "#!/bin/bash\nexit 0",
        }]
        self.agent._valid_interfaces = {"setfattr"}
        result = self.agent._write_test_files(test_cases, self.tmpdir)
        assert len(result) == 1
        assert result[0]["filename"].endswith(".sh")

    def test_writes_md_and_code_paired(self):
        """有 text_content 时应同时写 .md"""
        test_cases = [{
            "id": "test_attr_get",
            "category": "fun",
            "interface": "attr_get",
            "code_type": "c",
            "code_content": "int main() { return 0; }",
            "text_content": "# Test design\nTest attr_get",
        }]
        result = self.agent._write_test_files(test_cases, self.tmpdir)
        # 应有 .c 文件
        c_files = [r for r in result if r["filename"].endswith(".c")]
        assert len(c_files) == 1
        # 同时应有 .md 文件
        md_name = c_files[0]["filename"].replace(".c", ".md")
        assert os.path.isfile(os.path.join(self.tmpdir, md_name))

    def test_empty_input_returns_empty(self):
        """空输入应返回空列表"""
        result = self.agent._write_test_files([], self.tmpdir)
        assert result == []

    def test_empty_code_writes_md_only(self):
        """code_content 为空时仍写 .md（保留设计文档）"""
        test_cases = [{
            "id": "test_attr_get",
            "category": "fun",
            "interface": "attr_get",
            "code_type": "c",
            "code_content": "",
            "text_content": "# Test design\nTest attr_get",
        }]
        result = self.agent._write_test_files(test_cases, self.tmpdir)
        md_files = [r for r in result if r["type"] == "md"]
        code_files = [r for r in result if r["type"] != "md"]
        assert len(md_files) == 1
        assert len(code_files) == 0

    def test_iface_type_from_code_type_sh(self):
        """code_type=sh 的 tc 应得到 test_cli_ 前缀"""
        test_cases = [{
            "category": "fun",
            "interface": "attr_get",
            "iface_type": "cli",  # 由 code_type=sh 推导
            "code_type": "sh",
            "code_content": "#!/bin/bash\nexit 0",
        }]
        self.agent._valid_interfaces = {"attr_get"}
        result = self.agent._write_test_files(test_cases, self.tmpdir)
        code_files = [r for r in result if r["type"] == "sh"]
        assert len(code_files) == 1
        assert code_files[0]["filename"].startswith("test_cli_")

    def test_iface_type_from_code_type_c(self):
        """code_type=c 的 tc 应得到 test_api_ 前缀"""
        test_cases = [{
            "category": "fun",
            "interface": "attr_get",
            "iface_type": "api",
            "code_type": "c",
            "code_content": "int main() { return 0; }",
        }]
        result = self.agent._write_test_files(test_cases, self.tmpdir)
        code_files = [r for r in result if r["type"] == "c"]
        assert len(code_files) == 1
        assert code_files[0]["filename"].startswith("test_api_")


# ============================================================
# _split_group_text
# ============================================================

class TestSplitGroupText:
    """_split_group_text: 组级文本拆分"""

    def test_exact_split(self):
        """3 个用例应拆出 3 段"""
        text = (
            "# Test Case: test_a.001\n## Objective\nTest A\n"
            "---\n"
            "# Test Case: test_a.002\n## Objective\nTest B\n"
            "---\n"
            "# Test Case: test_a.003\n## Objective\nTest C"
        )
        parts = DesignerAgent._split_group_text(text, 3)
        assert len(parts) == 3
        assert "Test A" in parts[0]
        assert "Test B" in parts[1]
        assert "Test C" in parts[2]
        assert "Test B" not in parts[0]

    def test_mismatch_fallback(self):
        """段数不匹配时回退到整体复制"""
        text = "# Test Case: test_a.001\n## Objective\nTest A"
        parts = DesignerAgent._split_group_text(text, 3)
        assert len(parts) == 3
        assert all(p == text for p in parts)

    def test_single_case(self):
        """单个用例直接返回"""
        text = "# Test Case: test_a.001\n## Objective\nTest A"
        parts = DesignerAgent._split_group_text(text, 1)
        assert len(parts) == 1
        assert "Test A" in parts[0]

