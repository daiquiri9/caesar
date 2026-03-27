---
description: 提取当前会话上下文，对比已有 changelog，将新增内容追加到 docs/changelog.md
---

# /summary — 会话记忆持久化

将当前会话中的改动提取为结构化记录，增量更新到 `docs/changelog.md`。

## 步骤

### 1. 收集本轮改动

// turbo
运行以下命令，获取 changelog 中最近一条记录的 commit hash 之后的所有 commit：

```bash
# 找到 changelog 中最后记录的 commit hash
LAST_HASH=$(grep -oE '[0-9a-f]{7,}' docs/changelog.md | tail -1)
# 列出之后的所有 commit（最新在上）
git log ${LAST_HASH}..HEAD --oneline --no-decorate
```

如果 `LAST_HASH` 为空，则用 `git log -20 --oneline --no-decorate` 获取最近 20 条。

### 2. 阅读已有 changelog

读取 `docs/changelog.md`，理解已有记录的格式和粒度。注意：
- 每个日期一个 `## 日期 标题` 大节
- 同一主题的 commit 合并为一个子节 `### 标题 (commit_hash)`
- 用表格列出文件级改动，保持简洁
- 避免与已记录内容重复

### 3. 分析 commit 详情

对步骤 1 中的每个 commit，查看其具体改动内容：

```bash
git show <hash> --stat
git show <hash> --no-stat  # 如需了解具体改动
```

将 commits **按主题/功能分组**（不是逐 commit 罗列），提炼为：
- **背景**：为什么做这个改动
- **改动清单**：每个文件的关键变化
- **设计决策**：如果有重要的架构或设计选择，追加到 `设计决策备忘` 节

### 4. 增量写入 changelog

在 `docs/changelog.md` 的 `## 设计决策备忘` 之前插入新的日期节。格式示例：

```markdown
## YYYY-MM-DD 主题标题

**背景**：一句话背景。

### 子主题 (`commit_hash`)

- `file.py`：改动描述
- **新增** `new_file.py`：用途描述
```

遵循以下规则：
- **只写本轮新增的内容**，不重复已有条目
- **合并关联 commit**（如 fix + refactor 同一模块）
- **设计决策备忘** 节如有新的设计原则，追加编号条目
- 保持简洁，每条改动一行

### 5. 验证

// turbo
确认写入成功：

```bash
tail -30 docs/changelog.md
```
