"""auto_fixer 单元测试

覆盖 _SYSTEM_HEADER_BASENAMES 白名单和 _ensure_standard_includes。
"""

from auto_fixer import _SYSTEM_HEADER_BASENAMES, _ensure_standard_includes, fix_c_file


class TestSystemHeaderWhitelist:
    """_SYSTEM_HEADER_BASENAMES 应包含常见系统头文件"""

    def test_basic_headers(self):
        for h in ("stdio.h", "stdlib.h", "string.h", "unistd.h"):
            assert h in _SYSTEM_HEADER_BASENAMES

    def test_sys_capability(self):
        """sys/capability.h 应在白名单中（D-4 修复）"""
        assert "sys/capability.h" in _SYSTEM_HEADER_BASENAMES

    def test_linux_headers(self):
        assert "linux/capability.h" in _SYSTEM_HEADER_BASENAMES


class TestEnsureStandardIncludes:
    """_ensure_standard_includes 自动补全缺失头文件"""

    def test_adds_stdio_for_printf(self):
        code = '#include "../lib/lib_test.h"\nint main() { printf("hi"); }'
        result = _ensure_standard_includes(code)
        assert "#include <stdio.h>" in result

    def test_no_duplicate_include(self):
        code = '#include <stdio.h>\nint main() { printf("hi"); }'
        result = _ensure_standard_includes(code)
        assert result.count("#include <stdio.h>") == 1


class TestFixCFile:
    """fix_c_file 集成验证"""

    def test_strips_control_chars(self):
        code = 'int main() {\x01 return 0; }'
        result = fix_c_file(code)
        assert '\x01' not in result

    def test_dedup_include(self):
        code = '#include <stdio.h>\n#include <stdio.h>\nint main() {}'
        result = fix_c_file(code)
        assert result.count('#include <stdio.h>') == 1
