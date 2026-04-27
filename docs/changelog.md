# Caesar 优化记录

本文档记录了对 Caesar 项目的所有优化改动，作为持久化记忆供后续参考。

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

## 2026-03-26 项目命名与文档基建

**背景**：项目正式命名、Harness 方法论文档化、检视工具标准化。

### 命名与文档 (`70b0e0b` → `e0050ac`)

- 全局 ctest-gen → **Caesar**（10 文件 15 处），日志文件名 `caesar.log`
- **新增** `docs/harness_engineering.md`：Harness Engineering 方法论 4 维度总结
- `docs/harness_engineering.md`（`8c71b7b`）：原则 2/3 升级（精准上下文→结构化上下文系统，Skill化→可控粒度分解）

### 工作流 (`b95c6e6` → `0d4e43e`)

- **新增** `.agents/workflows/review.md`：Harness 4 维 + 设计模式 7 维 = 11 子维度检视
- 合并 `/python-review` 到 `/review`，新增 2e(并发安全) 2f(性能) 2g(代码卫生)

---

## 2026-03-26 两阶段测试生成

**背景**：Designer 原来一步生成代码，LLM 容易"边想边写"导致质量不稳定。拆为先思考后编码。

### Text → Code 两阶段 (`b503eab` → `10884c8`)

- `designer.py`：`_generate_one()` 拆分为 `_generate_text()` + `_generate_code()`
- **新增** `prompts/designer_text.md`：测试设计方法论（无代码规范）
- **新增** `prompts/designer_code.md`：编码规范 + 错误预防模式（无设计方法论）
- **删除** `prompts/designer.md`：已拆分，不再使用

---

## 2026-03-27 知识存储系统

**背景**：失败模式跨轮次重复，需要持久化知识闭环。

### Knowledge Store (`8f7760d`)

- **新增** `knowledge.py`：8 条确定性提取规则，5 个核心函数 (load/save/query/extract/merge)
- `orchestrator.py`：reviewer/runner 失败后自动 `extract_knowledge` → `merge` → `save`
- `designer.py`：`_generate_code()` 注入已知问题到 prompt，避免同类错误重复

---

## 2026-03-27 Reviewer 升级 + Code Review

**背景**：Reviewer 对齐 Harness 原则，确定性检查优先；全项目 code review 修复 7 项问题。

### Reviewer 4 阶段 (`6156305` → `aa92a83`)

- `reviewer.py`：新增阶段 3 知识库驱动检查（0 token），LLM prompt 精简排除 6 类已确定性覆盖的问题
- 流程升级：覆盖性 → 语法 → 知识库 → LLM 语义（4 阶段）
- `/review` workflow 对齐升级后的 Harness 原则

### Code Review 修复 (`d069c5c`)

| 编号 | 文件 | 改动 |
|------|------|------|
| P1 | `llm_client.py` | `_repair_truncated_json` 加 `@staticmethod`（bug fix） |
| F1 | `docker_manager.py` | 合并双重 `os.walk` → `_discover_workspace` |
| A1 | `runner.py` | 继承 `BaseAgent`，统一 Agent 架构 |
| D1 | `models.py` | `TestResult.error_excerpt` property（DRY） |
| D2 | `constants.py` / `source_reader.py` | `SOURCE_EXCLUDE_DIRS` 集中管理 |

---

## 2026-03-27 Docker 容器批量执行

**背景**：每个测试文件独立 `docker run`，N 次容器启动开销过大。

### 批量执行 (`0512646` → `ea1845f`)

- `docker_manager.py`：`_build_batch_script()` 拼接所有测试为 1 个 shell 脚本，`_parse_batch_output()` 按 `===MARKER===` 分割解析
- 每个测试用 subshell + `timeout TIMEOUT_TEST_EXEC` 隔离，一个崩溃不影响其他
- `constants.py`：`TIMEOUT_TEST_EXEC = 120`（从硬编码 60 提升，消除魔鬼数字）

---

## 2026-03-27 LLM 多端点瀑布降级

**背景**：主 API (zhipu) 频繁超时，需要自动切换备选端点。

### 多端点 Waterfall (`b04f924` → `3ae5640`)

- `llm_client.py`：`_Endpoint` dataclass + `_parse_endpoints()`（兼容旧单 api_url 配置）
- 瀑布降级：zhipu → bailian → volcengine → 循环回 zhipu
- 连续 `LLM_FALLBACK_TIMEOUT_THRESHOLD`(3) 次超时后切换，成功后重置计数留在当前端点
- 降级恢复：离开主端点 `LLM_FALLBACK_RECOVERY_SECONDS`(300s) 后，下次成功自动回探主端点
- `config.yaml`：`llm.endpoints[]` 有序列表配置

---

## 2026-03-27 数据清洗 Bug 修复与防御体系

**背景**：`_sanitize_json_result` 假设所有 list 都是 `list[dict]`，误杀了 `_inline_review` 返回的 `list[str]` issues。跨模块隐式契约分歧，单文件检视无法发现。

### Bug 修复 (`eb8b860`)

- `llm_client.py`：纯标量列表（`list[str]`/`list[int]`）保持原样，只对含 dict/嵌套 list 的做展平清洗

### 回归测试 (`f24e857`)

- **新增** `tests/test_sanitize.py`：8 个测试用例覆盖所有已知 caller schema（str list / dict list / nested / mixed / 边界）

### 检视规则 (`b62b4c4`)

- `/review` 新增 **2h 数据管道契约一致性**：公共数据处理函数须列出所有调用方 + 校验 schema 一致性

---

## 2026-03-28 Pipeline 稳定化 — 数据管道修复

**背景**：Pipeline 跑到 20 轮上限无法收敛，根因是 Reviewer→Designer 数据管道断裂 + 全量重生成 fallback + LLM 文件名污染。

### 数据管道断裂修复 (`1247788` → `35cfe98`)

- `models.py`：`ReviewIssue` 增加 `interface` + `suggestion` 字段，防止 `from_dict` 静默丢弃
- `models.py`：新增 `_warn_dropped_fields()` 工具函数，检测 LLM 返回的未知字段并 WARNING
- **新增** `tests/test_models.py`：4 个契约测试（round-trip、字段完整性、未知字段告警）
- `designer.py`：删除全量重生成 fallback，无 interface 的 issue 跳过并 WARNING

### LLM 文件名污染 (`3e3614d` → `35fd45a`)

- `designer.py`：`_write_test_files` 忽略 LLM 返回的 `id`，从 `interface + category` 推导规范文件名
- `designer.py`：补 `test_file_prefix` 缺失 import

### Reviewer 误报修复 (`eb41a51`)

- `reviewer.py`：`target_api_missing` 检查增加渐进式前缀剥离（`libuuid_uuid_clear` → `uuid_clear` → `clear`）

---

## 2026-03-28 Reviewer 重构 — 精准上下文 + Auto-Fix

**背景**：Reviewer LLM 审查把所有代码拼成一个巨大 prompt，上下文噪声大。Auto-Fix 逻辑散落在 reviewer 中。

### 精准上下文 (`f8093de` → `8368f85`)

