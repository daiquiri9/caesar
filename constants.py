"""全局常量定义

集中管理测试类型等项目级常量，避免硬编码散落。
"""

# 测试用例类型: key=类型标识, value=中文描述
TEST_CATEGORIES = {
    "fun": "功能测试",
    "abn": "可靠性/异常测试",
}

# 类型标识列表（保持稳定顺序）
TEST_CATEGORY_KEYS = list(TEST_CATEGORIES.keys())
