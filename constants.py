"""全局常量定义

集中管理测试类型、测试库路径、文件命名等项目级常量，避免硬编码散落。
新增测试类型或修改命名规则只需改此文件。
"""

import json
import logging
import os
import re
from typing import Protocol, runtime_checkable

logger = logging.getLogger(__name__)

# ============================================================
# 测试用例类型
# ============================================================
TEST_CATEGORIES = {
    "fun": "功能测试",
    "abn": "可靠性/异常测试",
}
TEST_CATEGORY_KEYS = list(TEST_CATEGORIES.keys())

# 当前生效的用例类型（阶段一: 仅功能测试；后期加入覆盖率导向的 abn）
ACTIVE_CATEGORIES = ["fun"]

# 接口类型
INTERFACE_TYPE_API = "api"
INTERFACE_TYPE_CLI = "cli"

# 分组类型
GROUP_TYPE_CLI_OPTIONS = "cli_options"
GROUP_TYPE_API_LIFECYCLE = "api_lifecycle"
GROUP_TYPE_INTEGRATION = "integration"

# 容器内 C 测试崩溃诊断环境变量
# LIBC_FATAL_STDERR_=1: glibc 自检错误(double-free/stack-smash)输出到 stderr
# 纯 SIGSEGV 由 lib_test.h 中的 signal handler 捕获并打印 backtrace
# ASAN_OPTIONS: halt_on_error=0 让测试跑完全部断言, detect_leaks=0 关闭误报
ASAN_FLAGS = "-fsanitize=address -fno-omit-frame-pointer"
ASAN_OPTIONS = "halt_on_error=0:detect_leaks=0:print_stacktrace=1:symbolize=1"
CRASH_DIAG_ENV = f"LIBC_FATAL_STDERR_=1 ASAN_OPTIONS={ASAN_OPTIONS}"

# 编译时启用 -rdynamic，让 backtrace_symbols 能解析函数名
# -fsanitize=address: Clang 默认静态链接 ASan runtime
CRASH_DIAG_CFLAGS = f"-rdynamic {ASAN_FLAGS}"

# 覆盖率仪测编译 flags（Clang 专属）
COVERAGE_FLAGS = "-fprofile-instr-generate -fcoverage-mapping"

# 项目自带测试的目录名（用于 scan_existing_test_coverage）
EXISTING_TEST_DIRS = {"tests", "test", "testing", "t"}

# 系统头文件子目录前缀（不是库名，无法从路径推导 -l 参数）
# 用于 _derive_link_flags 跳过、_analyze_dependencies 过滤
SYS_HEADER_DIRS = {"sys", "linux", "net", "arpa", "bits", "asm", "scsi", "uapi"}

# ============================================================
# 测试库
# ============================================================
TEST_LIB_FILES = ("lib_test.h", "lib_test.sh")
TEST_LIB_C_INCLUDE = '#include "../lib/lib_test.h"'
TEST_LIB_SH_SOURCE = 'source "$(dirname "$0")/../lib/lib_test.sh"'

# ============================================================
# 禁用的外部测试框架
# ============================================================
FORBIDDEN_TEST_FRAMEWORKS = [
    "CUnit", "check.h", "cmocka.h", "criterion",
    "unity.h", "greatest.h", "munit.h",
]

# ============================================================
# 超时配置（秒）
# ============================================================
TIMEOUT_LLM_CONNECT = 30        # LLM API 连接超时（防代理层挂死）
TIMEOUT_LLM_READ = 300          # LLM API 读取超时
LLM_FALLBACK_TIMEOUT_THRESHOLD = 3  # 连续超时 N 次后切换备选 API
LLM_FALLBACK_RECOVERY_SECONDS = 300  # 降级后 N 秒尝试回探主端点
TIMEOUT_DOCKER_INSPECT = 10     # docker image inspect
TIMEOUT_DOCKER_BUILD = 600      # docker build
TIMEOUT_DOCKER_CLEANUP = 30     # docker rmi 清理
TIMEOUT_SHELL_SYNTAX = 10       # bash -n 语法检查
TIMEOUT_SHELLCHECK = 15         # shellcheck 静态分析
TIMEOUT_TEST_EXEC = 120         # 单个测试用例执行超时

# ============================================================
# LLM 源码发送限制
# ============================================================
LLM_MAX_SOURCE_FILES = 30       # 发给 LLM 的源码文件数量上限
LLM_MAX_TOTAL_CHARS = 120000    # 发给 LLM 的源码总字符上限