- `designer.py`：删除 `_inline_review`（Designer 自检），审查职责统一归 Reviewer
- `reviewer.py`：LLM 审查改为每个文件独立调用（3 并发），精准上下文
- `reviewer.py`：阶段 1-3 有 issue 时跳过 LLM 审查（省 token，先修确定性问题）

### Auto-Fix 提取 (`ae26259` → `cd5e5c5`)

- **新增** `auto_fixer.py`：从 reviewer 提取确定性修复逻辑为独立模块
- `auto_fixer.py`：新增 POSIX 头文件补全 + clang -fixit 重试
- `orchestrator.py`：Auto-Fix 在 Designer 之后、Reviewer 之前执行

---

## 2026-03-28 Severity 消除 — 只有"缺陷"和"没缺陷"

**背景**：LLM 语义审查的 medium 级建议（"可能会 crash"、"在某些平台上…"）每轮换角度报，Designer 修不完，导致 20 轮死循环。

### 消灭推测性意见 (`3513d50` → `7010df3`)

- `prompts/reviewer_code.md`：重写，明确禁止"可能/某些平台/好的 API 应该"等推测性措辞
- `reviewer.py`：删除 severity 分级过滤（`high_issues`/`medium_issues`/降级机制），所有 issue 一视同仁
- `models.py`：`ReviewIssue` 删除 `severity` 字段
- `agents/runner.py` / `orchestrator.py`：同步删除 severity 引用
- `tests/test_models.py`：契约测试同步更新

### 清理 (`9476c75` → `15831c6`)

- **删除** `prompts/reviewer_text.md`：覆盖性检查已被确定性代码取代，LLM 文本审查无消费者
- 清理 `tmp/reviewer-refactor` 工作树

---

## 2026-03-28 测试点格式标准化

**背景**：LLM 生成的 .c 文件有 4 种不同的测试函数风格，且部分文件将测试逻辑内联在 main() 中，导致自动化计数失败。

### @test_point 注解 (`3168154` → `5206c4c`)

- `prompts/designer_code.md`：强制 `/* @test_point N: description */` 注解格式，正例+反例
- `reviewer.py`：`_count_code_test_calls()` 只匹配 `@test_point` 注解（无 fallback）

### .md↔.c 一致性检查 (`7200983`)

- `reviewer.py`：新增 `_count_md_test_points()` + `_count_code_test_calls()`
- 覆盖性检查新增 `design_code_mismatch`：.md 测试点数 > .c 测试点数时报错

### 代码结构约束 (`3b4d11b`)

- `prompts/designer_code.md`：测试点上限 5→10，行数上限 150→300
- `prompts/designer_code.md`：禁止内联 main() 写法（正例+反例）
- `reviewer.py`：新增 `structure_violation` 反模式（无 @test_point 但 main 里有 TEST_ASSERT）

---

## 2026-03-28 文档

### Pipeline 流程文档 (`4d0e444`)

- **新增** `docs/pipeline.md`：完整 Design→Review→Run 循环分支图、数据契约、确定性 vs LLM 检查矩阵

---

## 2026-03-29 Review 工具链

**背景**：review 检视项从 11 项增长到 14 项后需要结构化管理，同时引入 bug 模式库实现经验沉淀。

### /review 检视维度扩展 (`d7ded6d` → `da850c3`)

- `.agents/workflows/review.md`：新增 2h(LLM 输出信任边界)、2i(Fallback 安全性)、2j(收敛性保证)、2k(跨文件类型一致性)
- 合并 2h(数据管道契约) → 2a(数据契约)，重编号为稳定的 14 项，不再膨胀

### /learn Workflow + Bug Patterns (`9beffb0`)

- **新增** `.agents/workflows/learn.md`：从 git fix commit 提取 bug 模式
- **新增** `docs/bug_patterns.md`：6 个初始模式（BP-001 ~ BP-006）
- 分层设计：`/review` = 通用原则（≤20 项），`bug_patterns.md` = 具体案例

### 14 维度全量检视修复 (`963da84`)

- `reviewer.py`：删除函数内重复 `import re`、未使用变量
- `models.py`：删除 `ReviewReport.high_medium_issues`（severity 残留）
- `docs/harness_engineering.md`：删除 `_inline_review()` 过期引用
- `tests/`：同步修复注释引用和 ruff lint

---

## 2026-03-29 Pipeline 收敛 — 空壳 Issue 修复 + 效率优化

**背景**：Pipeline 跑 20 轮不收敛。根因：LLM（glm-5）返回嵌套 JSON `{issues: [{issues: [...]}]}`，`ReviewIssue.from_dict` 解析后 type/detail/file 全为空默认值，Designer 无法定位修复 → 死循环。同时 42 个测试 × 20 轮 × 每文件 1 次 LLM 审查 = ~800 次 LLM 调用，效率低。

### 空壳 Issue 过滤 (`9bf39e4`)

- `reviewer.py`：`_dedup_issues` 过滤 detail+file 都为空的空壳 issue
- `reviewer.py`：`_check_code_quality` 过滤无 file 且无 detail 的 LLM 返回
- `reviewer.py`：自动补全 file 字段（LLM 遗漏时用当前审查文件名填充）

### 依赖推断修复 (`830352d`)

- `runner.py`：`_analyze_dependencies` 改为读取文件内容检查 `#include`，替代错误的文件名匹配
- 影响：pthread/pam/openssl 等系统包此前从未被自动安装到容器

### 效率优化 (`f897176`)

- `prompts/reviewer_code.md`：正例+反例约束防止 LLM 返回嵌套 issues
- `reviewer.py`：修复轮跳过 LLM 语义审查（`is_first_round` 参数），仅依赖确定性检查
- `reviewer.py`：LLM 审查改为按接口配对（fun+abn 一起审查），42 次→21 次
- `orchestrator.py`：透传 `is_first_round=(round_num == 1)`
- 预估效果：~5h → ~40min

### 代码卫生 (`6e93160`)

- `reviewer.py`：`import threading` / `from concurrent.futures` 移至文件顶部

---

## 2026-03-30 收敛修复 + 架构重构

**背景**：pipeline 跑 libuuid 后发现多个死循环/降级失效/Runner 挂掉的 bug，逐一修复后提出「逐接口闭环」架构优化。

### 死循环修复 (`95ebb46`, `28bef25`)

- `designer.py`：`_generate_one` 强制覆盖 LLM 返回的 category/interface，防止 LLM 返回 `fun` 导致 abn 文件名永远缺失
- `reviewer.py`：`missing_pair` issue 改为设 `interface`+`category` 而非 `file`，走重新生成路径而非「修复 .md」

### 端点降级修复 (`6f821b3`)

- `llm_client.py`：错误分类扩展到 ProxyError/SSLError/RemoteDisconnected，不再只识别 `timeout`

### Docker 批量执行修复 (`e0be185`)

- `docker_manager.py`：批量脚本写入 `_caesar_run.sh` 文件而非 `bash -c` 参数，解决 ARG_MAX 限制
- 命令分隔从 `; ` 改为换行符

### Knowledge 去重优化 (`91d6015`)

