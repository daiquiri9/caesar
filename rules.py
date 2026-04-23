"""修复规则单源定义（Single Source of Truth）

所有「什么写法是错的、正确写法是什么」的知识集中在此。
消费方：
  - auto_fixer.py   → 读取 auto_fix 字段，确定性修复
  - designer_code.md → 通过 {{FIX_RULES}} 占位符注入禁止模式段落
  - knowledge.py     → 不重复定义（只保留语义级、auto_fixer 无法修的规则）

新增/修改规则只改这一个文件。
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class FixRule:
    """一条修复规则"""
    id: str             # 唯一标识
    wrong: str          # 错误写法示例（用于 prompt 展示）
    right: str          # 正确写法示例
    reason: str         # 原因（1 句话）
    auto_fix: list[tuple[str, str]] | None = None  # [(regex_pattern, replacement), ...]


# ── 自动可修复规则 ──────────────────────────────────────────────

FIX_RULES: list[FixRule] = [
    FixRule(
        id="no-return-test-end",
        wrong='return TEST_END();',
        right='TEST_END();',
        reason="TEST_END() 宏内部已有 return，外面不能再套 return（编译错误）",
        auto_fix=[
            (r'return\s+TEST_END\(\)\s*;', r'TEST_END();'),
            (r'TEST_END\(\)\s*;\s*\n(\s*)return\s+0\s*;', r'TEST_END();'),
        ],
    ),
    FixRule(
        id="no-assert-variants",
        wrong='TEST_ASSERT_EQ(a, b);',
        right='TEST_ASSERT(a == b, "a should equal b");',
        reason="只有 TEST_ASSERT(cond, msg)，不存在 TEST_ASSERT_EQ/NEQ/NOT_NULL 等变体",
        # auto_fix 由 auto_fixer 的回调函数处理，这里只声明元数据
        auto_fix=None,
    ),
    FixRule(
        id="use-exit-underscore",
        wrong='if (pid == 0) { ...; exit(1); }',
        right='if (pid == 0) { ...; _exit(1); }',
        reason="fork 子进程中必须用 _exit()，exit() 会 flush 父进程的 stdio 缓冲区",
        auto_fix=None,  # 需要上下文判断（只在含 fork 的文件中）
    ),
    FixRule(
        id="fix-sigsegc-typo",
        wrong='signal(SIGSEGC, handler);',
        right='signal(SIGSEGV, handler);',
        reason="SIGSEGC 不存在，正确拼写是 SIGSEGV",
        auto_fix=[("SIGSEGC", "SIGSEGV")],
    ),
    FixRule(
        id="null-needs-fork",
        wrong='uuid_copy(NULL, src);  // SIGSEGV!',
        right='pid_t pid = fork();\nif (pid == 0) { uuid_copy(NULL, src); _exit(0); }\nwaitpid(pid, &status, 0);\nTEST_ASSERT(WIFSIGNALED(status), "should crash on NULL");',
        reason="大多数 C 库函数不检查 NULL，会直接 SIGSEGV。异常测试必须用 fork() 隔离",
        auto_fix=None,  # 语义级，不能自动修
    ),
    FixRule(
        id="no-exact-compare",
        wrong='TEST_ASSERT(uuid_compare(a, b) == 1, "wrong");',
        right='TEST_ASSERT(uuid_compare(a, b) > 0, "a > b");',
        reason="比较函数返回正/负值，不一定是 ±1，只检查符号",
        auto_fix=None,
    ),
    FixRule(
        id="no-tautology",
        wrong='TEST_ASSERT((x < 0) || (x == 0) || (x > 0), "tautology");',
        right='TEST_ASSERT(x == 0, "should be zero");',
        reason="永真/永假断言什么都测不出来",
        auto_fix=None,
    ),
    FixRule(
        id="no-exact-random-count",
        wrong='TEST_ASSERT(unique_count == 10000, "all unique");',
        right='TEST_ASSERT(unique_count >= 9990, "at least 99.9% unique");',
        reason="随机/唯一性数据不要用精确断言，留容差",
        auto_fix=None,
    ),
    FixRule(
        id="fix-include-path",
        wrong='#include <proj/header.h>\n#include "../proj/header.h"',
        right='#include "header.h"',
        reason="不要用子目录路径引用项目头文件，编译器 -I 已指向正确目录，直接写文件名",
        auto_fix=[
            # <proj/header.h> → "header.h"（排除系统目录 sys/、linux/ 等）
            (r'#include\s*<(?!sys/|linux/|arpa/|net/|bits/|asm/|scsi/|uapi/|netinet/)(\w+/)(\w+\.h)>',
             r'#include "\2"'),
            # "../proj/header.h"（排除 ../lib/ 测试库路径）→ "header.h"
            (r'#include\s*"\.\./(?!lib/)([^"]+/)([^"/]+\.h)"', r'#include "\2"'),
            # "proj/header.h"（非相对路径的子目录写法）→ "header.h"
            (r'#include\s*"(?!\.\./)(\w+/)(\w+\.h)"', r'#include "\2"'),
        ],
    ),
    FixRule(
        id="fix-bare-header",
        wrong='"../lib/lib_test.h"\n<stdlib.h>',
        right='#include "../lib/lib_test.h"\n#include <stdlib.h>',
        reason="头文件引用必须有 #include 前缀，不能只写裸字符串/尖括号",
        auto_fix=[
            # 行首裸 <foo.h> → #include <foo.h>
            (r'^(?!#include\b)(<[a-zA-Z_/]+\.h>)\s*$', r'#include \1'),
            # 行首裸 "foo.h" → #include "foo.h"
            (r'^(?!#include\b)("[\w./_-]+\.h")\s*$', r'#include \1'),
        ],
    ),
    FixRule(
        id="shellcheck-sc2140",
        wrong='grep -q "user.comment="hello world""',
        right="grep -q 'user.comment=\"hello world\"'",
        reason="Bash 脚本中严禁嵌套未转义的双引号（触发 SC2140 报错），带有双引号的精确匹配应当用单引号包围外层",
        auto_fix=[
            # 捕获 "key="val"" 并替换为 'key="val"'
            (r'"([\w.-]+?)="([^"\n]+?)""', r"'\1=" + '"' + r"\2" + '"' + r"'"),
        ],
    ),
    FixRule(
        id="shellcheck-sc2155",
        wrong='local output=$(some_command)',
        right='local output\noutput=$(some_command)',
        reason="local 与赋值合并会屏蔽命令返回值（SC2155），必须分开声明和赋值",
        auto_fix=[
            # local var=$(cmd) → local var\n + 原缩进 + var=$(cmd)
            (r'^(\s*)local\s+(\w+)=(\$\(.+\))\s*$', r'\1local \2\n\1\2=\3'),
        ],
    ),
    FixRule(
        id="shellcheck-sc2164",
        wrong='cd "$dir"',
        right='cd "$dir" || exit 1',
        reason="cd 可能失败（SC2164），必须加 || exit 1 防止后续命令在错误目录执行",
        auto_fix=[
            # cd xxx → cd xxx || exit 1（排除已有 || 的行）
            (r'^(\s*cd\s+[^|\n]+)$', r'\1 || exit 1'),
        ],
    ),
]


def generate_forbidden_patterns() -> str:
    """从规则定义生成 prompt 中的「禁止模式」段落

    输出 Markdown 格式，注入到 designer_code.md 的 {{FIX_RULES}} 占位符。
    """
    lines: list[str] = []
    for i, rule in enumerate(FIX_RULES, 1):
        lines.append(f"#### 7{chr(96 + i)}. {rule.reason}")
        lines.append("```c")
        lines.append("// ❌ WRONG")
        lines.append(rule.wrong)
        lines.append("")
        lines.append("// ✅ CORRECT")
        lines.append(rule.right)
        lines.append("```")
        lines.append("")
    return "\n".join(lines)
