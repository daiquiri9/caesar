"""context_builder 单元测试

覆盖 _get_c_files 缓存和 _extract_function_body 花括号计数。
"""

import os
import tempfile

from utils.context_builder import (
    _c_file_cache,
    _extract_function_body,
    _get_c_files,
)


class TestCFileCache:
    """_get_c_files 缓存机制"""

    def setup_method(self):
        self.tmpdir = tempfile.mkdtemp()
        # 清除缓存
        _c_file_cache.clear()

    def test_returns_c_files(self):
        """应返回 .c 文件列表"""
        c_file = os.path.join(self.tmpdir, "test.c")
        with open(c_file, "w") as f:
            f.write("int main() {}")
        result = _get_c_files(self.tmpdir)
        assert len(result) == 1
        assert result[0][0] == "test.c"  # rel_path

    def test_caches_result(self):
        """第二次调用应返回缓存"""
        c_file = os.path.join(self.tmpdir, "test.c")
        with open(c_file, "w") as f:
            f.write("int main() {}")
        result1 = _get_c_files(self.tmpdir)
        result2 = _get_c_files(self.tmpdir)
        assert result1 is result2  # 同一对象

    def test_skips_non_c(self):
        """应跳过非 .c 文件"""
        with open(os.path.join(self.tmpdir, "test.h"), "w") as f:
            f.write("void foo();")
        result = _get_c_files(self.tmpdir)
        assert len(result) == 0


class TestExtractFunctionBody:
    """_extract_function_body: 花括号计数"""

    def setup_method(self):
        self.tmpdir = tempfile.mkdtemp()

    def _write_c(self, content: str) -> str:
        path = os.path.join(self.tmpdir, "test.c")
        with open(path, "w") as f:
            f.write(content)
        return path

    def test_simple_function(self):
        path = self._write_c("int foo() {\n    return 0;\n}\n")
        body = _extract_function_body(path, 1)
        assert "return 0" in body
        assert body.rstrip().endswith("}")

    def test_string_with_braces(self):
        """D-5: 字符串中的花括号不应影响计数"""
        path = self._write_c(
            'int foo() {\n'
            '    printf("{}");\n'
            '    return 0;\n'
            '}\n'
        )
        body = _extract_function_body(path, 1)
        assert "return 0" in body
        assert body.count("}") >= 2  # 字符串中的 + 函数结尾的

    def test_comment_with_braces(self):
        """注释中的花括号不应影响计数"""
        path = self._write_c(
            'int foo() {\n'
            '    // if (x) { y } \n'
            '    return 0;\n'
            '}\n'
        )
        body = _extract_function_body(path, 1)
        assert "return 0" in body
