"""全局常量定义

集中管理测试类型、测试库路径、文件命名等项目级常量，避免硬编码散落。
新增测试类型或修改命名规则只需改此文件。
"""

import re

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
