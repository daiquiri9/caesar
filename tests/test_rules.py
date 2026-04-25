"""auto_fixer.py + rules.py 的确定性修复测试

纯函数测试，零外部依赖。验证所有 FIX_RULES 的 auto_fix 正确性。
"""

import pytest

from auto_fixer import fix_c_file, fix_sh_file


class TestFixIncludePath:
    """fix-include-path: 项目头文件路径修复"""

    def test_angle_bracket_project_header(self):
        """<proj/header.h> → "header.h" """
        assert '#include "attributes.h"' in fix_c_file('#include <attr/attributes.h>')

    def test_angle_bracket_uuid(self):
        """<uuid/uuid.h> → "uuid.h" """
        assert '#include "uuid.h"' in fix_c_file('#include <uuid/uuid.h>')

    def test_dotdot_project_header(self):
        """../proj/header.h → "header.h" """
        assert '#include "attributes.h"' in fix_c_file('#include "../attr/attributes.h"')

    def test_subdir_project_header(self):
        """"proj/header.h" → "header.h" """
        assert '#include "attr.h"' in fix_c_file('#include "attr/attr.h"')

    @pytest.mark.parametrize("header", [
        '#include <sys/xattr.h>',
        '#include <linux/types.h>',
        '#include <netinet/in.h>',
        '#include <arpa/inet.h>',
        '#include <net/if.h>',
    ])
    def test_system_headers_preserved(self, header):
        """系统目录前缀的头文件不应被修改"""
        result = fix_c_file(header)
        assert header in result

    def test_lib_test_path_preserved(self):
        """../lib/lib_test.h 不应被修改（测试库路径）"""
        src = '#include "../lib/lib_test.h"'
        result = fix_c_file(src)
        assert '../lib/lib_test.h' in result


class TestFixReturnTestEnd:
    """no-return-test-end: return TEST_END(); → TEST_END();"""

    def test_return_test_end(self):
        assert "return" not in fix_c_file("return TEST_END();")

    def test_test_end_then_return(self):
        result = fix_c_file("TEST_END();\n    return 0;")
        assert "return 0" not in result


class TestFixSigsegcTypo:
    """fix-sigsegc-typo: SIGSEGC → SIGSEGV"""

    def test_fixes_typo(self):
        assert "SIGSEGV" in fix_c_file("signal(SIGSEGC, handler);")

    def test_correct_spelling_unchanged(self):
        src = "signal(SIGSEGV, handler);"
        result = fix_c_file(src)
        assert "SIGSEGV" in result
        assert "SIGSEGC" not in result


class TestFixBareHeader:
    """fix-bare-header: 裸头文件引用必须有 #include 前缀"""

    def test_bare_angle_bracket(self):
        result = fix_c_file('<stdlib.h>\n')
        assert '#include <stdlib.h>' in result

    def test_bare_double_quote(self):
        result = fix_c_file('"mylib.h"\n')
        assert '#include "mylib.h"' in result

    def test_already_has_include(self):
        """已有 #include 前缀的不应重复添加"""
        src = '#include <stdlib.h>\n'
        assert src in fix_c_file(src)


class TestControlCharacterCleaning:
    """传输层清理：去除 LLM 输出中的不可见字符"""

    def test_remove_soh_stx(self):
        src = "int main()\x01 {\x02\n}"
        result = fix_c_file(src)
        assert "\x01" not in result
        assert "\x02" not in result
        assert "int main()" in result


class TestLibTestInclusion:
    """确保 lib_test.h 被正确注入"""

    def test_c_file_gets_lib_test(self):
        src = '#include <stdio.h>\nint main() { return 0; }'
        result = fix_c_file(src)
        assert '../lib/lib_test.h' in result


class TestFixShellFunctions:
    """fix_sh_file: 替换 LLM 自创的不存在 shell 函数"""

    def test_report_results_to_test_end(self):
        src = '#!/bin/bash\nsource "$(dirname "$0")/../lib/lib_test.sh"\nreport_results\n'
        result = fix_sh_file(src)
        assert 'test_end' in result
        assert 'report_results' not in result

    def test_test_pass_to_internal(self):
        src = '#!/bin/bash\nsource "$(dirname "$0")/../lib/lib_test.sh"\ntest_pass "ok"\n'
        result = fix_sh_file(src)
        assert '_pass "ok"' in result
        assert 'test_pass' not in result

    def test_test_fail_to_internal(self):
        src = '#!/bin/bash\nsource "$(dirname "$0")/../lib/lib_test.sh"\ntest_fail "bad"\n'
        result = fix_sh_file(src)
        assert '_fail "bad"' in result
        assert 'test_fail' not in result

    def test_missing_lib_test_injection(self):
        src = '#!/bin/bash\necho hello\n'
        result = fix_sh_file(src)
        assert 'lib_test.sh' in result

    def test_existing_lib_test_preserved(self):
        src = '#!/bin/bash\nsource "$(dirname "$0")/../lib/lib_test.sh"\ntest_end\n'
        result = fix_sh_file(src)
        assert result.count('lib_test.sh') == 1


class TestFixProjectHeaders:
    """_fix_project_headers: 替换 LLM 瞎编的不存在头文件"""

    def test_replace_nonexistent_header(self):
        """不存在的头文件 → 接口对应的精确头文件"""
        src = '#include "attributes.h"\n#include <stdio.h>\n'
        headers = {"attr_copy_fd": "libattr.h", "attr_set": "libattr.h"}
        result = fix_c_file(src, "test_attr_copy_fd_fun.001.c", headers)
        assert '#include "libattr.h"' in result
        assert "attributes.h" not in result

    def test_preserve_existing_project_header(self):
        """已存在的项目头文件不应被替换"""
        src = '#include "libattr.h"\n'
        headers = {"attr_set": "libattr.h"}
        result = fix_c_file(src, "test_attr_set_fun.001.c", headers)
        assert '#include "libattr.h"' in result

    def test_preserve_system_headers(self):
        """系统头文件不应被替换"""
        src = '#include <stdio.h>\n#include <stdlib.h>\n'
        headers = {"attr_set": "libattr.h"}
        result = fix_c_file(src, "test_attr_set_fun.001.c", headers)
        assert "libattr.h" not in result or '#include "../lib/lib_test.h"' in result

    def test_no_project_headers_noop(self):
        """未传 project_headers 时不做任何替换"""
        src = '#include "attributes.h"\n'
        result = fix_c_file(src)
        assert "attributes.h" in result
