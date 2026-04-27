"""constants.py 工具函数测试

覆盖 render_template、make_test_prefix 和 extract_interface_from_filename 的边界条件。
"""

import pytest

from constants import extract_interface_from_filename, make_test_prefix, render_template


class TestRenderTemplate:
    """render_template: 占位符替换 + 残留检测"""

    def test_basic_substitution(self):
        assert render_template("Hello {{NAME}}", NAME="World") == "Hello World"

    def test_multiple_keys(self):
        result = render_template("{{A}} and {{B}}", A="1", B="2")
        assert result == "1 and 2"

    def test_repeated_placeholder(self):
        result = render_template("{{X}}+{{X}}", X="y")
        assert result == "y+y"

    def test_residual_raises_error(self):
        with pytest.raises(ValueError, match="未替换"):
            render_template("{{A}} {{B}}", A="1")

    def test_empty_template(self):
        assert render_template("") == ""

    def test_no_placeholders(self):
        assert render_template("just text") == "just text"

    def test_extra_kwargs_ignored(self):
        """多传的 key 不报错，只是不用"""
        result = render_template("{{A}}", A="1", B="unused")
        assert result == "1"


class TestFilePrefix:
    """make_test_prefix: 新命名规范 test_api_ / test_cli_"""

    def test_api_default(self):
        assert make_test_prefix("cap_init", "fun") == "test_api_cap_init_fun"

    def test_api_explicit(self):
        assert make_test_prefix("cap_init", "fun", "api") == "test_api_cap_init_fun"

    def test_cli(self):
        assert make_test_prefix("attr", "fun", "cli") == "test_cli_attr_fun"

    def test_empty_type_defaults_to_api(self):
        assert make_test_prefix("foo", "abn", "") == "test_api_foo_abn"


class TestExtractInterfaceFromFilename:
    """extract_interface_from_filename: 新旧格式兼容"""

    # 新格式 test_api_ / test_cli_
    def test_api_c_file(self):
        assert extract_interface_from_filename("test_api_cap_set_flag_fun.001.c") == "cap_set_flag"

    def test_cli_sh_file(self):
        assert extract_interface_from_filename("test_cli_attr_fun.001.sh") == "attr"

    def test_api_md_file(self):
        assert extract_interface_from_filename("test_api_attr_get_fun.001.md") == "attr_get"

    # 旧格式兼容 test_xxx_
    def test_legacy_c_file(self):
        assert extract_interface_from_filename("test_cap_set_flag_fun.001.c") == "cap_set_flag"

    def test_legacy_sh_file(self):
        assert extract_interface_from_filename("test_cap_init_abn.001.sh") == "cap_init"

    def test_no_category(self):
        """没有 _fun/_abn 后缀"""
        assert extract_interface_from_filename("test_api_attr_get.001.c") == "attr_get"

    def test_no_sequence(self):
        """没有序号"""
        assert extract_interface_from_filename("test_api_attr_get_fun.c") == "attr_get"

    def test_bare_name(self):
        assert extract_interface_from_filename("test_standalone") == "standalone"

    def test_underscore_heavy_name(self):
        """接口名本身含多个下划线"""
        assert extract_interface_from_filename("test_api_attr_copy_file_fun.001.c") == "attr_copy_file"

    def test_cli_group_name(self):
        """分组名提取"""
        assert extract_interface_from_filename("test_cli_attr_attribute_operations_fun.001.sh") == "attr_attribute_operations"