- `knowledge.py`：`merge_knowledge` 检测同一 lesson 跨 ≥3 个 API 后合并为通用条目（`api=""`），8 条 → 1 条

### Bug 模式库 (`cec0139`)

- `docs/bug_patterns.md`：新增 BP-007~010（嵌套 JSON、元数据信任、错误类型匹配、issue 路由）

### 逐接口闭环架构（worktree `feat/per-interface-loop`）

- **新增** `orchestrator._process_one_interface()`：单接口 Designer→AutoFix→Reviewer→Runner 闭环，最多 3 轮修复
- **新增** `designer.generate_interface()`：逐接口生成 fun+abn，每次重新加载 knowledge
- **新增** `reviewer.review_interface()`：单接口审查 + 内部方法加 `target_files` 过滤
- `orchestrator.run()`：从「全量批处理轮次」改为「逐接口串行 + 全量 Runner 验证」
- 核心收益：knowledge 在轮内流动，系统性问题第 1 个接口就发现

## 2026-03-30(下午) Docker 编译修复 + 日志可观测性 + 头文件注入

**背景**：Pipeline 对 libuuid 始终 0/N 通过。根因是 Docker 源文件发现扫描整个 workspace + `"lib"` 子串排除了 `"libuuid"` + 编译超时 + LLM 不知道正确的 include 路径。

### Docker 源文件发现修复 (`d9b4ce6`, `a790fc8`)

- `docker_manager.py`：`run_tests` 新增 `project_path` 参数，显式传入项目目录，不再从 test_dir 名推断
- `docker_manager.py`：`_discover_workspace` 接受 `scan_dir` + `workspace_root` 双参数，只扫项目目录
- `constants.py`：`"lib"` 从 `TEST_DIR_EXCLUDE_PATTERNS` 拆出为 `TEST_LIB_DIR_NAME`，路径段精确匹配
- `runner.py` / `orchestrator.py`：两处 `runner.run()` 调用传入 `project_path`

### 静态库预编译 (`8034011`)

- `docker_manager.py`：`_build_batch_script` 在脚本开头预编译所有源文件为 `_caesar_project.a`，每个测试只做链接
- 消除 libuuid 10 个源文件每测试重复编译，2 个测试从 240s 超时降到 ~30s

### 日志可观测性 (`99f2be4`, `cc6b705`, `e6ae764`, `b0ed798`)

- `reviewer.py`：LLM 发现的每个 issue 在 `_check_code_quality` 单次遍历中打印摘要（合并 file 补全 + 日志两个 for 循环）
- `runner.py`：每个失败用例打印 `✗ [phase] file — detail`，不再只有 `FAIL (0/2 通过)`
- `designer.py`：写入日志列出具体文件名
- `docker_manager.py`：容器退出码非零或 stdout 为空时打印诊断信息
- `models.py`：`TestResult` 加 `duration` 字段，消除 `丢弃未知字段` 警告

### 头文件 include 路径注入 (`0a0d5fb`)

- `context_builder.py`：新增 `_find_header_include()`，从 structural data 提取头文件名
- `format_context_for_prompt`：在 prompt 开头注入 `## 项目头文件` 告知 LLM 正确 include 路径
- 解决 LLM 反复写 `#include <uuid/uuid.h>` 修不好的问题

### 确定性修复 (`5c08c6e`)

- `auto_fixer.py`：新增规则 0 — 清除 C 文件中的控制字符（LLM 偶尔输出 SOH 等不可见字符）

### 契约测试 (`2e14d91`)

- `tests/test_models.py`：新增生产者→消费者方向测试（`_parse_batch_output` 字段 ⊆ `TestResult` 字段）

### Bug 模式库 (`d6c7e59`)

- `docs/bug_patterns.md`：新增 BP-011（子串过滤误伤）、BP-012（ARG_MAX）、BP-013（启发式路径推断）

---

## 2026-03-31 Schema 唯一信源 — 消除 prompt↔dataclass drift

**背景**：LLM prompt 中手写的 JSON schema 和 Python dataclass 定义是两份维护，多次出现改了一边忘了另一边导致 `_warn_dropped_fields` 告警（如 `InterfaceInfo` 缺 `type/details/source_file/test_priority`，`ReviewIssue` 缺 `interface/suggestion`）。

### 告警去重 (`851f55c`)

- `models.py`：`_warn_dropped_fields` 加 `_warned_fields` 集合去重，同类 (class, fields) 只报一次

### Prompt schema 对齐 (`c305e97`)

- `prompts/analyzer.md`：JSON schema 字段从 `type/details/source_file/test_priority` 改为 `name/file/params/return_type/description`，与 `InterfaceInfo` 一致

### Schema 自动生成 (`a8ce4b0`)

- **新增** `models.schema_example(cls)`：从 dataclass 字段定义自动生成 JSON 示例 dict（唯一信源）
- `prompts/analyzer.md`：手写 JSON 改为 `{{INTERFACE_SCHEMA}}` 占位符
- `agents/analyzer.py`：`__init__` 加载 prompt 时注入 `schema_example(InterfaceInfo)`
- `tests/test_models.py`：原 prompt 解析测试改为 `test_schema_example_matches_dataclass`，验证 3 个 dataclass 的 `schema_example` 输出

### Reviewer schema 统一

- `prompts/reviewer_code.md`：手写 JSON 改为 `{{REVIEW_ISSUE_SCHEMA}}` 占位符
- `agents/reviewer.py`：`__init__` 注入 `schema_example(ReviewIssue)`
- `designer_code.md` 无需改动（`test_cases` 字段不走 `from_dict`）

---

## 2026-03-31 Code Review #5 + Schema 收尾

**背景**：第 5 轮代码检视修复 10 项问题；reviewer prompt 也迁移到 schema 占位符方案。

### Code Review #5 (`e6e8853`)

- `designer.py`：从 rules.py 注入 `{{FIX_RULES}}` 到 prompt + 死代码删除
- `llm_client.py`：主端点切换时打印日志
- `orchestrator.py`：删除 20 处未使用的 reviewer_issues 传参
- `docker_manager.py`：容器 stderr 诊断日志 + source_reader `bare except` 修复
- `context_builder.py`：API 调用示例增加 null 安全检查

### Reviewer schema 占位符 (`f2e47f1`, `43c39d2`)

- `prompts/reviewer_code.md`：手写 JSON 改为 `{{REVIEW_ISSUE_SCHEMA}}` 占位符
- `agents/reviewer.py`：`__init__` 注入 `schema_example(ReviewIssue)`

### Bug 模式库 (`8b8b755`)

- `docs/bug_patterns.md`：BP-002 扩展案例 + 新增 BP-014（schema drift 类）

---

## 2026-03-31 ~ 2026-04-01 Pipeline 稳定化 — 规则单源化 + Docker 编译链修复

**背景**：libuuid pipeline 全量验证 1/45 通过率。根因链：① yum metalink 超时 ② `return TEST_END()` 编译错误 ③ `uuid/uuid.h` 头文件路径错误 ④ 全量验证不走 auto_fixer ⑤ 源文件批量编译一个失败全丢 ⑥ 链接缺 `-luuid`。同时 auto_fixer / designer_code.md / knowledge.py 三处维护同一份规则，改一处漏另外两处。

