# 可靠性/异常测试 (abn) 生成指南

## 测试目标

验证接口在**异常输入、边界条件、资源耗尽**等非正常场景下的鲁棒性。

## 关注点

1. **NULL 参数处理**: 传入 NULL 是否安全（不崩溃或有明确错误码）
2. **无效参数**: 超出范围的枚举值、负数长度、空字符串
3. **资源耗尽**: 分配失败、文件描述符耗尽
4. **重复操作**: double-free、重复初始化、重复关闭
5. **顺序错误**: 未初始化就使用、释放后使用

## 用例设计原则

- 每个测试点只测**一种异常输入**，保持简单
- 必须在测试描述中说明**为什么该输入是异常的**
- 如果输入可能导致 SIGSEGV（如 NULL 参数），**必须用 fork() 隔离**
- 不要把合法参数变体当成异常输入
- 验证应检查错误码、返回值、或信号，而非仅检查"不崩溃"

## 关键规则: NULL 参数 SIGSEGV 隔离

大多数 C 库函数对 NULL 参数**不做检查**，直接解引用会 SIGSEGV。
测试 NULL 参数必须用 fork() 隔离:

```c
// ✅ 正确: fork 隔离 SIGSEGV
pid_t pid = fork();
if (pid < 0) { TEST_ASSERT(0, "fork failed"); return TEST_END(); }
if (pid == 0) {
    cap_free(NULL);  // 可能 SIGSEGV
    _exit(0);        // 用 _exit 不是 exit
}
int status;
if (waitpid(pid, &status, 0) < 0) { TEST_ASSERT(0, "waitpid failed"); return TEST_END(); }
// 要么正常退出（API 安全处理了 NULL），要么被信号终止
TEST_ASSERT(WIFEXITED(status) || WIFSIGNALED(status), "child should exit or be signaled");
```

## 典型测试场景

```c
// 场景 1: NULL 参数 (fork 隔离)
// → 见上面的 fork 模式

// 场景 2: 无效枚举值
int ret = cap_set_flag(cap, 99, 1, &value, CAP_SET);  // 99 不是合法 flag set
TEST_ASSERT(ret == -1, "invalid flag set should return -1");

// 场景 3: double-free
cap_t cap = cap_init();
cap_free(cap);
// cap_free(cap);  // double-free 是 UB，可以用 fork 测

// 场景 4: 空能力集操作
cap_t empty = cap_init();
cap_flag_value_t v;
int ret = cap_get_flag(empty, CAP_CHOWN, CAP_EFFECTIVE, &v);
TEST_ASSERT(ret == 0, "get_flag on empty set should succeed");
TEST_ASSERT(v == CAP_CLEAR, "empty set flag should be CLEAR");
cap_free(empty);
```
