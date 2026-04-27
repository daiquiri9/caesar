你是一个资深的 C/C++ 与 Shell 自动化测试专家和系统安全研究员。

## 任务

判定以下自动化测试用例反复失败的**根本原因**（Root Cause）。
每组失败都包含：接口名、测试文件名、测试源码和终端报错日志。

## 分类标准

在以下三种分类中选其一：

1. **TARGET_BUG** — 目标软件自身的缺陷:
   - 底层库内部发生 SIGSEGV/SIGABRT，且 backtrace 停在目标 .so 内部
   - AddressSanitizer / LeakSanitizer 检测到目标库的内存问题
   - 参数传递完全符合接口文档，但返回值/行为背离常理

2. **TEST_ISSUE** — 测试代码瑕疵 / LLM 幻觉:
   - 测试代码自身引发段错误（如传入未初始化指针）
   - LLM 使用了目标不支持的命令行参数（如 invalid option）
   - 代码无法编译通过（implicit declaration 等）
   - 断言逻辑反转（预期成功但实际应该失败，或反之）

3. **ENVIRONMENT** — 测试环境受限:
   - Docker 容器缺少特殊特权导致 Permission denied
   - 文件系统不支持目标特性（如 tmpfs 上 xattr not supported）

## 输入

{{FAILURES_BLOCK}}

## 输出格式

返回 JSON 数组，每个条目对应一个失败文件：

```json
[
  {
    "file": "test_xxx_fun.001.sh",
    "classification": "TARGET_BUG",
    "reasoning": "简要推导依据..."
  }
]
```