### 规则单源化 (`f037ab9`)

- **新增** `rules.py`：`FixRule` dataclass 集中定义所有 wrong/right/reason/auto_fix 规则
- `auto_fixer.py`：从 `rules.py` 读取 regex 规则，不再硬编码
- `prompts/designer_code.md`：section 7 改为 `{{FIX_RULES}}` 占位符
- `agents/designer.py`：`__init__` 注入 `generate_forbidden_patterns()` 生成的禁止模式段落
- `knowledge.py`：删除 auto_fixer 已覆盖的 3 条冗余规则

### yum / TEST_END 修复 (`4135b7f`, `50f21d0`)

- `docker_manager.py`：禁用 metalink + `--skip-broken` + timeout 预算 120s
- `agents/runner.py`：过滤 Debian 风格包名（`*-dev`）
- `auto_fixer.py`：`return TEST_END()` → `TEST_END()`
- `prompts/designer_code.md`：明确禁止 `return TEST_END()`

### 头文件路径修复 (`e44c5fa`)

- `rules.py`：新增 `fix-include-path` 规则，`<uuid/uuid.h>` / `"../uuid/uuid.h"` → `"uuid.h"`

### 全量验证 + 编译链修复 (`85c8211`, `5c043bc`)

- `orchestrator.py`：全量 Runner 之前执行 `auto_fix_test_dir()`
- `docker_manager.py`：源文件改为逐个编译 + `|| true`，跳过缺依赖的（如 gen_uuid.c 缺 `all-io.h`）

### 系统库链接 + 容器复用 (`e908e81`, `0c7c75a`, `721bfaa`)

- **新增** `_derive_link_flags()`：从 `lib*-devel` 包名推导 `-l` flags（`libuuid-devel` → `-luuid`）
- 编译命令追加 `-luuid`，静态库缺符号时 fallback 到系统 libuuid
- **新增** `--reuse-container` CLI 参数：命名容器 `docker create` + `docker exec`，首次 yum 后续复用
- 参数透传：`main.py` → `Orchestrator` → `RunnerAgent` → `DockerManager`
- yum 超时从 600s 调到 1200s + `TimeoutExpired` 异常处理

---

## 2026-04-01 exit_code 解析修复 + auto_fixer 规则单源化

**背景**：全量验证 2.2% 通过率，根因① `_parse_batch_output` 用 `+10` 缓冲区捞到下一行碎片导致 exit_code 永远 -1；② LLM 生成裸头文件行（`"foo.h"` 无 `#include`）导致编译失败。

### exit_code 解析修复 (`671f853`)

- `docker_manager.py`：`end_tag` 后的 exit code 提取改为 `find('\n')` 截到行尾，不用 `+10` 固定缓冲
- 同时删除 `_YUM_FIX_METALINK`（metalink 适配不再需要）
- **效果**：通过率 2.2% → 75.6%

### auto_fixer 裸头文件修复 (`02a3eec`, `4920a1a`)

- `rules.py`：新增 `fix-bare-header` 规则，行首裸 `"foo.h"` / `<foo.h>` → 补 `#include`
- `auto_fixer.py`：裸头文件 regex 从内联代码迁到 `rules.py`（单源），rules 循环加 `re.MULTILINE`
- `auto_fixer.py`：保留 include 去重（相邻重复 `#include` 只保留一次）
- **效果**：通过率 75.6% → 77.8%

### auto_fixer 注释整理 (`0af85bb`)

- `auto_fixer.py`：删除过时的序号注释（`0.` `7.` `8.` `9.`），改为描述性分组（传输层清理 / rules.py 规则 / 复杂规则）

---

## 2026-04-01 yum provides 自动依赖解析

**背景**：`HEADER_PKG_MAP` 手维护 6 条 header→package 映射，新项目要手动补。yum 本身支持 `yum install '*/uuid.h'` 自动解析 -devel 包。

### 删除 HEADER_PKG_MAP (`015a798`)

- `constants.py`：`HEADER_PKG_MAP` → `STANDARD_C_HEADERS`（glibc/POSIX 基础头文件跳过集合）
- `agents/runner.py`：`_analyze_dependencies` 从 `#include <xxx.h>` 提取非标准头文件，返回 `*/uuid.h` 形式
- `docker_manager.py`：`_derive_link_flags` 支持 `*/header.h` 格式推导 `-l` flags
- **效果**：新项目零配置自动解析依赖，不再手维护映射表

---

## 2026-04-01 项目约定迁移 GEMINI.md

**背景**：`.agents/CONVENTIONS.md` 不被自动读取，放项目根目录 `GEMINI.md` 可自动进 Gemini 上下文。

### CONVENTIONS → GEMINI.md (`a592261`, `8fd0e9d`, `a5bff94`, `f1330b6`)

- `.agents/CONVENTIONS.md` → `GEMINI.md`（项目根目录）
- 新增 §7 修复规则单源化约束
- §5 Pipeline 输出保护更新文件列表（删 `review_report.json.*`，加 `interfaces.json`/`knowledge.json`/`final_report.json`/`structural_analysis.json`）

---

## 2026-04-02 全量验证修复循环 + 不可测接口过滤 + 可观测性

**背景**：全量验证从 77.8% 暴跌到 4.4%。根因链：① 全量验证失败后接口仍标记为 completed 不重跑 ② LLM 修复后的 `_caesar_run.sh` 被无条件删除无法复现 ③ v6/v7 函数在环境中不存在但反复进修复循环浪费 token ④ LLM 返回裸 list 导致 `'list' has no attribute 'get'` ⑤ runner 失败日志截断看不懂。

### 全量验证失败 → 重开修复循环 (`7e634f4`, `9aae307`)

- `orchestrator.py`：新增 `_map_failures_to_interfaces()` — 从失败文件名反推接口名（最长前缀匹配），从 completed 集合移除
- `orchestrator.py`：`_process_one_interface` 新增 `prior_feedback` 参数 — 有已有文件 + feedback 时跳过生成，直接走 Designer 修复
- `docker_manager.py`：静态库预编译不再 `2>/dev/null` 吞错误，改为逐文件记录并报告失败
- **效果**：修复后重跑恢复到 88.9%（40/45）

### 不可测接口智能过滤 (`4d35d58`)

- `orchestrator.py`：`_map_failures_to_interfaces` 增加 `undefined reference` 检测 — 如果接口的所有失败都是 `undefined reference to '接口名'`，标记为不可测，不重进修复循环
- 原因：libuuid 的 `uuid_generate_time_v6/v7` 实现在 `gen_uuid.c` 中，但该文件依赖 8 个 util-linux 内部头文件（`all-io.h` 等），项目提取方式不完整无法编译，系统 libuuid.so 版本 2.39 也无此符号
- **效果**：节省 v6/v7 两个接口 × 3 轮修复 × 多次 LLM 调用的无效 token 消耗

### LLM 输出裸 list 防御 (`5aa2636`)

