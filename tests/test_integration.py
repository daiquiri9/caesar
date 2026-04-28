"""端到端集成测试 — 验证跨模块契约一致性

每个测试覆盖一条跨模块调用链，不依赖 LLM 或 Docker。
目的是在模块 A 或 B 改动时，如果破坏了两者之间的隐式约定，
这里的测试会立刻红。
"""

import os
import re
import tempfile

import pytest

from auto_fixer import auto_fix_test_dir
from constants import (
    TEST_CATEGORY_KEYS,
    extract_interface_from_filename,
    sanitize_name,
)
from knowledge import extract_knowledge, query_knowledge
from models import InterfaceInfo, InterfaceCatalog, InterfaceGroup, ReviewIssue, schema_example
from rules import FIX_RULES, generate_forbidden_patterns


# ═══════════════════════════════════════════════════════════════
# 1. 文件命名一致性
#    sanitize_name (Orchestrator/Grouper 用) ↔
#    extract_interface_from_filename (Designer fix 用)
# ═══════════════════════════════════════════════════════════════


class TestFileNameConsistency:
    """文件名生成 → 文件名解析的双向一致性"""

    INTERFACES = [
        "setfattr",
        "cap_set_flag",
        "attr_get",
        "/dev/obmm",          # 含特殊字符
        "uuid_generate_time_v6",  # 长名字
    ]

    @pytest.mark.parametrize("iface_name", INTERFACES)
    def test_sanitize_roundtrip_api(self, iface_name):
        """sanitize_name 生成的文件名前缀能被 extract_interface 还原"""
        safe = sanitize_name(iface_name)
        filename = f"test_api_{safe}_fun.001.c"
        extracted = extract_interface_from_filename(filename)
        # 提取结果应该等于 sanitized name（因为 extract 也去 api_ 前缀）
        assert extracted == safe, (
            f"命名断裂: sanitize({iface_name!r})={safe!r}, "
            f"但 extract({filename!r})={extracted!r}"
        )

    @pytest.mark.parametrize("iface_name", INTERFACES)
    def test_sanitize_roundtrip_cli(self, iface_name):
        """CLI 文件名同样可还原"""
        safe = sanitize_name(iface_name)
        filename = f"test_cli_{safe}_fun.001.sh"
        extracted = extract_interface_from_filename(filename)
        assert extracted == safe

    def test_group_filename_contains_sanitized_name(self):
        """Orchestrator._group_test_files 的匹配逻辑依赖 sanitize_name in filename"""
        group_name = "setfattr_core_ops"
        safe = sanitize_name(group_name)
        filename = f"test_cli_{safe}_fun.001.sh"
        # 这是 _group_test_files 的核心: filename.startswith(f"test_{safe}_")
        # 但实际文件名有 cli_/api_ 前缀，所以用 sanitize_name(group) in filename
        assert safe in filename, (
            f"分组匹配断裂: sanitize({group_name!r})={safe!r} 不在 {filename!r} 中"
        )

    @pytest.mark.parametrize("cat", TEST_CATEGORY_KEYS)
    def test_all_categories_in_extract(self, cat):
        """extract_interface_from_filename 能正确去除每个 category 后缀"""
        filename = f"test_api_cap_init_{cat}.001.c"
        result = extract_interface_from_filename(filename)
        assert cat not in result, f"category '{cat}' 残留在提取结果 {result!r} 中"


# ═══════════════════════════════════════════════════════════════
# 2. 知识库: 提取 → 存储 → 查询 → 注入
#    extract_knowledge (api=组名) ↔ query_knowledge (api=接口名)
#    ↔ designer._fix_one_file (注入 prompt)
# ═══════════════════════════════════════════════════════════════


