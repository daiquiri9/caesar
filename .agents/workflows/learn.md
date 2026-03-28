---
description: 从 git log 提取 bug 模式，更新 bug_patterns.md，必要时建议更新 /review
---

# /learn — Bug 模式提取

从近期 fix/bug commit 中提取可复用的 bug 模式，维护到 `docs/bug_patterns.md`。

## 原则

- `docs/bug_patterns.md` 是**动态增长**的模式库，记录具体 bug
- `.agents/workflows/review.md` 是**稳定精简**的 checklist，只保留通用原则（≤ 20 项）
- 只有当一个 bug 模式**反复出现（≥ 2 次）且代表通用风险**时，才建议提升到 `/review`
- 避免 `/review` 膨胀：如果某条新原则可以归入已有检视项，就补到已有项的子项里，不新增顶层项

## 步骤

### 1. 收集近期 fix commit

// turbo
```bash
# 最近 30 天的 fix/bug commit
git log --since="30 days ago" --oneline --no-decorate --grep="fix" --grep="bug" --all-match
# 如果上面结果少，放宽条件
git log --since="30 days ago" --oneline --no-decorate --grep="fix"
```

### 2. 分析每个 fix commit

对每个 commit：
```bash
git show <hash> --format="%s%n%b" --no-stat
```

提取三要素：
- **根因**：为什么会出这个 bug（如"信任 LLM 输出的标识符"）
- **表现**：用户看到了什么（如"文件名不一致导致覆盖率下降"）
- **防范**：怎么避免再犯（如"代码推导标识符，忽略 LLM 返回值"）

### 3. 对比已有模式

读取 `docs/bug_patterns.md`，检查是否已记录。去重规则：
- 根因相同 → 合并（追加新的表现案例）
- 根因不同但表现相似 → 分开记录

### 4. 更新 bug_patterns.md

追加新模式到 `docs/bug_patterns.md`，格式：

```markdown
### BP-NNN: 模式名称
- **根因**：一句话
- **案例**：`commit_hash` 具体描述
- **防范**：应该怎么做
- **检视项**：对应 /review 的 2x 编号（如有）
```

### 5. 评估是否需要更新 /review

**只在以下条件都满足时**才建议新增 /review 检视项：
1. 同一根因的 bug 出现 ≥ 2 次（不同 commit）
2. 现有 15 个检视项都无法覆盖
3. 可以抽象为通用原则（不是项目特定的）

如果建议新增，优先考虑：
- 能否作为已有检视项的**子项**（不增加顶层数量）
- 能否替换/合并一个不再相关的旧检视项

向用户报告分析结果和建议，**不自动修改 /review**。
