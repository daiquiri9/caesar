"""知识库集成测试 — 验证 extract → query 端到端链路"""

import pytest
from knowledge import (
    extract_knowledge, query_knowledge,
    _extract_flag_lesson, _extract_output_mismatch_lesson,
    PATTERN_SYMLINK_ENV, PATTERN_OUTPUT_MISMATCH,
)


# ── _extract_flag_lesson 单元测试 ──


class TestExtractFlagLesson:
    """覆盖 3 种 CLI 错误格式"""

    def test_short_flag_dash_dash(self):
        """format: invalid option -- 'B'"""
        result = _extract_flag_lesson("setfattr: invalid option -- 'B'", "setfattr")
        assert "-B" in result
        assert "setfattr" in result
        assert "NEVER" in result

    def test_long_flag_quoted(self):
        """format: unrecognized option '--raw'"""
        result = _extract_flag_lesson(
            "getfattr: unrecognized option '--raw'", "getfattr"
        )
        assert "raw" in result.lower()
        assert "getfattr" in result

    def test_long_flag_colon(self):
        """format: unrecognized option: --dump"""
        result = _extract_flag_lesson(
            "setfattr: unrecognized option: --dump", "setfattr"
        )
        assert "dump" in result.lower()

    def test_no_flag_returns_first_line(self):
        """无匹配时回退到原始错误首行"""
        result = _extract_flag_lesson("some random error\nsecond line", "cmd")
        assert result == "some random error"

    def test_multiple_flags(self):
        """多个 flag 同时出现"""
        text = "invalid option -- 'A'\ninvalid option -- 'B'"
        result = _extract_flag_lesson(text, "cmd")
        assert "-A" in result
        assert "-B" in result


# ── extract → query 集成测试 ──


class TestKnowledgeRoundtrip:
    """验证 extract 存入的条目能被 query 用接口名查到（非组名）"""

    def test_cli_grouped_filename_roundtrip(self):
        """CLI 分组文件名 → 提取知识 → 用接口名查询"""
        issues = [{
            "filename": "test_cli_setfattr_core_ops_fun.001.sh",
            "error": "setfattr: invalid option -- 'B'",
        }]
        entries = extract_knowledge(issues, "runner", 0)
        assert len(entries) > 0, "应该提取到至少 1 条知识"

        # 查询时用 interface name（跟 designer._fix_one_file 一致）
        results = query_knowledge(entries, api="setfattr")
        assert len(results) > 0, "用接口名 'setfattr' 应能查到分组名下的知识"
        assert "-B" in results[0]["lesson"]

    def test_api_filename_roundtrip(self):
        """API 文件名 → 提取知识 → 查询"""
        issues = [{
            "filename": "test_api_cap_get_proc_fun.001.c",
            "error": "undefined reference to `cap_get_proc'",
        }]
        entries = extract_knowledge(issues, "runner", 0)
        # api 接口用例也应能被正确查询
        if entries:
            results = query_knowledge(entries, api="cap_get_proc")
            # 子串匹配: "cap_get_proc" in "api_cap_get_proc_fun"
            assert len(results) > 0

    def test_generic_entries_always_returned(self):
        """api 为空的通用条目对任何查询都应返回"""
        entries = [
            {"api": "", "pattern": "generic", "lesson": "always visible"},
            {"api": "cli_setfattr_ops", "pattern": "flag", "lesson": "specific"},
        ]
        results = query_knowledge(entries, api="getfattr")
        # getfattr 不是 setfattr，但通用条目仍应返回
        assert any(e["lesson"] == "always visible" for e in results)
        assert not any(e["lesson"] == "specific" for e in results)

    def test_getfattr_raw_flag_roundtrip(self):
        """复现: getfattr --raw 反复修不好的根因"""
        issues = [{
            "filename": "test_cli_setfattr_core_attribute_operations_fun.004.sh",
            "error": "getfattr: unrecognized option '--raw'\nFAIL: getfattr --raw should succeed (exit=2)",
        }]
        entries = extract_knowledge(issues, "runner", 0)
        assert len(entries) > 0

        # 关键: 用 "setfattr" 查（_extract_interface_from_filename 的结果）
        results = query_knowledge(entries, api="setfattr")
        assert len(results) > 0, (
            "知识库存的 api 含 'setfattr'，查询 'setfattr' 应命中"
        )
        # lesson 应包含 --raw 的结构化教训
        assert any("raw" in r["lesson"].lower() for r in results)


# ── _extract_output_mismatch_lesson 单元测试 ──


class TestExtractOutputMismatchLesson:
    """覆盖输出格式不匹配的 lesson 提取"""

    def test_expected_got_format(self):
        """标准 expected/got 格式"""
        text = "FAIL: attr value mismatch (expected 'myvalue', got 'Attribute \"myattr\" had a 7 byte value for /tmp/x:\nmyvalue')"
        result = _extract_output_mismatch_lesson(text)
        assert "myvalue" in result
        assert "Attribute" in result
        assert "Parse" in result  # 应建议解析输出

    def test_no_match_returns_first_line(self):
        """无匹配时回退到首行"""
        result = _extract_output_mismatch_lesson("some error\nsecond line")
        assert result == "some error"


# ── symlink xattr 知识提取集成测试 ──


class TestSymlinkKnowledgeExtraction:
    """symlink xattr 失败应生成精准 lesson"""

    def test_symlink_not_permitted(self):
        """symlink + Operation not permitted → 应被通用 PATTERN_RUNTIME_ENV 捕获"""
        issues = [{
            "filename": "test_cli_setfattr_link_handling_fun.002.sh",
            "error": "setfattr: sym_link: Operation not permitted\nFAIL: setfattr -h should succeed on symlink",
        }]
        entries = extract_knowledge(issues, "runner", 0)
        # 应至少被 PATTERN_RUNTIME_ENV 捕获
        env_entries = [e for e in entries if "not permitted" in e.get("lesson", "").lower()
                       or e.get("pattern") in ("runtime_env", "symlink_env")]
        assert len(env_entries) > 0, "symlink not permitted 应被某条规则捕获"

    def test_output_mismatch_extraction(self):
        """expected/got 格式 → PATTERN_OUTPUT_MISMATCH"""
        issues = [{
            "filename": "test_cli_attr_core_operations_fun.001.sh",
            "error": "FAIL: attr myattr value mismatch (expected 'myvalue', got 'Attribute \"myattr\" had a 7 byte value')",
        }]
        entries = extract_knowledge(issues, "runner", 0)
        mismatch_entries = [e for e in entries if e.get("pattern") == PATTERN_OUTPUT_MISMATCH]
        assert len(mismatch_entries) > 0, "应识别为 PATTERN_OUTPUT_MISMATCH"
        assert "Parse" in mismatch_entries[0]["lesson"]

