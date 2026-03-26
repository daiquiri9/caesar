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

## 2026-03-25 基础设施与重构

**背景**：大规模重构 — 常量集中、数据契约、防御编程。

### 常量集中化 (`0335781` → `5b81b81`)

- `constants.py`：从各文件提取 fun/abn 硬编码、超时、框架黑名单、源码扩展名、Docker 配置等 → 集中管理
- 影响文件：`designer.py` / `reviewer.py` / `runner.py` / `docker_manager.py` / `report.py` / `orchestrator.py`
- 状态机 phase 字面量 → `PHASE_*` 常量

### 数据契约 (`2757941` → `0e5446c`)

- `models.py`：新增 `ReviewReport` / `ReviewIssue` / `RunReport` / `TestResult` / `InterfaceCatalog`
- `reviewer.py` / `runner.py` / `analyzer.py` 采用数据契约

### 源码解析改进 (`e8c0989` → `378a874`)

- tree-sitter 从源头过滤 static 函数，增加 `is_static` 字段
- 公开 API 提取仅保留 `.h` 头文件声明的函数
- 移除 `analyzer.py` 中冗余的 static 过滤（信任上游）

### 基础设施 (`3306ce7` → `04cfc51`)

- Docker 镜像名修正 + 跳过已有镜像构建
- 项目依赖改为容器运行时安装
- 自动发现项目头文件目录 → 编译 `-I` 参数
- 编译时包含被测源码 + LLVM 覆盖率插桩
- 状态恢复逻辑修复（`infra_error` 过滤、`reviewed` 跳过 Reviewer）

### 防御编程 (`9fbc7b9` → `379e1e1`)

- LLM 返回畸形 JSON 源头清洗 (`_sanitize_json_result`)
- `_save_state` 原子写入（tmp + `os.replace`）
- reviewer / designer / orchestrator 多层 `isinstance` 过滤

### Prompt 与检查规则 (`9ae8082` → `edda715`)

- Designer prompt: API 使用限制 + abn 准确性规则
- Reviewer: 新增 4 条反模式规则 (7h-7k)、`TEST_ASSERT_EQ` 静态检查
- 提取 `BaseAgent` 抽象基类，消除 3 处重复

---

## 2026-03-26 Harness Engineering 优化

**背景**：参考 OpenAI [Harness Engineering](https://openai.com/index/harness-engineering/) 方法论，从 3 个维度增强 pipeline 的确定性和可扩展性。

### P0: 精准上下文注入 (`4625337`)

- **新增** `utils/context_builder.py`：为每个目标接口构建精准 Context Package
  - Layer 1（调用示例）：从项目源码 grep 目标函数调用，提取 ±12 行上下文，最多 3 个
  - Layer 2（类型追溯）：从签名提取自定义参数类型 → 在符号表中找构造器/析构器
- **改动** `source_reader.py`：保留 `all_functions` 字段（含 .c 实现）
- **改动** `orchestrator.py`：透传 structural 分析数据
- **改动** `designer.py`：注入精准上下文到 prompt

### P1: 确定性后置验证器 (`85f7700`)

- **目标 API 调用检查**：从文件名推断接口名 → 正则验证代码中是否调用了该函数
- **断言充分性检查**：C 文件计数 `TEST_ASSERT`，Shell 文件计数 `assert_*`
- **新增** `_extract_interface_from_filename()` 辅助方法
- 适用于 `.c` + `.sh`，0 token 消耗

### P2: Skill 化封装 (`6baec83`)

- **新增** `skills/fun/guide.md`：功能测试生成指南（返回值、状态验证、参数变体）
- **新增** `skills/abn/guide.md`：异常测试生成指南（NULL/fork隔离、无效参数、重复操作）
- **新增** `constants.py` `load_skill_guide()`：按类型动态加载
- **改动** `designer.py`：注入类型专属指南到 prompt
- **扩展方式**：新增测试类型只需 `skills/{type}/guide.md` + `constants.py` 一行

### Lint 工具链 (`c2dab48`)

- **ShellCheck** 集成到 `reviewer._run_shellcheck()`（JSON 输出，warning 级别，未安装自动跳过）
- **ruff** 配置 `ruff.toml`（含中文豁免），全项目 38 处自动修复
- ruff 加入 `requirements.txt`，ShellCheck 为可选系统依赖

### 代码检视修复 (`6aa1d0b`)

- `llm_client.py`：4 处 JSON fallback chain 的 `except: pass` → `logger.debug` + `raise ... from e`
- `main.py`：`RotatingFileHandler` import 移到文件顶部

### 文档 (`00e3e73`)

- `README.md` 移至项目根目录，补充 ShellCheck/Skills/上下文注入/ruff 说明

---

## 设计决策备忘

1. **sec 类别已完全删除**：只保留 fun（功能）和 abn（异常）两类测试
2. **共享库强制**：C 用 `../lib/lib_test.h`，Shell 用 `../lib/lib_test.sh`，禁止自定义宏/函数
3. **Designer 并发**：`config.yaml` 的 `concurrency` 控制，默认 2（匹配 API 限制）
4. **Reviewer 三阶段**：覆盖性（Python）→ 静态语法（bash -n + ShellCheck + 反模式 + 确定性验证）→ 代码逻辑（LLM）
5. **防截断策略**：每文件 ≤ 5 测试点 ≤ 150 行，先写 main()
6. **`_inline_review` 保留**：Designer 生成后立即自检，减少 Reviewer 退回次数
7. **LLM API**：已从 bigmodel.cn 切换到 `coding.dashscope.aliyuncs.com`
8. **Harness Engineering**：精准上下文 > 全量上下文；确定性检查优先于 LLM 检查
9. **Skill 化**：新增测试类型只改 2 处（`skills/` 目录 + `constants.py`），0 代码改动
10. **Lint 工具**：ruff 强制（requirements.txt），ShellCheck 可选（未安装自动跳过）