# ============================================================
# 并发配置
# ============================================================
DEFAULT_CONCURRENCY = 1         # Designer 默认并发线程数

# ============================================================
# 源码解析配置
# ============================================================
SOURCE_EXTENSIONS = {".c", ".h"}
BUILD_FILES = {"Makefile", "Makefile.in", "CMakeLists.txt", "configure.ac", "meson.build"}

# tree-sitter 提取时排除的非库目录（不含公开 API）
NON_LIB_DIRS = {"tests", "test", "progs", "contrib", "examples", "kdebug", "doc", "docs"}

# 源码遍历时排除的通用目录（read_project / extract_interfaces_structural / context_builder 共用）
SOURCE_EXCLUDE_DIRS = {
    ".git", ".github", ".circleci", "build", "vendor", "po", ".deps",
    "test", "tests", "man", "doc", "docs",
}

# 编译时排除的目录/文件模式（docker_manager 用, 匹配路径段而非子串）
TEST_DIR_EXCLUDE_PATTERNS = ("_test",)
# 公共测试库目录名（精确匹配路径段）
TEST_LIB_DIR_NAME = "lib"
TEST_FILE_PREFIX = "test_"

# ============================================================
# Docker 基础镜像配置
# ============================================================
DOCKER_BASE_PACKAGES = frozenset({
    "clang", "llvm", "make", "cmake", "autoconf", "automake",
    "libtool", "bison", "flex", "pkg-config", "openssl-devel",
    "zlib-devel", "util-linux",
})

# 项目源码头文件可能用 EXPORT 等构建系统宏（用于 .so 可见性），
# 独立编译测试用例时需定义为空
BUILD_SYSTEM_MACRO_OVERRIDES = "-DEXPORT="

# glibc-devel / POSIX 基础头文件（不需要额外 yum install 的）
# 非此集合的 #include <xxx.h> 会通过 yum install '*/xxx.h' 自动解析依赖
STANDARD_C_HEADERS = frozenset({
    # C 标准库
    "assert.h", "complex.h", "ctype.h", "errno.h", "fenv.h", "float.h",
    "inttypes.h", "iso646.h", "limits.h", "locale.h", "math.h", "setjmp.h",
    "signal.h", "stdalign.h", "stdarg.h", "stdatomic.h", "stdbool.h",
    "stddef.h", "stdint.h", "stdio.h", "stdlib.h", "stdnoreturn.h",
    "string.h", "tgmath.h", "threads.h", "time.h", "uchar.h", "wchar.h",
    "wctype.h",
    # POSIX / Linux 常用（glibc-devel 提供）
    "unistd.h", "fcntl.h", "dirent.h", "dlfcn.h", "fnmatch.h", "glob.h",
    "grp.h", "netdb.h", "poll.h", "pthread.h", "pwd.h", "regex.h",
    "sched.h", "semaphore.h", "strings.h", "syslog.h", "termios.h",
    "arpa/inet.h", "net/if.h", "netinet/in.h", "netinet/tcp.h",
    "sys/epoll.h", "sys/ioctl.h", "sys/mman.h", "sys/mount.h",
    "sys/prctl.h", "sys/resource.h", "sys/select.h", "sys/sendfile.h",
    "sys/socket.h", "sys/stat.h", "sys/statvfs.h", "sys/time.h",
    "sys/types.h", "sys/uio.h", "sys/un.h", "sys/utsname.h",
    "sys/wait.h", "sys/xattr.h",
})

# ============================================================
# Orchestrator 阶段标识（状态机）
# ============================================================
PHASE_RUNNER_ERROR = "runner_error"
PHASE_RUNNER_FAILED = "runner_failed"
PHASE_COMPLETED = "completed"
MAX_FIX_ROUNDS = 5   # 每个生成单元（分组/接口）的 run-fix 循环上限

# ============================================================
# 公共工具函数
# ============================================================
def render_template(template: str, **kwargs: str) -> str:
    """渲染 {{KEY}} 占位符模板，并检测残留未替换的占位符。

    用于 prompt 注入，代替手工多次 .replace()。
    残留占位符抛 ValueError（拼写错误或遗漏参数，开发期尽早暴露）。

    例:
        render_template("Hello {{NAME}}", NAME="World") → "Hello World"
    """
    result = template
    for key, value in kwargs.items():
        result = result.replace(f"{{{{{key}}}}}", str(value))
    leftover = re.findall(r'\{\{(\w+)\}\}', result)
    if leftover:
        raise ValueError(f"[Prompt] render_template: 未替换的占位符 {leftover}")
    return result


