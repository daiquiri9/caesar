"""全局常量定义

集中管理测试类型、测试库路径、文件命名等项目级常量，避免硬编码散落。
新增测试类型或修改命名规则只需改此文件。
"""

import logging
import os
import re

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
    "zlib-devel",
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
PHASE_DESIGNER_ERROR = "designer_error"
PHASE_REVIEW_FAILED = "review_failed"
PHASE_REVIEWED = "reviewed"
PHASE_RUNNER_ERROR = "runner_error"
PHASE_RUNNER_FAILED = "runner_failed"
PHASE_COMPLETED = "completed"
PHASE_MAX_ROUNDS = "max_rounds_reached"


# ============================================================
# 公共工具函数
# ============================================================
def render_template(template: str, **kwargs: str) -> str:
    """渲染 {{KEY}} 占位符模板，并检测残留未替换的占位符。

    用于 prompt 注入，代替手工多次 .replace()。
    残留占位符会发出 WARNING 日志（可能是拼写错误或遗漏参数）。

    例:
        render_template("Hello {{NAME}}", NAME="World") → "Hello World"
    """
    result = template
    for key, value in kwargs.items():
        result = result.replace(f"{{{{{key}}}}}", str(value))
    leftover = re.findall(r'\{\{(\w+)\}\}', result)
    if leftover:
        logger.warning(f"[Prompt] 未替换的占位符: {leftover}")
    return result


def sanitize_name(name: str) -> str:
    """将接口名转换为合法的文件名片段

    例: "cap_set_flag" -> "cap_set_flag"
         "/dev/obmm"   -> "dev_obmm"
    """
    s = re.sub(r'[^a-zA-Z0-9_]', '_', name)
    s = re.sub(r'_+', '_', s).strip('_').lower()
    return s or "unknown"


def test_file_prefix(safe_name: str, category: str) -> str:
    """生成测试文件名前缀

    例: test_file_prefix("cap_init", "fun") -> "test_cap_init_fun"
    """
    return f"test_{safe_name}_{category}"


def extract_interface_from_filename(filename: str) -> str:
    """从测试文件名提取目标接口名

    test_cap_set_flag_fun.001.c → cap_set_flag
    test_cap_init_abn.001.sh → cap_init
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
