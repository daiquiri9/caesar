"""确定性自动修复模块

在 Reviewer 审查之前运行，对 C 测试文件应用无歧义的文本替换修复。
修复后 Reviewer 不再重复检测这些模式，实现检测与修复零冗余。

修复规则:
  1. SIGSEGC → SIGSEGV (typo)
  2. TEST_END(); return 0; → return TEST_END();
  3. exit() → _exit() in fork child
  4. TEST_ASSERT_EQ(a, b) → TEST_ASSERT((a) == (b), "a == b")
  5. TEST_ASSERT_NEQ(a, b) → TEST_ASSERT((a) != (b), "a != b")
  6. TEST_ASSERT_NOT_NULL(x) → TEST_ASSERT((x) != NULL, "x != NULL")
  7. 缺 lib_test.h → 删除自定义宏 + 插入 #include
  8. 禁用框架 #include → 删除该行
"""

import logging
import os
import re

from constants import FORBIDDEN_TEST_FRAMEWORKS, TEST_LIB_C_INCLUDE

logger = logging.getLogger(__name__)


def auto_fix_test_dir(test_dir: str) -> int:
    """扫描目录，修复所有可确定性修复的 C 文件。

    Returns:
        修复的文件数
    """
    fixed_count = 0
    for filename in sorted(os.listdir(test_dir)):
        if not filename.endswith(".c"):
            continue
        filepath = os.path.join(test_dir, filename)
        try:
            with open(filepath, encoding="utf-8") as f:
                original = f.read()
        except Exception:
            continue

        modified = fix_c_file(original)
        if modified != original:
            with open(filepath, "w", encoding="utf-8") as f:
                f.write(modified)
            fixed_count += 1
            logger.info(f"[AutoFix] {filename}")

    return fixed_count


def fix_c_file(content: str) -> str:
    """对单个 C 文件应用所有确定性修复规则。"""

    # 1. SIGSEGC → SIGSEGV (typo)
    content = content.replace("SIGSEGC", "SIGSEGV")

    # 2. TEST_END(); return 0; → return TEST_END();
    content = re.sub(
        r'TEST_END\(\)\s*;\s*\n(\s*)return\s+0\s*;',
        r'return TEST_END();',
        content,
    )

    # 3. exit() → _exit() in fork child (只在有 fork 的文件中)
    if 'fork()' in content and '_exit' not in content:
        content = re.sub(r'\bexit\s*\(', '_exit(', content)

    # 4. TEST_ASSERT_EQ(a, b) → TEST_ASSERT((a) == (b), "a == b")
    content = re.sub(
        r'TEST_ASSERT_EQ\s*\(([^)]+)\)',
        _rewrite_assert_eq,
        content,
    )

    # 5. TEST_ASSERT_NEQ(a, b) → TEST_ASSERT((a) != (b), "a != b")
    content = re.sub(
        r'TEST_ASSERT_NEQ\s*\(([^)]+)\)',
        _rewrite_assert_neq,
        content,
    )

    # 6. TEST_ASSERT_NOT_NULL(x) → TEST_ASSERT((x) != NULL, "x != NULL")
    content = re.sub(
        r'TEST_ASSERT_NOT_NULL\s*\(([^)]+)\)',
        _rewrite_assert_not_null,
        content,
    )

    # 7. 缺少 lib_test.h → 删除自定义宏 + 插入 include
    if TEST_LIB_C_INCLUDE not in content:
        if '#define TEST_ASSERT' in content or '#define TEST_START' in content:
            content = re.sub(
                r'^#define\s+TEST_(ASSERT|START|END)\b[^\n]*\n',
                '',
                content,
                flags=re.MULTILINE,
            )
        if '#include' in content:
            content = re.sub(
                r'(#include\s)',
                f'{TEST_LIB_C_INCLUDE}\n\\1',
                content,
                count=1,
            )

    # 8. 禁用框架 #include → 删除该行
    for lib in FORBIDDEN_TEST_FRAMEWORKS:
        if lib in content:
            content = re.sub(
                rf'^#include\s*[<"].*{re.escape(lib)}.*[>"]\s*\n',
                '',
                content,
                flags=re.MULTILINE,
            )

    return content


# ── 内部 helper ──

def _rewrite_assert_eq(m: re.Match) -> str:
    args = m.group(1)
    parts = args.split(',', 1)
    if len(parts) == 2:
        a, b = parts[0].strip(), parts[1].strip()
        return f'TEST_ASSERT(({a}) == ({b}), "{a} == {b}")'
    return m.group(0)


def _rewrite_assert_neq(m: re.Match) -> str:
    args = m.group(1)
    parts = args.split(',', 1)
    if len(parts) == 2:
        a, b = parts[0].strip(), parts[1].strip()
        return f'TEST_ASSERT(({a}) != ({b}), "{a} != {b}")'
    return m.group(0)


def _rewrite_assert_not_null(m: re.Match) -> str:
    x = m.group(1).strip()
    return f'TEST_ASSERT(({x}) != NULL, "{x} != NULL")'