def sanitize_name(name: str) -> str:
    """将接口名转换为合法的文件名片段

    例: "cap_set_flag" -> "cap_set_flag"
         "/dev/obmm"   -> "dev_obmm"
    """
    s = re.sub(r'[^a-zA-Z0-9_]', '_', name)
    s = re.sub(r'_+', '_', s).strip('_').lower()
    return s or "unknown"


def make_test_prefix(safe_name: str, category: str, iface_type: str = "") -> str:
    """生成测试文件名前缀

    iface_type == "cli" → test_cli_{safe_name}_{category}
    其他              → test_api_{safe_name}_{category}

    例: make_test_prefix("cap_init", "fun")        -> "test_api_cap_init_fun"
        make_test_prefix("attr", "fun", "cli")     -> "test_cli_attr_fun"
    """
    kind = "cli" if iface_type == INTERFACE_TYPE_CLI else "api"
    return f"test_{kind}_{safe_name}_{category}"


def extract_interface_from_filename(filename: str) -> str:
    """从测试文件名提取目标接口名

    test_api_cap_set_flag_fun.001.c → cap_set_flag
    test_cli_attr_fun.001.sh        → attr
    test_cap_init_abn.001.sh        → cap_init  (兼容旧格式)
    """
    base = filename
    # 去扩展名
    for ext in (".c", ".sh", ".md"):
        if base.endswith(ext):
            base = base[:-len(ext)]
    # 去编号 .001
    base = re.sub(r'\.\d+$', '', base)
    # 去类型后缀 _fun / _abn
    for cat in TEST_CATEGORY_KEYS:
        if base.endswith(f"_{cat}"):
            base = base[:-len(cat) - 1]
            break
    # 去 test_ 前缀
    if base.startswith("test_"):
        base = base[5:]
    # 去 api_ / cli_ 类型层（新格式）
    if base.startswith("api_") or base.startswith("cli_"):
        base = base[4:]
    return base


def extract_category_from_filename(filename: str) -> str:
    """从测试文件名提取 category

    test_cap_init_fun.001.c → fun
    """
    for cat in TEST_CATEGORY_KEYS:
        if f"_{cat}." in filename or filename.endswith(f"_{cat}"):
            return cat
    return ""


# ============================================================
# Skill 加载器
# ============================================================
_SKILLS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "skills")


