# 功能测试 (fun) 生成指南

## 测试目标

验证接口在**正常输入和标准使用场景**下的正确行为。

## 关注点

1. **返回值正确性**: 调用成功时返回值符合文档描述
2. **基本流程**: init → use → cleanup 完整生命周期
3. **参数变体**: 合法范围内不同参数组合的行为
4. **状态一致性**: 操作前后对象状态符合预期

## 用例设计原则

- 每个测试点验证**一个具体行为**，而非多个
- 用例描述应说明 "做什么" 和 "期望什么"
- 不要测试边界/异常输入，那是 abn 的职责
- 不要假设函数内部实现，只验证公开行为

## 典型测试场景

```c
// 场景 1: 基本调用成功
cap_t cap = cap_init();
TEST_ASSERT(cap != NULL, "cap_init should return non-NULL");
cap_free(cap);

// 场景 2: 返回值检查
int ret = cap_set_flag(cap, CAP_EFFECTIVE, 1, &value, CAP_SET);
TEST_ASSERT(ret == 0, "cap_set_flag should return 0 on success");

// 场景 3: 状态验证
cap_clear(cap);
cap_flag_value_t v;
cap_get_flag(cap, CAP_CHOWN, CAP_EFFECTIVE, &v);
TEST_ASSERT(v == CAP_CLEAR, "all flags should be cleared");
```
