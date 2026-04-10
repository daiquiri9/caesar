"""coverage.py 的 lcov 解析测试

使用固定的 lcov 文本做 fixture，验证 parse_lcov 和 summarize_coverage。
"""

import pytest
from coverage import parse_lcov, summarize_coverage, _iter_target_lines


# 标准 lcov fixture
SAMPLE_LCOV = """\
TN:
SF:/workspace/attr/libattr/libattr.c
FN:42,attr_get
FN:80,attr_set
FNDA:5,attr_get
FNDA:0,attr_set
DA:42,5
DA:43,5
DA:44,0
DA:80,0
DA:81,0
BRDA:43,0,0,5
BRDA:43,0,1,0
LF:5
LH:2
BRF:2
BRH:1
end_of_record
SF:/workspace/attr/libattr/other.c
DA:10,3
DA:11,0
LF:2
LH:1
BRF:0
BRH:0
end_of_record
"""


class TestIterTargetLines:
    """_iter_target_lines 生成器"""

    def test_yields_only_target_section(self):
        lines = list(_iter_target_lines(SAMPLE_LCOV, "libattr.c"))
        # 不应包含 other.c 的内容
        assert not any("10,3" in l for l in lines)
        # 应包含 libattr.c 的内容
        assert any("DA:42,5" in l for l in lines)

    def test_empty_for_nonexistent_file(self):
        lines = list(_iter_target_lines(SAMPLE_LCOV, "nonexistent.c"))
        assert lines == []

    def test_path_suffix_matching(self):
        """SF 路径末尾匹配"""
        lines = list(_iter_target_lines(SAMPLE_LCOV, "other.c"))
        assert any("DA:10,3" in l for l in lines)


class TestParseLcov:
    """parse_lcov: 提取未覆盖的行/分支"""

    def test_finds_uncovered_lines(self):
        gaps = parse_lcov(SAMPLE_LCOV, "libattr.c")
        line_gaps = [g for g in gaps if g["type"] == "line"]
        uncovered_lines = {g["line"] for g in line_gaps}
        assert 44 in uncovered_lines
        assert 80 in uncovered_lines
        assert 81 in uncovered_lines

    def test_finds_uncovered_branches(self):
        gaps = parse_lcov(SAMPLE_LCOV, "libattr.c")
        branch_gaps = [g for g in gaps if g["type"] == "branch"]
        assert len(branch_gaps) == 1
        assert branch_gaps[0]["line"] == 43

    def test_no_duplicates(self):
        gaps = parse_lcov(SAMPLE_LCOV, "libattr.c")
        keys = [(g["line"], g["type"], g["detail"]) for g in gaps]
        assert len(keys) == len(set(keys))

    def test_covered_lines_not_returned(self):
        gaps = parse_lcov(SAMPLE_LCOV, "libattr.c")
        covered_lines = {g["line"] for g in gaps}
        assert 42 not in covered_lines  # DA:42,5 — covered
        assert 43 not in {g["line"] for g in gaps if g["type"] == "line"}


class TestSummarizeCoverage:
    """summarize_coverage: 汇总覆盖率数字"""

    def test_libattr_c_summary(self):
        summary = summarize_coverage(SAMPLE_LCOV, "libattr.c")
        assert summary["lines_total"] == 5
        assert summary["lines_covered"] == 2
        assert summary["branches_total"] == 2
        assert summary["branches_covered"] == 1

    def test_other_c_summary(self):
        summary = summarize_coverage(SAMPLE_LCOV, "other.c")
        assert summary["lines_total"] == 2
        assert summary["lines_covered"] == 1
        assert summary["branches_total"] == 0
        assert summary["branches_covered"] == 0

    def test_nonexistent_file_zeros(self):
        summary = summarize_coverage(SAMPLE_LCOV, "nonexistent.c")
        assert summary["lines_total"] == 0
        assert summary["lines_covered"] == 0


class TestEmptyLcov:
    """边界条件：空 lcov"""

    def test_parse_empty(self):
        assert parse_lcov("", "any.c") == []

    def test_summarize_empty(self):
        s = summarize_coverage("", "any.c")
        assert s["lines_total"] == 0
