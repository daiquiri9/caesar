"""数据契约测试

验证 Agent 间数据管道的完整性，防止 from_dict 静默丢弃字段。

测试方法：
  1. 对每个 dataclass 的 from_dict，传入包含未知字段的 dict
  2. 验证 _warn_dropped_fields 能正确检测未知字段
  3. 验证 from_dict → to_dict 不丢失已知字段（round-trip 测试）
"""

import logging
from dataclasses import fields as dc_fields

from models import (
    InterfaceInfo,
    ReviewIssue,
    ReviewReport,
    TestFileInfo,
    TestResult,
    _warn_dropped_fields,
)


def test_warn_dropped_fields(caplog):
    """未知字段应触发 WARNING 日志"""
    d = {"type": "test", "detail": "x", "UNKNOWN_FIELD": "oops"}
    with caplog.at_level(logging.WARNING):
        _warn_dropped_fields(ReviewIssue, d)
    assert "UNKNOWN_FIELD" in caplog.text
    assert "丢弃未知字段" in caplog.text


def test_no_warn_for_known_fields(caplog):
    """所有字段都已知时不应有 WARNING"""
    d = {"type": "test", "detail": "x", "file": "a.c",
         "interface": "foo", "suggestion": "bar"}
    with caplog.at_level(logging.WARNING):
        _warn_dropped_fields(ReviewIssue, d)
    assert caplog.text == ""


def test_review_issue_roundtrip():
    """ReviewIssue from_dict → asdict 不丢字段"""
    d = {
        "type": "coverage_gap",
        "detail": "接口 X 缺少 abn 测试",
        "file": "",
        "interface": "uuid_clear",
        "suggestion": "生成 abn 测试",
    }
    issue = ReviewIssue.from_dict(d)
    assert issue.interface == "uuid_clear"
    assert issue.suggestion == "生成 abn 测试"

    # round-trip through ReviewReport
    report = ReviewReport(status="fail", total_issues=1, issues=[issue])
    out = report.to_dict()
    assert out["issues"][0]["interface"] == "uuid_clear"
    assert out["issues"][0]["suggestion"] == "生成 abn 测试"


def test_all_dataclass_fields_in_from_dict():
    """验证每个 dataclass 的 from_dict 方法至少提取了所有字段

    如果有人给 dataclass 加了新字段但忘了更新 from_dict，这个测试会失败。
    """
    classes = [InterfaceInfo, TestFileInfo, ReviewIssue, TestResult]
    for cls in classes:
        field_names = {f.name for f in dc_fields(cls)}
        # 用全空 dict 调用 from_dict（依赖默认值）
        obj = cls.from_dict({})
        from dataclasses import asdict
        serialized = asdict(obj)
        assert set(serialized.keys()) == field_names, (
            f"{cls.__name__}: from_dict 产出的字段 {set(serialized.keys())} "
            f"与 dataclass 定义 {field_names} 不匹配"
        )


def test_parse_batch_output_fields_subset_of_testresult():
    """生产者（_parse_batch_output）返回的字段必须是 TestResult 定义字段的子集

    防止上游新增字段而 dataclass 未同步的问题（如 duration 事件）。
    """
    from utils.docker_manager import DockerManager

    dm = DockerManager({"runner": {"docker_image": "test:latest"}})
    # 模拟一段正常输出
    fake_output = (
        f"{dm._MARKER_START} test_foo.c\n"
        f"hello world\n"
        f"{dm._MARKER_END} test_foo.c 0\n"
    )
    results = dm._parse_batch_output(fake_output, [{"filename": "test_foo.c", "type": "c"}])
    assert len(results) == 1

    result_keys = set(results[0].keys())
    dataclass_keys = {f.name for f in dc_fields(TestResult)}
    extra = result_keys - dataclass_keys
    assert not extra, (
        f"_parse_batch_output 返回了 TestResult 未定义的字段: {extra}，"
        f"请在 TestResult dataclass 中添加这些字段"
    )

def test_analyzer_prompt_schema_matches_interfaceinfo():
    """Analyzer prompt 的 JSON schema 字段必须与 InterfaceInfo dataclass 一致

    防止 prompt 要求 LLM 返回 type/details/test_priority 等字段，
    但 InterfaceInfo 不消费，导致 _warn_dropped_fields 告警。
    """
    import json
    import re

    with open("prompts/analyzer.md", encoding="utf-8") as f:
        content = f.read()

    # 提取 JSON 代码块
    m = re.search(r"```json\s*\n(.+?)\n```", content, re.DOTALL)
    assert m, "analyzer.md 中未找到 JSON schema"
    schema = json.loads(m.group(1))

    # 取 interfaces[0] 的字段
    prompt_fields = set(schema["interfaces"][0].keys())
    dataclass_fields = {f.name for f in dc_fields(InterfaceInfo)}

    # prompt 字段必须是 dataclass 的子集（不能多）
    extra_in_prompt = prompt_fields - dataclass_fields
    assert not extra_in_prompt, (
        f"Analyzer prompt 要求了 InterfaceInfo 未定义的字段: {extra_in_prompt}，"
        f"请同步 prompt schema 或 dataclass"
    )

    # dataclass 字段必须是 prompt 的子集（不能少）
    missing_in_prompt = dataclass_fields - prompt_fields
    assert not missing_in_prompt, (
        f"InterfaceInfo 定义了但 prompt 未要求的字段: {missing_in_prompt}，"
        f"LLM 不会返回这些字段"
    )


if __name__ == "__main__":
    import pytest
    pytest.main([__file__, "-v"])