- `designer.py`：`_generate_code` 和 `_fix_test_cases` 两处 `chat_json` 消费点增加 `isinstance(result, list)` 判断
- 原因：`chat_json` 的 `_sanitize_json_result` 对 list 原样返回，下游 `.get("test_cases")` 报错

### 可观测性 (`dbb7466`, `f581e84`)

- `docker_manager.py`：`_caesar_run.sh` 失败时保留（成功时删除），便于 `docker exec bash _caesar_run.sh` 复现
- `runner.py`：失败日志从 120 字符扩展到 300 字符

---

## 2026-04-03 ~ 04-04 Code Review + OE 源码准备 + Fun-Only 策略

**背景**：第 6 轮 code review 后实施最高优先级修复；新增 OE 源码仓库自动获取功能；战略转型为功能用例优先 + 覆盖率感知跳过。

### Code Review H-1~6 修复 (`993cc9b`, `4cfac00`)

| 文件 | 改动 |
|------|------|
| `orchestrator.py` | 拆分 180 行 `_review_run_loop` 为 `_review_run_loop` + `_fix_and_merge` |
| `reviewer.py` | 知识库匹配从手动 `for pattern` 改为导入 `KNOWLEDGE_CODE_MATCHERS` |
| `knowledge.py` | 新增 `KNOWLEDGE_CODE_MATCHERS` dict，每个 pattern 一个 `callable(content)->bool` |
| `designer.py` | 修复轮重复加载 knowledge（接口间串行传播） |
| `constants.py` | 新增 `ACTIVE_CATEGORIES`、`EXISTING_TEST_DIRS` |

### OE 源码准备 (`f163e4e`, `f74bb30`)

- **新增** `DockerManager.prepare_oe_source()`：从 OE 源码仓库下载 src.rpm → `rpmbuild -bp` 解压打补丁 → 返回宿主机源码路径
- **新增** `_build_oe_prep_script()`：生成容器内执行的脚本（`yum install` → `rpm -q` → `dnf download --source` → `rpm -i` → `yum-builddep` → `rpmbuild -bp`）
- 输出目录直接用原始包名（`workspace/libcap` 而非 `workspace/libcap_oe_src`）

### Fun-Only + 覆盖跳过 (`51095cf`)

- `constants.py`：`ACTIVE_CATEGORIES = ["fun"]`（阶段一仅功能测试）
- **新增** `source_reader.scan_existing_test_coverage()`：纯 regex 扫描项目自带测试文件，统计每个接口的调用次数
- `agents/analyzer.py`：调用 coverage scan，结果写入 `interfaces.json` 的 `existing_coverage` 字段
- `orchestrator.py`：`call_count >= 2` 的接口跳过 LLM 生成
- `agents/designer.py` / `reviewer.py` / `report.py`：循环改为 `ACTIVE_CATEGORIES`
- **效果**：libcap 64 个接口中 26 个（40%）已被自带测试覆盖，直接跳过

---

## 2026-04-04 ~ 04-05 依赖解析全面重构 + LLM 超时修复

**背景**：从 libuuid 切到 libcap 后，编译连环失败。根因链：① rpmbuild -bp 不做 %build，缺 `cap_names.h` 等生成头文件 → 源码编译全败 ② `*/sys/capability.h` 被 yum provides 解析到 `dietlibc-devel` 而非 `libcap-devel` ③ 全量扫描 `rpm -qa '*-devel'` 把 `libthread_db.so` 等垃圾库拉入链接 ④ 代理挂死时 `timeout=300` 只是 read timeout，connect 阶段无限阻塞。

### 放弃源码编译 (`4bcdaa5`)

- `docker_manager.py`：`_discover_workspace` 不再收集 `.c` 源文件，只收集头文件目录
- 原因：rpmbuild -bp 只做 %prep 不做 %build，项目源码缺 Makefile 生成的头文件，编译必然失败
- 策略：直接链接系统 `-devel` 包提供的 `.so`

### 头文件路径推导修复 (`b1bee5b`, `6bc9255`)

- `_derive_link_flags`：`sys/` 等路径前缀不再被当成库名推导（`*/sys/capability.h` → 跳过，不推 `-lsys`）

### 通用依赖推导 (`f22a637`, `08a259a`)

- `agents/runner.py`：`_prepare_image` 从项目名推导 `-devel` 包（`libcap → libcap-devel`）
- `agents/runner.py`：`_analyze_dependencies` 过滤 `sys/`/`linux/` 等子目录（不走 yum provides）
- `docker_manager.py`：`_DYN_LIBS` 只扫刚安装的包（`rpm -ql {pkg_str}`），不扫所有 `-devel`
- **删除** `_HEADER_LIB_MAP` 硬编码映射表
- **效果**：完全通用，不依赖任何手工映射

### /review P1-P3 修复 (`f6c19ed`)

- `constants.py`：新增 `SYS_HEADER_DIRS`（`runner.py` + `docker_manager.py` 共享）
- `docker_manager.py`：删除 `source_files` 参数 + 静态库编译死代码（-26 行）
- `_discover_workspace` 返回类型从 `tuple[str, list[str]]` 改为 `str`
- `_build_batch_script` docstring 更新

### LLM 超时修复 (`db3f790`)

- `constants.py`：`TIMEOUT_LLM_REQUEST = 300` → `TIMEOUT_LLM_CONNECT = 30` + `TIMEOUT_LLM_READ = 300`
- `llm_client.py`：`timeout=(TIMEOUT_LLM_CONNECT, TIMEOUT_LLM_READ)` 元组
- **效果**：代理挂死时 30s 内触发重试，不再卡 60+ 分钟

### Bug 模式库 (`b9d7c89`, `f23090c`)

- `docs/bug_patterns.md`：BP-015~018（VirtioFS 同步、LLM 多返回、接口编造、exit_code 解析）
- `docs/bug_patterns.md`：BP-019~021（timeout 语义、查询范围、路径推导）

---

## 2026-04-10 Code Review A系列 — 架构大重构

**背景**：对覆盖率模块首轮实现做全面架构检视，修复 DRY 违反、参数冗余、数据契约散落等问题。

### 规则泛化与 lcov 逻辑去重（`25ecd41`, `3e2894c`, `3e85799`）

- `rules.py`：`fix-include-path` 规则从 uuid 硬编码改为通用 `<proj/header.h>` 模式匹配
- `coverage.py`：提取 `_iter_target_lines()` 生成器，消除 lcov 数据行解析逻辑重复
- `orchestrator.py`：精简 `_process_one_interface`，移除 `idx/total/completed/project_name` 等冗余参数

### 单元测试补全（`3eade70`）

- `tests/`：新增 `auto_fixer/rules` 和 `coverage.py` 共 31 个测试用例

### 数据契约落地与 Shell 修复扩展（`a2ab784`, `c2c11ee`, `4aad283`）

- `orchestrator.py`：内部完全迁移为 `InterfaceCatalog/InterfaceInfo`，消除裸 dict 传递
- `auto_fixer.py`：支持 `.sh` 文件修复，将 LLM 自创的 `report_results/test_pass/test_fail` 替换为 `lib_test.sh` 标准 API
- `lib/lib_test.sh`：新增 `assert_ne` / `assert_contains`，designer prompt 同步更新

