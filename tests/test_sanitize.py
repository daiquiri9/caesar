"""llm_client._sanitize_json_result 回归测试

背景：该函数曾假设所有 list 字段都是 list[dict]，导致
_inline_review 的 list[str] issues 被静默清洗为空列表。
此测试确保各 caller 的 schema 均不被误杀。
"""

import pytest

from llm_client import LLMClient

sanitize = LLMClient._sanitize_json_result


class TestSanitizeJsonResult:
    """覆盖所有已知 caller schema 的回归测试"""

    # ── inline_review 场景 (list[str]) ──────────────────────
    def test_str_list_preserved(self):
        """inline_review 返回 issues: list[str] — 不得清洗"""
        data = {"status": "fixed", "issues": ["缺少断言", "头文件路径错误"], "code_content": "..."}
        result = sanitize(data)
        assert result["issues"] == ["缺少断言", "头文件路径错误"]

    def test_empty_str_list_preserved(self):
        data = {"issues": []}
        result = sanitize(data)
        assert result["issues"] == []

    # ── reviewer 场景 (list[dict]) ──────────────────────────
    def test_dict_list_preserved(self):
        """reviewer 返回 issues: list[dict] — 不得清洗"""
        issues = [{"type": "missing_call", "file": "a.c", "description": "..."}]
        data = {"issues": issues}
        result = sanitize(data)
        assert result["issues"] == issues

    # ── LLM 畸形输出 (nested list) ─────────────────────────
    def test_nested_dict_list_flattened(self):
        """LLM 偶尔返回 [[{...}, {...}]] — 应展平为 [{...}, {...}]"""
        data = {"issues": [[{"type": "a"}, {"type": "b"}]]}
        result = sanitize(data)
        assert result["issues"] == [{"type": "a"}, {"type": "b"}]

    def test_mixed_dict_and_str_filters_str(self):
        """混合列表中非 dict 元素应被过滤"""
        data = {"issues": [{"type": "a"}, "bad string"]}
        result = sanitize(data)
        assert result["issues"] == [{"type": "a"}]

    # ── 边界情况 ───────────────────────────────────────────
    def test_non_dict_input_passthrough(self):
        assert sanitize("not a dict") == "not a dict"
        assert sanitize(42) == 42

    def test_non_list_fields_untouched(self):
        data = {"status": "ok", "count": 3, "nested": {"a": 1}}
        result = sanitize(data)
        assert result == {"status": "ok", "count": 3, "nested": {"a": 1}}

    def test_int_list_preserved(self):
        """纯数值列表不得清洗"""
        data = {"scores": [1, 2, 3]}
        result = sanitize(data)
        assert result["scores"] == [1, 2, 3]
