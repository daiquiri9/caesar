# Caesar Pipeline 流程详解

## 总览

```
┌─────────┐     ┌──────────┐     ┌──────────┐     ┌────────┐
│ Designer │ ──→ │ Auto-Fix │ ──→ │ Reviewer │ ──→ │ Runner │
│          │     │ (0 token)│     │          │     │        │
└─────────┘     └──────────┘     └──────────┘     └────────┘
     ↑                                │  fail           │  fail
     │                                ↓                 ↓
     └──────────── feedback ──────────┴─────────────────┘
```

最多循环 `max_rounds`（默认 20）轮。任一轮 Runner 全部通过 → 成功退出。

---

## 阶段 1: Designer

### 入口判断

```
feedback 存在?
  ├─ 是 → 修复模式 (_fix_test_cases)
  └─ 否 → 磁盘已有 .c 文件?
              ├─ 是 → 跳过 Designer，直接进 Reviewer
              └─ 否 → 全量生成模式 (_generate_all)
```

### 全量生成模式

逐接口 × 逐类型（fun/abn）并发生成：

```
对每个 (interface, category):
  1. _generate_text()   → 调用 LLM 生成 .md 文本设计
  2. _generate_code()   → 将 .md 内容喂给 LLM，生成 .c/.sh 代码
  3. _write_test_files() → 写入文件（文件名从 interface+category 推导，忽略 LLM 返回的 id）
```

### 修复模式

根据 feedback 的 `interface` 字段定位需要修复的用例：

```
对每个 issue:
  ├─ 有 interface → 定向重新生成该接口的用例
  └─ 无 interface → 跳过并 WARNING（不触发全量重生成）
```

### 文件命名

统一由 `test_file_prefix(interface, category)` 决定：
```
test_{sanitize(interface)}_{category}.NNN.{c|md}
例: test_uuid_clear_fun.001.c
```

---

## 阶段 2: Auto-Fix（0 token）

在 Designer 输出后、Reviewer 之前，自动修复已知的确定性问题：

- 缺少 POSIX 头文件 → 自动补 `#include`
- clang-tidy 可自动修的问题 → `--fix`

---

## 阶段 3: Reviewer

### 四阶段检查

```
阶段 1: 覆盖性（确定性，0 token）
  ├─ 每个接口是否有 fun + abn 测试文件
  ├─ .md 是否有对应 .c/.sh（missing_pair）
  └─ .md 测试点数量 vs .c @test_point 数量（design_code_mismatch）

阶段 2: 静态语法（确定性，0 token）
  ├─ C 文件: 正则检查 #include、main()、TEST_ASSERT
  ├─ Shell 文件: bash -n 语法检查 + ShellCheck
  └─ 反模式检测: 恒真断言、compare==±1、longjmp 等

阶段 3: 知识库匹配（确定性，0 token）
  └─ 历史轮次积累的已知错误模式回查

阶段 4: LLM 语义审查
  ├─ 前置条件: 阶段 1-3 无任何 issue（有则跳过，省 token）
  ├─ 每个 .c/.sh 文件独立调用 LLM（3 并发）
  ├─ 只接受 100% 确定的缺陷，禁止推测性意见
  └─ 无 severity 分级：报了就是必须修的
```

### 判定逻辑

```
issue 数量 > 0 → status = "fail" → feedback 交回 Designer
issue 数量 = 0 → status = "pass" → 进入 Runner
```

没有 severity 分级。所有报出的 issue 都是必须修复的确定性缺陷。

---

## 阶段 4: Runner

在 Docker 容器中编译并执行所有测试文件。

```
对每个测试文件:
  1. 编译 (.c → 可执行文件)
  2. 执行（超时保护）
  3. 检查退出码

结果:
  ├─ 全部通过 → PASS → 生成最终报告 → 流程结束
  ├─ 有失败    → FAIL → failures 作为 feedback 交回 Designer
  └─ 基础设施错误（镜像构建失败等）→ 抛异常终止，不重试
```

---

## 循环分支总结

```
第 N 轮
  │
  ├── Designer
  │     ├── 无 feedback + 磁盘有文件 → 跳过
  │     ├── 无 feedback + 磁盘无文件 → 全量生成
  │     ├── 有 feedback              → 按 interface 定向修复
  │     └── 异常                     → 记录错误，continue 下一轮
  │
  ├── Auto-Fix（0 token）
  │
  ├── Reviewer
  │     ├── skip_reviewer = true → 跳过（仅从 reviewed/runner_error 恢复的首轮）
  │     ├── 有 issue → feedback = issues, continue 回 Designer ←┐
  │     └── 无 issue → 进入 Runner                              │
  │                                                              │
  ├── Runner                                                     │
  │     ├── 全部通过    → 生成报告，return True                  │
  │     ├── 有失败      → feedback = failures, continue ─────────┘
  │     └── 基础设施错误 → raise（终止流程）
  │
  └── 达到 max_rounds → 生成报告（含未解决问题），return False
```

---

## 数据契约

整条管道中的 issue 数据结构统一为 `ReviewIssue`：

```python
@dataclass
class ReviewIssue:
    type: str          # "coverage_gap" | "missing_pair" | "design_code_mismatch" | "logic_error" | ...
    detail: str = ""
    file: str = ""
    interface: str = ""
    suggestion: str = ""
```

- **无 severity 字段** — 报了就是必须修的
- `_warn_dropped_fields()` 检测 LLM 返回的未知字段并 WARNING
- 契约测试 `tests/test_models.py` 验证 round-trip 完整性

## 确定性检查 vs LLM 检查

| 检查项 | 方法 | token |
|--------|------|:-----:|
| 接口覆盖率 | 文件名匹配 | 0 |
| .md↔.c 配对 | 文件存在性 | 0 |
| .md↔.c 测试点一致 | `@test_point` 计数 | 0 |
| 语法正确性 | 正则 + bash -n + ShellCheck | 0 |
| 反模式 | 正则匹配 | 0 |
| 知识库回查 | 字符串匹配 | 0 |
| 头文件补全 | Auto-Fix | 0 |
| 逻辑正确性 | LLM（仅在 1-3 无 issue 时触发） | ✓ |