---

## 2026-04-12 源码只读保护 + 头文件真实路径提取

**背景**：`docker_manager` 曾将 `.h` 重命名为 `.h.bak` 规避冲突，导致 tree-sitter 丢失声明；同时 LLM 猜 basename 造成 include 路径错误。

### 源码只读规则落地（`fc18534`, `a185ff7`, `d58a672`）

- `docker_manager.py`：删除 `.h → .h.bak` 重命名逻辑，改用编译参数 `-I`/`-isystem` 规避冲突
- `source_reader.py`：添加 `.h.bak` 扫描兜底（过渡期防护）
- `GEMINI.md` + `.agents/workflows/review.md`：新增规则 8（被测项目源码只读）与检视维度 2l

### 头文件写法精确提取（`ae00ae9`, `4c71f9a`）

- `context_builder.py`：从项目源码 `#include` 行提取头文件真实写法，不再猜 basename
- `designer.py`：修复 CLI 接口未转 `InterfaceInfo` 导致的 `AttributeError`

---

## 2026-04-13 ~ 04-14 数据契约全面迁移 + LLM 降级优化

**背景**：Agent 签名全面升级，同时修复端点降级对 429 限流的漏判和多端点轮转逻辑。

### Agent 签名迁移（`b6334fc`, `f1b9912`）

- 所有 Agent 方法签名从裸 `dict` 迁移到 `InterfaceInfo/InterfaceCatalog`，消除跨模块类型不安全
- `reviewer.py`：`_check_coverage` 改用 `list[InterfaceInfo]` 参数

### LLM 重试策略完善（`b314b36`, `de363e6`）

- `llm_client.py`：429 限流错误也触发端点降级 fallback（此前只识别 timeout）
- 重试策略重构为多端点轮转循环

---

## 2026-04-14 ~ 04-17 覆盖率补充阶段 + 编译环境修复

**背景**：补充用例生成的覆盖率驱动机制，以及状态管理与编译环境的系列修复。

### 状态管理增强（`c47a074`, `cff568d`）

- `orchestrator.py`：`state.json` 新增自动备份与恢复功能
- `main.py`：新增 `--clean` 参数，替代手动删除 `state.json`

### 覆盖率补充阶段（`23dc8c6`, `c651d15`, `45855dd`, `4c8ec93`）

- `orchestrator.py`：`--coverage` 模式新增独立覆盖率补充阶段，在 run pass 后触发
- `coverage.py`：覆盖率编译改为项目构建系统驱动（`rpmbuild -bc`），修复 `config.h` 等生成头文件缺失问题
- 修复覆盖率数据不可用时误报"已满足"的 bug

### 编译与 EXPORT 宏修复（`10b6605`, `a3b650d`, `4786907`, `006fefa`, `8583f2c`）

- 覆盖率编译路径统一追加 `-DEXPORT=`，解决项目头文件自定义宏导致的编译失败
- `--clean` 同时清理 `.bak` 文件
- 覆盖率补充 prompt 注入接口签名、参考代码和源码行，提升补充用例质量
- 修复 `fffeb88`/`6cb1b1f`：子进程 PATH 不含 `/opt/homebrew/bin`，`docker`/`clang` 找不到的问题

---

## 2026-04-18 Code Review 修复 + 架构检视 A系列收尾

**背景**：12 项代码检视修复 + 架构级 A-1/A-4/A-7/A-8 issue 处理。

### 代码检视修复（`0ffab41`, `887ccc0`）

- `orchestrator.py`：提取工具函数、消除 magic number、统一错误日志格式
- 架构修复 A-1（接口签名统一）、A-4（泛化规则）、A-7（生成器抽取）、A-8（参数精简）

---

## 2026-04-20 Orchestrator 拆分 + Claude SDK 后端

**背景**：Orchestrator 单文件超 500 行，拆分为职责清晰的三个模块；同时新增 Claude 作为 LLM 后端。

### Orchestrator 模块化（`d90082e`, `14731c8`, `7778ba9`）

- 拆分为 `orchestrator.py`（主控）+ `coverage_manager.py`（覆盖率）+ `state_persister.py`（状态）
- `merge_test_files` 提升为跨模块公共函数（去下划线前缀）

### Claude LLM 后端（`ff95643`, `652587f`, `7b8937f`, `714b056`）

- 新增 `--claude-cli` / `--claude-sdk` 两种 Claude 接入方式
- 修复 `anyio.run()` 连续调用 exit code 1，改用 `asyncio.run()`；加大限流重试间隔

---

## 2026-04-21 架构检视 C/R 系列 + 日志清理（before gemini merge）

### LLM 后端架构修复（`0dcca64`）

- C-1~C-6：统一端点配置加载、错误分类、超时参数传递等 6 项架构问题

### 检视修复与日志（`d5c6fdc`, `388094a`, `78e086f`, `5ffda80`）

- R-1~R-4：消除跨文件硬编码、提取公共方法
- 修复 review-run 循环中部分日志缺失问题
- 移除 Claude SDK debug-to-stderr 临时诊断代码；stderr 过滤只保留 ERROR 级别

---

## 2026-04-22 ~ 04-23 截断消除 + 上下文增强 + 分组架构

**背景**：全面消除 §11 违规的内容截断（Runner 报错 / 知识条目 / AST 节点），同时引入接口分组架构提升 LLM 生成效率。

### 截断消除（`40669ff`, `78680d5`, `191cb8b`, `898b23c`, `b341f2a`, `59e7af7`, `23533d5`）

- `runner.py`：移除 `[:300]` 错误日志截断，完整报错送 LLM（§11 合规）
- `knowledge.py`：移除 `[:5]` 知识条目截断，全量注入
- `context_builder.py`：移除 AST 节点字符截断（struct/enum/macro/var），tree-sitter 节点天然有界
- 修复 typedef key mismatch 导致上下文缺失

### 接口分组架构（`36105f4`, `951b368`, `e779190`）

- **新增** `grouper.py`：CLI 选项按命令分组、API 按生命周期分组，减少 LLM 调用次数
- `designer.py`：支持分组文本/代码生成 Prompt 矩阵（common/raw/cov × text/code）
- 修复分组 prompt 缺少 `IFACE_NAME`/`IFACE_TEXT` 占位符导致 `render_template` 崩溃

### Shell 确定性修复扩展（`7ae53e3`, `5145c22`）

- `rules.py`：新增 SC2155（local 赋值分离）、SC2164（cd 失败防护）、SC2140（嵌套引号）三条 ShellCheck 规则
- `auto_fixer.py`：支持 Shell 脚本的确定性 regex 修复

### 鸽巢删除保护（`665a9a1`）

- `orchestrator.py`：LLM API 失败（500/timeout）时 `_fix_and_merge` 返回 0，鸽巢检测跳过该轮，防止网络瞬断误删有效文件

---

## 2026-04-24 架构检视 + Prompt 断层修复