def load_skill_guide(category: str) -> str:
    """加载测试类型的 Skill 指南

    从 skills/{category}/guide.md 读取类型专属的生成指导。
    若文件不存在，返回空字符串（向后兼容）。
    """
    guide_path = os.path.join(_SKILLS_DIR, category, "guide.md")
    try:
        with open(guide_path, encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return ""
    except Exception as e:
        logger.warning(f"加载 skill guide 失败 ({category}): {e}")
        return ""


# ============================================================
# LLM 审查 issue type 白名单
# ============================================================
# Reviewer 只接受这些 type 触发修复，其他（suggestion/improvement/style）被过滤
LLM_ISSUE_TYPE_WHITELIST = frozenset({
    # 逻辑错误
    "logic_error",
    "assertion_logic",
    # 安全/崩溃
    "safety_issue",
    "null_crash",
    # 资源泄漏
    "resource_leak",
    # 结构重复
    "duplicate_test",
    # 框架误用
    "framework_misuse",
    # 目标 API 缺失
    "target_api_missing",
    # 覆盖性
    "coverage_gap",
    "missing_pair",
    "design_code_mismatch",
    # 语法
    "syntax_error",
    "compile_error",
    "missing_main",
    # 断言
    "no_assertion",
    # 反模式（不可自动修复）
    "structure_violation",
    # 知识库匹配
    "knowledge_null_crash",
    "knowledge_framework_misuse",
    "knowledge_assertion_logic",
    "knowledge_compile_error",
    # shellcheck
    "shellcheck",
    "missing_shared_lib",
})


# ============================================================
# LLM 后端常量
# ============================================================
LLM_MAX_RETRIES = 3
LLM_RETRY_WAIT_SECONDS = 30  # 恒定等待


# ============================================================
# LLM 后端 Protocol（接口约束）
# ============================================================


@runtime_checkable
class LLMBackend(Protocol):
    """所有 LLM 客户端必须实现的接口"""

    def chat(
        self,
        messages: list[dict],
        temperature: float | None = None,
        max_tokens: int | None = None,
        expect_json: bool = False,
    ) -> tuple[str, bool]: ...

    def chat_json(self, messages: list[dict], **kwargs) -> dict: ...


# ============================================================
# 共用 JSON 提取（所有 LLM 客户端共享）
# ============================================================


def extract_json_from_response(text: str) -> dict:
    """从 LLM 回复中提取 JSON（兼容 markdown code block、截断修复）。

    提取顺序: 直接解析 → {…} → […] → 截断修复。
    所有 LLM 客户端的 chat_json() 应统一调用本函数。
    """
    text = text.strip()

    # 去除 markdown code block
    if text.startswith("```"):
        lines = text.split("\n")
        lines = [ln for ln in lines if not ln.strip().startswith("```")]
        text = "\n".join(lines)

    # 1. 直接解析
    try:
        return _sanitize_json_result(json.loads(text))
    except json.JSONDecodeError:
        pass

    # 2. 提取 {...}
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            return _sanitize_json_result(json.loads(text[start:end + 1]))
        except json.JSONDecodeError:
            pass

    # 3. 提取 [...]
    start = text.find("[")
    end = text.rfind("]")
    if start != -1 and end > start:
        try:
            return _sanitize_json_result({"items": json.loads(text[start:end + 1])})
        except json.JSONDecodeError:
            pass

    # 4. 截断修复
    repaired = _repair_truncated_json(text)
    repaired = re.sub(r',\s*\{[^}]*$', '', repaired)
    repaired = _repair_truncated_json(repaired)
    try:
        result = json.loads(repaired)
        logger.info("截断 JSON 修复成功")
        if isinstance(result, dict):
            result["_truncated"] = True
        return _sanitize_json_result(result)
    except json.JSONDecodeError:
        pass

    raise ValueError(f"无法从 LLM 回复中解析 JSON:\n{text[:500]}")


def _repair_truncated_json(text: str) -> str:
    """尝试修复被截断的 JSON（关闭未闭合的括号）"""
    stack: list[str] = []
    in_string = False
    escape_next = False

    for ch in text:
        if escape_next:
            escape_next = False
            continue
        if ch == '\\':
            escape_next = True
            continue
        if ch == '"' and not escape_next:
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch in ('{', '['):
            stack.append(ch)
        elif (ch == '}' and stack and stack[-1] == '{') or \
             (ch == ']' and stack and stack[-1] == '['):
            stack.pop()

    repair = text.rstrip()
    if in_string:
        repair += '"'
    while stack:
        bracket = stack.pop()
        repair += '}' if bracket == '{' else ']'
    return repair


def _sanitize_json_result(data) -> dict:
    """展平 LLM 返回 JSON 中的嵌套 list，过滤非 dict 元素。

    LLM 偶尔返回 {"issues": [[{...}, {...}]]} 而非 {"issues": [{...}, {...}]}，
    此方法在源头统一清洗。
    """
    if not isinstance(data, dict):
        return data
    for key, value in data.items():
        if not isinstance(value, list) or not value:
            continue
        has_complex = any(isinstance(x, (dict, list)) for x in value)
        if not has_complex:
            continue
        flat: list[dict] = []
        for item in value:
            if isinstance(item, dict):
                flat.append(item)
            elif isinstance(item, list):
                flat.extend(x for x in item if isinstance(x, dict))
        if len(flat) != len(value):
            logger.warning(
                f"LLM 返回字段 '{key}' 含畸形数据，已清洗: {len(value)} → {len(flat)}"
            )
        data[key] = flat
    return data


def llm_retry(call_fn, *, label: str, max_retries: int = LLM_MAX_RETRIES,
              wait: int = LLM_RETRY_WAIT_SECONDS):
    """通用 LLM 重试循环。

    Args:
        call_fn: 无参 callable，返回结果或抛异常
        label: 日志标识（如 "ClaudeCLI"）
        max_retries: 最大重试次数
        wait: 每次失败后等待秒数（恒定）

    Returns:
        call_fn 的返回值
    """
    import time as _time

    last_error: Exception | None = None
    for attempt in range(1, max_retries + 1):
        try:
            return call_fn()
        except Exception as e:
            last_error = e
            logger.warning(f"[{label}] 失败 ({attempt}/{max_retries}): {e}")
            if attempt < max_retries:
                _time.sleep(wait)

    raise RuntimeError(
        f"[{label}] 在 {max_retries} 次重试后仍然失败: {last_error}"
    )

