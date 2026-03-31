"""确定性自动修复模块

在 Reviewer 审查之前运行，对 C 测试文件应用无歧义的文本替换修复。
修复后 Reviewer 不再重复检测这些模式，实现检测与修复零冗余。

修复规则:
  1. SIGSEGC → SIGSEGV (typo)
  2. return TEST_END(); → TEST_END(); (宏内已有 return)
  3. exit() → _exit() in fork child
  4. TEST_ASSERT_EQ(a, b) → TEST_ASSERT((a) == (b), "a == b")
  5. TEST_ASSERT_NEQ(a, b) → TEST_ASSERT((a) != (b), "a != b")
  6. TEST_ASSERT_NOT_NULL(x) → TEST_ASSERT((x) != NULL, "x != NULL")
  7. 缺 lib_test.h → 删除自定义宏 + 插入 #include
  8. 禁用框架 #include → 删除该行
  9. POSIX 标准头文件自动补全（根据函数/类型使用推断）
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

    # 0. 清除控制字符（LLM 输出偶尔夹带 SOH/STX 等不可见字符）
    content = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', '', content)

    # 1. SIGSEGC → SIGSEGV (typo)
    content = content.replace("SIGSEGC", "SIGSEGV")

    # 2. TEST_END() 宏内部已有 return，外面不能再套 return
    #    修正: return TEST_END(); → TEST_END();
    #    修正: TEST_END(); return 0; → TEST_END();
    content = re.sub(
        r'return\s+TEST_END\(\)\s*;',
        r'TEST_END();',
        content,
    )
    content = re.sub(
        r'TEST_END\(\)\s*;\s*\n(\s*)return\s+0\s*;',
        r'TEST_END();',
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

    # 9. POSIX 标准头文件自动补全
    content = _ensure_standard_includes(content)

    return content


# ── POSIX 头文件推断 ──

# 函数调用 → 头文件映射（用 \bfunc\s*\( 匹配，避免变量名误命中）
_FUNC_HEADERS: dict[str, list[str]] = {
    "stdio.h": [
        "printf", "fprintf", "sprintf", "snprintf", "fopen", "fclose",
        "fread", "fwrite", "fgets", "fputs", "perror", "puts", "getline",
        "sscanf", "fscanf", "fflush", "fseek", "ftell", "rewind", "remove",
    ],
    "stdlib.h": [
        "malloc", "calloc", "realloc", "free", "atoi", "atol", "atof",
        "strtol", "strtoul", "strtod", "abs", "rand", "srand",
        "getenv", "system", "mkstemp", "realpath",
    ],
    "string.h": [
        "strlen", "strcmp", "strncmp", "strcpy", "strncpy", "strcat",
        "strncat", "memcpy", "memset", "memcmp", "strdup", "strerror",
        "strstr", "strchr", "strrchr", "strtok", "memmove",
    ],
    "unistd.h": [
        "fork", "execl", "execv", "execvp", "pipe", "close", "read",
        "write", "getpid", "getppid", "sleep", "usleep", "access",
        "getcwd", "chdir", "_exit", "dup", "dup2", "sysconf", "getopt",
        "unlink", "rmdir", "link", "symlink", "readlink", "isatty",
    ],
    "signal.h": [
        "signal", "sigaction", "kill", "raise", "sigprocmask",
        "sigemptyset", "sigfillset", "sigaddset",
    ],
    "sys/wait.h": ["waitpid", "wait"],
    "fcntl.h": ["open", "fcntl"],
    "sys/stat.h": ["stat", "fstat", "lstat", "mkdir", "chmod", "fchmod"],
    "pthread.h": [
        "pthread_create", "pthread_join", "pthread_mutex_init",
        "pthread_mutex_lock", "pthread_mutex_unlock", "pthread_mutex_destroy",
    ],
    "time.h": ["time", "clock", "difftime", "mktime", "strftime", "localtime", "gmtime"],
    "math.h": ["sin", "cos", "sqrt", "pow", "fabs", "ceil", "floor", "log", "exp"],
    "setjmp.h": ["setjmp", "longjmp", "sigsetjmp", "siglongjmp"],
    "errno.h": [],  # errno 不是函数，用常量检测
    "dirent.h": ["opendir", "readdir", "closedir"],
}

# 常量/类型 → 头文件映射（用 \bTOKEN\b 匹配）
_CONST_HEADERS: dict[str, list[str]] = {
    "signal.h": ["SIGSEGV", "SIGTERM", "SIGINT", "SIGABRT", "SIGKILL",
                 "SIGUSR1", "SIGUSR2", "SIGPIPE", "SIGCHLD", "SIGALRM"],
    "errno.h": ["errno", "EINVAL", "ENOMEM", "ENOENT", "EPERM", "EACCES",
               "EEXIST", "ENOSYS", "ERANGE", "EBADF"],
    "stdlib.h": ["EXIT_SUCCESS", "EXIT_FAILURE", "NULL"],
    "limits.h": ["INT_MAX", "INT_MIN", "LONG_MAX", "LONG_MIN",
                 "UINT_MAX", "PATH_MAX", "SSIZE_MAX"],
    "stdint.h": ["INT8_MAX", "INT16_MAX", "INT32_MAX", "INT64_MAX",
                 "UINT8_MAX", "UINT16_MAX", "UINT32_MAX", "UINT64_MAX",
                 "SIZE_MAX"],
    "stdbool.h": ["true", "false"],
    "fcntl.h": ["O_RDONLY", "O_WRONLY", "O_RDWR", "O_CREAT",
                "O_TRUNC", "O_APPEND", "O_EXCL", "O_NONBLOCK"],
    "sys/wait.h": ["WIFEXITED", "WEXITSTATUS", "WIFSIGNALED", "WTERMSIG"],
    "sys/stat.h": ["S_IRUSR", "S_IWUSR", "S_IXUSR", "S_IRGRP", "S_IROTH"],
}

# 类型名 → 头文件（用 \bTYPE\b 匹配）
_TYPE_HEADERS: dict[str, list[str]] = {
    "sys/types.h": ["pid_t", "uid_t", "gid_t", "mode_t", "off_t", "ssize_t"],
    "stdint.h": ["int8_t", "int16_t", "int32_t", "int64_t",
                 "uint8_t", "uint16_t", "uint32_t", "uint64_t"],
    "stddef.h": ["size_t", "ptrdiff_t"],
    "stdbool.h": ["bool"],
    "pthread.h": ["pthread_t", "pthread_mutex_t", "pthread_attr_t"],
    "signal.h": ["sigset_t"],
    "setjmp.h": ["jmp_buf", "sigjmp_buf"],
    "time.h": ["time_t", "clock_t"],
    "dirent.h": ["DIR"],
    "stdio.h": ["FILE"],
}


def _ensure_standard_includes(content: str) -> str:
    """根据代码中使用的函数/类型/常量，自动补全缺失的标准头文件。"""
    needed: set[str] = set()

    # 函数调用检测：\bfunc\s*\(
    for header, funcs in _FUNC_HEADERS.items():
        for func in funcs:
            if re.search(rf'\b{func}\s*\(', content):
                needed.add(header)
                break  # 同一头文件只需匹配一个

    # 常量检测：\bCONST\b
    for header, consts in _CONST_HEADERS.items():
        for const in consts:
            if re.search(rf'\b{const}\b', content):
                needed.add(header)
                break

    # 类型检测：\bTYPE\b
    for header, types in _TYPE_HEADERS.items():
        for typ in types:
            if re.search(rf'\b{typ}\b', content):
                needed.add(header)
                break

    # NULL 特殊处理：stdio.h/stdlib.h/stddef.h 任一已包含即可
    null_providers = {"stdlib.h", "stdio.h", "stddef.h"}
    if "stdlib.h" in needed and any(f'<{h}>' in content or f'"{h}"' in content for h in null_providers):
        pass  # 已有 NULL 来源，不重复加

    # 过滤已包含的头文件
    missing = []
    for header in sorted(needed):
        # 匹配 #include <header> 或 #include "header"
        if not re.search(rf'#include\s*[<"]{re.escape(header)}[>"]', content):
            missing.append(header)

    if not missing:
        return content

    # 在第一个 #include 前插入缺失的头文件
    insert = "\n".join(f"#include <{h}>" for h in missing)
    if '#include' in content:
        content = re.sub(
            r'(#include\s)',
            f'{insert}\n\1',
            content,
            count=1,
        )
    else:
        content = f"{insert}\n\n{content}"

    return content


# ── 宏改写 helper ──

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