**背景**：对 R-1~R-7 修复项做全量验证；发现 Phase 1→Phase 2 的 CLI help 上下文断层导致 LLM 幻觉 flag。

### Code Review R系列修复（`99566b1`）

- DRY：提取 `_detect_and_purge_stale` 公共方法
- 状态安全：鸽巢删除后持久化 `state.json`
- 日志改善：6 项可读性优化

### Prompt 上下文断层修复（`08f0fc6`）

- `designer.py`：Phase 2（代码生成）也注入 `interface.usage`（CLI `--help` 输出），与 Phase 1 保持一致
- 解决 LLM 在代码生成阶段凭记忆编造 `-V` 等不存在参数的问题

---

## 2026-04-25 崩溃诊断重建 + 知识萃取增强 + 缺陷定责 Agent

**背景**：libSegFault.so 在 glibc 2.35+ 缺失导致崩溃堆栈全丢；知识萃取引擎遗漏 CLI 幻觉类报错；失败用例被统一丢弃无法区分"测试写错" vs "软件有 Bug"。

### 双层崩溃诊断（`08f0fc6`）

- `constants.py`：`SEGFAULT_PRELOAD` → `CRASH_DIAG_ENV`（`LIBC_FATAL_STDERR_=1`）+ `CRASH_DIAG_CFLAGS`（`-rdynamic`）
- `templates/lib_test.h`：新增 SIGSEGV/SIGABRT/SIGBUS signal handler，使用 `backtrace()` + `backtrace_symbols_fd()` 打印堆栈
- `docker_manager.py`：所有编译路径注入 `-rdynamic`，所有执行路径注入 `LIBC_FATAL_STDERR_=1`

### 知识萃取引擎扩展

- `knowledge.py`：新增 `PATTERN_FLAG_HALLUCINATION` 常量 + 4 条新提取规则：
  - `invalid option` / `unrecognized option`（CLI 幻觉）
  - `too few/many arguments` / `incompatible type`（API 签名错误）
  - `AddressSanitizer` / `use-after-free`（内存问题）
  - `FAIL: ...`（通用断言失败）

### 缺陷定责 Agent（新组件）

- **新增** `agents/classifier.py`：`BugClassifierAgent`，按接口分组批量调 LLM 做根因归类
- **新增** `prompts/classifier_blame.md`：外置提示词模板（`{{FAILURES_BLOCK}}` 插值），三级分类 TARGET_BUG / TEST_ISSUE / ENVIRONMENT
- `orchestrator.py`：`_finalize()` 有失败时自动触发，输出 `potential_bugs.md`

### 项目治理

- `auto_fixer.py`：docstring 从 `GEMINI.md` → `AGENT.md`
- `AGENT.md`：新增规则 14（禁止 rules.py 强耦合特定软件 + 禁止未经授权的代码修改）
- `.agents/workflows/review.md`：新增 1b（上下文连续性）、2i（基础设施泛化）、2n（通用系统解耦）
- `docs/bug_patterns.md`：新增 BP-030~032（多阶段断层、基础设施硬编码、网络瞬断误触鸽巢）

---

## 2026-04-27 ASan 集成 + 日志优化 + 知识萃取强化

**背景**：为精准检测内存缺陷引入 AddressSanitizer；日志输出过于冗长影响可读性；知识库对 flag 幻觉的 lesson 质量不足导致 LLM 修复无法收敛。

### Prompt 语言统一（`0bfa231`）

- `prompts/classifier_blame.md`：全面重写为英文，扩展 TARGET_BUG 到 CLI binary 崩溃，新增 ASan/LSan 检测标准
- `prompts/designer_code_api_common.md`、`designer_code_cli_common.md`：中文注释/指令翻译为英文
- 13 个 prompt 模板检查，确认 0 残留中文

### AddressSanitizer 集成（`fd455fc`）

- `constants.py`：新增 `ASAN_FLAGS`、`ASAN_OPTIONS`，集成到 `CRASH_DIAG_CFLAGS` 和 `CRASH_DIAG_ENV`
- `docker_manager.py`：rpmbuild CFLAGS/CXXFLAGS 追加 ASan flags
- `Dockerfile.oetest`：新增 `compiler-rt` 包（Clang 静态 ASan runtime）
- 策略：`halt_on_error=0` 让测试跑完全部断言，`detect_leaks=0` 关闭误报

### 日志优化（`171623d`）

- `agents/runner.py`：终端失败日志从全量 stdout dump 改为只提取 FAIL 行（`_extract_fail_lines`）
- `llm_client.py`：Token 用量日志从 `INFO` 降级为 `DEBUG`
- `orchestrator.py`：连续 2 轮失败文件集合一致时提前退出 fix loop，避免浪费 LLM 调用

### Code Review 修复（`e2926c1`）

- `constants.py`：新增 `COVERAGE_FLAGS` 常量，消除 `docker_manager.py` 中 3 处硬编码
- `docker_manager.py`：rpmbuild 脚本改用 `{ASAN_FLAGS}`/`{COVERAGE_FLAGS}` 插值；移除 `stderr[:1000]` 截断

### 知识萃取强化（`abcec77`）

- `knowledge.py`：新增 `_extract_flag_lesson()` — 从 `invalid option -- 'B'` 提取结构化 lesson（如 `setfattr does NOT have -B option. NEVER use -B.`）
- 支持短 flag（`-B`）、长 flag（`--dump`）、带引号格式
- 从测试文件名推断命令名（`test_cli_setfattr_xxx` → `setfattr`）
- 知识库去重确认：49 条 0 重复，`merge_knowledge` 的 `(api, pattern)` 去重机制正常

## 设计决策备忘



