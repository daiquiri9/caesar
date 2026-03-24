# ctest-gen 优化记录

本文档记录了对 ctest-gen 项目的所有优化改动，作为持久化记忆供后续参考。

---

## 2026-03-24 第一轮优化（commit a453bd0）

**背景**：Designer prompt 中有 obmm 项目专属的资源泄漏规则，不适用于其他项目。

- `prompts/designer.md`：资源泄漏规则改为通用模式（malloc↔free, open↔close 等）

---

## 2026-03-24 第二轮优化（commit 7763010）

**背景**：全项目代码审查，发现 3 个 bug + 4 个优化项。

| 文件 | 改动 |
|------|------|
| `reviewer.py:L112` | 覆盖性检查代码删除 `sec` 残留 |
| `designer.py` fix prompt | "自定义 TEST_ASSERT 宏" → 引用共享库 `lib_test.h` |
| `designer.py` inline_review | 同上 |
| `reviewer.py` | 覆盖性检查从 LLM 改为纯 Python 文件名匹配 |
| `main.py` | 日志改用 `RotatingFileHandler`（10MB × 5 备份） |
| `llm_client.py` | `chat()` 返回类型修正为 `tuple[str, bool]` |
| `designer.py` | 通用问题定向生成缺失用例（不再全量重生成） |

---

## 2026-03-24 第三轮优化（commit 4d1b71d）

**背景**：以 Python 专家视角做第二遍审查，覆盖所有 9 个 Python 文件。

| 文件 | 改动 |
|------|------|
| `report.py` | 删除 `sec_count`/`has_sec`/sec 报告行（5 处残留） |
| `report.py` | 覆盖率从全局判断改为按接口名匹配（修复假覆盖 bug） |
| `source_reader.py` | bare except 加 `log.warning` |
| `runner.py` | 依赖分析从死代码改为 header→package 映射 |
| `docker_manager.py` | 扩展 Dockerfile 改用 `tempfile`（不泄漏到项目目录） |
| `designer.py`/`reviewer.py` | `import re` 移到文件顶部 |
| `analyzer.py` | LLM 调用加 try-except 防止崩溃 |

---

## 2026-03-24 文档更新（commit 6b057fa）

- 删除过期的 `task.md`、`implementation_plan.md`、`walkthrough.md`
- 新建 `docs/README.md`（架构、目录结构、快速开始、核心流程）

---

## 设计决策备忘

1. **sec 类别已完全删除**：只保留 fun（功能）和 abn（异常）两类测试
2. **共享库强制**：C 用 `../lib/lib_test.h`，Shell 用 `../lib/lib_test.sh`，禁止自定义宏/函数
3. **Designer 并发**：`config.yaml` 的 `concurrency` 控制，默认 2（匹配 API 限制）
4. **Reviewer 三阶段**：覆盖性（Python）→ 静态语法（bash -n + 规则）→ 代码逻辑（LLM）
5. **防截断策略**：每文件 ≤ 5 测试点 ≤ 150 行，先写 main()
6. **`_inline_review` 保留**：Designer 生成后立即自检，减少 Reviewer 退回次数
7. **LLM API**：已从 bigmodel.cn 切换到 `coding.dashscope.aliyuncs.com`
