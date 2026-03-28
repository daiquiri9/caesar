# Bug 模式库

从 git fix commit 中提取的可复用 bug 模式。由 `/learn` workflow 维护。

---

### BP-001: 信任 LLM 输出的标识符
- **根因**：LLM 返回的 id/文件名/路径被代码直接使用
- **案例**：`3e3614d` LLM 修复时在文件名前加了 `libuuid_` 前缀，导致命名不一致
- **防范**：标识符由代码从输入数据推导（如 interface+category），忽略 LLM 返回值
- **检视项**：2i

### BP-002: from_dict 静默丢弃字段
- **根因**：dataclass 新增字段但 from_dict 未同步更新
- **案例**：`1247788` ReviewIssue 缺少 interface/suggestion 字段导致数据管道断裂
- **防范**：`_warn_dropped_fields()` 检测未知字段 + 契约测试覆盖所有 dataclass
- **检视项**：2a, 2h

### BP-003: 推测性 LLM 意见导致死循环
- **根因**：LLM 审查返回"可能会"、"在某些平台上"等无法验证的建议
- **案例**：`3513d50` medium 级别建议每轮换角度报，Designer 改不完
- **防范**：prompt 明确禁止推测性措辞，所有 issue 必须是 100% 确定的缺陷
- **检视项**：2k

### BP-004: grep 搜索遗漏文件类型
- **根因**：全局删除/重命名时只 grep 了 .py，遗漏了 .md/.yaml/.json 等
- **案例**：`9476c75` 删 severity 时 reviewer_text.md 中残留引用
- **防范**：全局变更不限 `--include`，搜所有文本文件
- **检视项**：2l

### BP-005: 危险的全量 fallback
- **根因**：定向修复失败时 fallback 为全量重生成，影响范围不可控
- **案例**：`1247788` coverage_gap 无 interface 字段触发全量重生成 42 个任务
- **防范**：fallback 应为跳过+WARNING，不应扩大影响范围
- **检视项**：2j

### BP-006: LLM 生成代码格式随机
- **根因**：prompt 约束不够精确，LLM 对同一结构生成多种风格
- **案例**：`3b4d11b` 测试函数有 4 种写法（static void/void/内联 main），3 个文件 0 测试点
- **防范**：prompt 用正例+反例固定格式，Reviewer 用确定性检查强制验证
- **检视项**：2i