1. **sec 类别已完全删除**：只保留 fun（功能）和 abn（异常）两类测试
2. **共享库强制**：C 用 `../lib/lib_test.h`，Shell 用 `../lib/lib_test.sh`，禁止自定义宏/函数
3. **Designer 并发**：`config.yaml` 的 `concurrency` 控制，默认 2（匹配 API 限制）
4. **Reviewer 四阶段**：覆盖性（Python）→ 语法（bash -n + ShellCheck + 反模式）→ 知识库（确定性匹配）→ 语义（LLM）
5. **防截断策略**：每文件 ≤ 10 测试点 ≤ 300 行，独立函数 + @test_point 注解
6. **~~`_inline_review` 保留~~**（已删除）：审查职责统一归 Reviewer，Designer 不再自检
7. **LLM 多端点瀑布降级**：`llm.endpoints[]` 有序列表，连续 3 次超时自动切换，300s 后回探主端点
8. **Harness Engineering**：精准上下文 > 全量上下文；确定性检查优先于 LLM 检查
9. **Skill 化**：新增测试类型只改 2 处（`skills/` 目录 + `constants.py`），0 代码改动
10. **Lint 工具**：ruff 强制（requirements.txt），ShellCheck 可选（未安装自动跳过）
11. **两阶段生成**：Designer 先 `_generate_text()`（设计方案）再 `_generate_code()`（可执行代码），思考与编码分离
12. **知识闭环**：失败 → `extract_knowledge` → `knowledge.json` → 下轮 Designer prompt 注入，0 人工干预
13. **数据管道契约**：`_warn_dropped_fields()` 检测未知字段 + `tests/test_models.py` 契约测试兜底
14. **Docker 批量执行**：N 测试 = 1 次 `docker run`，subshell + timeout 隔离
15. **无 severity 分级**：LLM 审查只接受确定性缺陷，报了就修，没报就过，无 high/medium/low
16. **@test_point 注解**：C 测试函数上方必须有 `/* @test_point N: desc */`，Reviewer 据此计数
17. **禁止内联 main()**：每个测试点拆成独立 `static void` 函数，main() 只负责调用
18. **LLM 输出防御性解析**：`from_dict` 后过滤 detail+file 都为空的空壳 issue；prompt 用正例+反例约束输出格式
19. **修复轮跳过 LLM 审查**：只有第 1 轮全量生成后执行 LLM 语义审查，修复轮仅依赖确定性检查（数据支撑: 20 轮日志 LLM 在修复轮找到的真问题为 0）
20. **按接口配对审查**：同接口的 fun+abn 用例合并为一次 LLM 调用，附带检测重复测试逻辑
21. **逐接口闭环**：每个接口独立走 design→review→run→fix 闭环，knowledge 串行传播；全量 Runner 最后做一次交叉验证
22. **Docker 脚本文件执行**：批量命令写入 .sh 文件执行，不通过 bash -c 参数传递，避免 ARG_MAX 限制
23. **Knowledge 自动升级**：同一 lesson 跨 ≥3 个 API 时升级为通用条目，节省 prompt 上下文
24. **project_path 显式传递**：已知信息显式传参，不在被调方做启发式推断（如 `removesuffix("_test")`）
25. **静态库预编译**：项目源文件编译一次为 `.a`，每个测试只链接，避免重复编译和超时
26. **头文件 include 注入**：context_builder 从 structural data 提取头文件名注入 prompt，LLM 不再猜系统路径
27. **双向契约测试**：不仅测 dataclass→from_dict（正向），也测 producer→dataclass（反向），两个方向都有覆盖
28. **Schema 唯一信源**：prompt JSON 示例从 `schema_example(cls)` 自动生成，不手写；dataclass 是唯一定义点，改了自动同步
29. **规则单源化**：`rules.py` 是 auto_fixer + designer prompt + knowledge 三处规则的唯一定义点，新增规则只改 1 处
30. **系统库 fallback**：`_derive_link_flags` 从 `lib*-devel` 包名推导 `-l` 链接 flags，项目源码编译不全时自动 fallback 到系统库
31. **容器复用**：`--reuse-container` 命名容器模式，yum 安装一次后续复用，迭代时间从 20min+ 降到秒级
32. **yum provides 依赖解析**：不手维护 header→package 映射，用 `yum install '*/uuid.h'` 让 yum 自动解析 -devel 包
33. **项目约定自动加载**：`GEMINI.md` 放项目根目录，Gemini 生态工具自动注入上下文，不用手动引用
34. **不可测接口过滤**：`undefined reference to '接口名'` 类型失败不重进修复循环，避免无效 token 消耗
35. **全量验证失败恢复**：失败文件名 → 最长前缀匹配反推接口名 → 从 completed 移除 → 带 prior_feedback 直接修复
36. **调试脚本保留**：`_caesar_run.sh` 失败时不删除，便于 `docker exec` 复现
37. **Fun-Only 阶段策略**：`ACTIVE_CATEGORIES = ["fun"]`，初期只生成功能用例；后期加覆盖率导向的 abn 用例
38. **覆盖率感知跳过**：`scan_existing_test_coverage` 纯 regex 扫描项目自带测试，`call_count >= 2` 的接口跳过 LLM 生成（libcap 40% 接口跳过）
39. **项目名推导 -devel 包**：`os.path.basename(project_path) + "-devel"` 是最可靠的依赖安装方式，不走 yum provides（避免装错包）
40. **动态 link flags 限定范围**：`rpm -ql {我们装的包}` 而非 `rpm -qa '*-devel'`，只扫增量不扫全量
41. **HTTP timeout 元组**：`(connect=30, read=300)` 确保代理层连接失败被快速捕获
42. **~~静态库预编译~~**（已废弃）：改为直接链接系统 `-devel` 包的 `.so`，因 rpmbuild -bp 不生成 Makefile 产物
## 2026-04-09 代码覆盖率集成与环境依赖补全

**背景**：为衡量测试充分度，补充真实的行级/分支代码覆盖率扫描并用其引导补充测试，同时解决 LLVM-cov 结合原生包时频繁缺乏 `config.h` 的弱点。

### 代码级覆盖率与 LLVM 原生补位 (`6f8a51a`, `71188b2`, `678cc19`)
- `docker_manager.py`：针对开启 coverage_mode 并在 LLVM 后端编译源文件极缺 `./configure` 所需的上下文（导致宏缺失/崩溃）的问题，拦截并注入 `rpmbuild -bc` 提前生成全套带定制 `config.h` 的 BUILD 产出拷贝进 workspace。绝对不碰原有 clang -fprofile 引擎即可治愈依赖病！
- `coverage.py`, `designer.py`：补齐核心逻辑；当覆盖不充分的接口被标记时自动对该接口启用针对性补充轮次。最终将具体分数展示进报告里。
- `designer.py`, `runner.py`：使用标准的 `llm.chat(messages)` 数据传递，修复遗漏异常签名。

## 2026-04-08~09 CLI 工具测试扩展与全量循环补充

**背景**：Caesar 除了拦截系统 .h API 给 C 源，开始支持拦截系统的二进制工具命令行工具，并在全量跑挂时给与容错。

### CLI (命令行) 工具测试支持 (`6b45f45`, `a36899c`, `bb30c3f`, `ddffc28`, `316ab55`, `8c96641`)
- **新增** `lib_test.sh` 协议接口：针对命令行测试补充确定的报错和错误处理 API，修正原有的 `eval` 不良注入模式为纯 `$?` 后置捕获模式。
- `analyzer.py`, `models.py`：从 Makefile 构建和环境预先探测提取系统 CLI 工具链供其自动调用 bash 进行端到端用例构建。
- 日志与说明：重构报告输出，增加 Bash 的失败行精确截断保护 LLM 的注意力上限。

### 全量验证后置修复循环 (`c33dd36`, `5e7d6b1`)
- `orchestrator.py`：在执行全部串行的 Run All 流程中如有部分因为全局联动崩溃的模块，系统可自动抽取失败信息回传回 Design 提供最多两轮的回环修复，期间跳过无价值的 LLM Review，有效降低假红警报。

### 环境优先级与依赖纠正 (`e5dc41d`, `7a6ba6e`, `2b843c7`, `4a6baa8`)
- `docker_manager.py`：对于原生头文件内的自定义宏覆盖污染问题（比如 `EXPORT` 未定义宏在项目里瞎定义），通过环境变量头文件提升策略让 `/usr/include` 标准库预先拦截编译流防止出错。
- 全量清理原设计切换预留的各种冗余逻辑以及各种死代码（A1~A6、F1~F6 报告残留）。