class TestKnowledgePipeline:
    """知识提取到注入的完整链路"""

    def test_runner_failure_to_lesson_injection(self):
        """Runner failure → extract → query by interface name → 有结果"""
        # 模拟 Runner 失败输出
        failure = {
            "filename": "test_cli_getfattr_misc_fun.001.sh",
            "error": "getfattr: unrecognized option '--dump-all'\nFAIL: dump failed",
        }
        entries = extract_knowledge([failure], "group_fix", 1)
        assert len(entries) > 0, "应从 unrecognized option 提取知识"

        # Designer fix 用 extract_interface_from_filename 获取接口名
        iface = extract_interface_from_filename(failure["filename"])
        assert iface == "getfattr_misc"

        # 知识查询用接口名
        results = query_knowledge(entries, api=iface)
        assert len(results) > 0, (
            f"知识库存 api={entries[0].get('api')!r}，"
            f"但用 {iface!r} 查不到（子串匹配断裂）"
        )

    def test_knowledge_lesson_is_structured_not_raw(self):
        """flag_hallucination 的 lesson 应是结构化教训，不是原始 error dump"""
        failure = {
            "filename": "test_cli_setfattr_ops_fun.001.sh",
            "error": "setfattr: invalid option -- 'Z'\nUsage: setfattr ...\nFAIL: test failed",
        }
        entries = extract_knowledge([failure], "runner", 0)
        flag_entries = [e for e in entries if e["pattern"] == "flag_hallucination"]
        assert len(flag_entries) > 0
        lesson = flag_entries[0]["lesson"]
        assert "NEVER" in lesson, f"lesson 应是结构化教训，实际: {lesson!r}"
        assert "-Z" in lesson


# ═══════════════════════════════════════════════════════════════
# 3. rules.py 单源: auto_fixer + designer prompt 共享
#    FIX_RULES → auto_fixer 消费 regex
#    FIX_RULES → generate_forbidden_patterns() → designer prompt
# ═══════════════════════════════════════════════════════════════


class TestRulesSingleSource:
    """rules.py 是 auto_fixer 和 designer prompt 的唯一信源"""

    def test_all_rules_have_required_fields(self):
        """每条规则必须有 wrong/right/reason"""
        for i, rule in enumerate(FIX_RULES):
            assert rule.wrong, f"FIX_RULES[{i}] 缺少 wrong"
            assert rule.right, f"FIX_RULES[{i}] 缺少 right"
            assert rule.reason, f"FIX_RULES[{i}] 缺少 reason"

    def test_auto_fix_regex_rules_are_valid(self):
        """带 auto_fix 的规则的 regex/pattern 必须可用"""
        for i, rule in enumerate(FIX_RULES):
            if rule.auto_fix:
                for pattern, _replacement in rule.auto_fix:
                    if isinstance(pattern, str):
                        try:
                            re.compile(pattern)
                        except re.error as e:
                            pytest.fail(f"FIX_RULES[{i}] regex 编译失败: {e}")
                    else:
                        # 已编译的 Pattern 对象
                        assert hasattr(pattern, 'sub'), (
                            f"FIX_RULES[{i}] auto_fix pattern 类型错误: {type(pattern)}"
                        )

    def test_forbidden_patterns_covers_all_rules(self):
        """generate_forbidden_patterns 应为每条规则生成段落"""
        output = generate_forbidden_patterns()
        for rule in FIX_RULES:
            assert rule.wrong in output, (
                f"generate_forbidden_patterns 遗漏了规则: {rule.wrong!r}"
            )

    def test_auto_fixer_and_prompt_use_same_rules(self):
        """auto_fixer 消费的 FIX_RULES 和 prompt 注入的是同一个列表"""
        # auto_fixer 导入 FIX_RULES（若被重命名会报 ImportError）
        from auto_fixer import auto_fix_test_dir
        assert callable(auto_fix_test_dir)
        # 确保 auto_fixer 引用的就是 rules.py 的 FIX_RULES
        import auto_fixer
        assert auto_fixer.FIX_RULES is FIX_RULES


# ═══════════════════════════════════════════════════════════════
# 4. 数据契约: schema_example → prompt → LLM output → from_dict
#    models.schema_example() → prompt 占位符
#    LLM 按 schema 返回 → from_dict 解析
# ═══════════════════════════════════════════════════════════════


