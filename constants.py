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
TIMEOUT_LLM_REQUEST = 300       # LLM API 请求超时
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

# 源码遍历时排除的通用目录（read_project / extract_interfaces_structural 共用）
SOURCE_EXCLUDE_DIRS = {".git", ".github", ".circleci", "build", "vendor", "po", ".deps"}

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

# C 头文件 → 系统包映射（用于自动依赖推断）
HEADER_PKG_MAP = {
    "pthread.h": "glibc-devel",
    "sys/mman.h": "glibc-devel",
    "pam_appl.h": "pam-devel",
    "openssl/": "openssl-devel",
    "curl/": "libcurl-devel",
    "numa.h": "numactl-devel",
}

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
