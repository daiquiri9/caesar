---
description: 代码改动后自动审查 + 补测试的闸门流程
---

# Commit 前闸门流程

**每次代码改动后、commit 前，必须执行以下步骤。这不是建议，是闸门。**

// turbo-all

## 步骤

1. **运行审查脚本**，获取客观的覆盖 gap 报告：

```bash
bash scripts/review_test.sh
```

2. **分析脚本输出**：
   - `PASS` → 直接进入步骤 5
   - `MISSING_TEST_FILE` → 转步骤 3
   - `UNTESTED_FUNC` → 转步骤 4
   - 测试失败 → 先修 bug 再重跑

3. **补充缺失的测试文件**：
   - 为每个报告的 `MISSING_TEST_FILE` 创建 `tests/test_<module>.py`
   - 至少覆盖改动涉及的公共函数
   - 优先写集成测试（跨模块调用链），其次单元测试

4. **补充未引用函数的测试**：
   - 为每个 `UNTESTED_FUNC` 添加对应测试
   - 测试应验证函数的核心行为，**不要写恒真断言**
   - 如果函数是内部方法（`_xxx`），可在集成测试中间接覆盖

5. **重跑审查脚本，确认 PASS**：

```bash
bash scripts/review_test.sh
```

6. **全部 PASS 后才执行 commit**。

## 注意事项

- 脚本输出是**客观数据**，不可用"我已人工检查"绕过
- 新增的测试必须实际跑通（pytest 绿灯）
- 集成测试放 `tests/test_integration.py`，单元测试放 `tests/test_<module>.py`