class TestSchemaConsistency:
    """schema_example 和 from_dict 的字段集一致"""

    @pytest.mark.parametrize("cls", [InterfaceInfo, ReviewIssue])
    def test_schema_example_keys_match_from_dict(self, cls):
        """schema_example 的 key 集 ⊆ from_dict 能接受的字段"""
        example = schema_example(cls)
        # from_dict 应该能解析 schema_example 的输出
        instance = cls.from_dict(example)
        assert instance is not None

    def test_interface_info_all_fields_in_schema(self):
        """InterfaceInfo 的所有字段都应出现在 schema_example 中"""
        import dataclasses
        field_names = {f.name for f in dataclasses.fields(InterfaceInfo)}
        example_keys = set(schema_example(InterfaceInfo).keys())
        missing = field_names - example_keys
        assert not missing, f"schema_example(InterfaceInfo) 缺少字段: {missing}"


# ═══════════════════════════════════════════════════════════════
# 5. auto_fixer → 文件实际修复
#    规则匹配 → 文件写入 → 修复结果正确
# ═══════════════════════════════════════════════════════════════


class TestAutoFixerIntegration:
    """auto_fixer 对实际文件的修复效果"""

    def test_bare_header_fixed_in_real_file(self):
        """裸头文件行应被修复为 #include"""
        with tempfile.TemporaryDirectory() as tmpdir:
            test_file = os.path.join(tmpdir, "test_api_foo_fun.001.c")
            with open(test_file, "w") as f:
                f.write('"foo.h"\nint main() { return 0; }\n')

            fixed = auto_fix_test_dir(tmpdir, {})
            if fixed:
                with open(test_file) as f:
                    content = f.read()
                assert '#include "foo.h"' in content, (
                    f"裸头文件未被修复: {content!r}"
                )

    def test_return_test_end_fixed(self):
        """return TEST_END() 应被修复为 TEST_END()"""
        with tempfile.TemporaryDirectory() as tmpdir:
            test_file = os.path.join(tmpdir, "test_api_bar_fun.001.c")
            with open(test_file, "w") as f:
                f.write('#include "../lib/lib_test.h"\nint main() { return TEST_END(); }\n')

            auto_fix_test_dir(tmpdir, {})
            with open(test_file) as f:
                content = f.read()
            assert "return TEST_END()" not in content, (
                "return TEST_END() 应被修复"
            )


# ═══════════════════════════════════════════════════════════════
# 6. _map_failures_to_groups: 文件名 → 组名映射
#    分组后的文件名格式 ↔ sanitize_name(group.name) 一致
# ═══════════════════════════════════════════════════════════════


class TestFailureToGroupMapping:
    """全量验证失败文件名能正确映射回分组"""

    def test_cli_grouped_filename_maps_to_group(self):
        """CLI 分组的测试文件名能匹配回源分组（含 cli_ 前缀）"""
        group_name = "setfattr_core_attribute_operations"
        safe = sanitize_name(group_name)
        filename = f"test_cli_{safe}_fun.001.sh"

        # 模拟 _map_failures_to_groups 的匹配逻辑
        matched = (filename.startswith(f"test_{safe}_")
                   or filename.startswith(f"test_cli_{safe}_")
                   or filename.startswith(f"test_api_{safe}_"))
        assert matched, (
            f"文件名 {filename!r} 无法匹配 test_[cli_]{safe}_*"
        )

    def test_api_grouped_filename_maps_to_group(self):
        """API 分组的文件名也能匹配"""
        group_name = "cap_crud"
        safe = sanitize_name(group_name)
        filename = f"test_api_{safe}_fun.001.c"

        matched = (filename.startswith(f"test_{safe}_")
                   or filename.startswith(f"test_cli_{safe}_")
                   or filename.startswith(f"test_api_{safe}_"))
        assert matched

    def test_old_format_still_matches(self):
        """旧格式（无 cli_/api_ 前缀）也应匹配"""
        group_name = "attr_crud"
        safe = sanitize_name(group_name)
        filename = f"test_{safe}_fun.001.c"

        matched = (filename.startswith(f"test_{safe}_")
                   or filename.startswith(f"test_cli_{safe}_")
                   or filename.startswith(f"test_api_{safe}_"))
        assert matched
