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

def test_schema_example_matches_dataclass():
    """schema_example() 输出的字段必须与 dataclass 定义完全一致

    schema_example 是 prompt schema 的唯一信源，
    如果它和 dataclass 不一致，LLM 收到的 schema 就是错的。
    """
    from models import InterfaceInfo, ReviewIssue, TestResult, schema_example

    for cls in [InterfaceInfo, ReviewIssue, TestResult]:
        example = schema_example(cls)
        example_keys = set(example.keys())
        dataclass_keys = {f.name for f in dc_fields(cls)}
        assert example_keys == dataclass_keys, (
            f"{cls.__name__}: schema_example 字段 {example_keys} "
            f"与 dataclass 定义 {dataclass_keys} 不匹配"
        )


if __name__ == "__main__":
    import pytest
    pytest.main([__file__, "-v"])
