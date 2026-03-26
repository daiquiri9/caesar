# Caesar — C 项目自动化测试生成工具

> *Veni, Vidi, Vici* — 我来（Analyzer 提取接口），我见（Reviewer 审视代码），我征服（Runner 征服漏洞）

通过 LLM 驱动的 4 个 Agent 闭环协作，自动为 C 项目提取对外接口并生成全量测试用例。

## 架构

```
main.py → Orchestrator → Analyzer(一次) → [Designer → Reviewer → Runner](循环)
```

### Agent 职责

| Agent | 作用 | 核心文件 |
|-------|------|----------|
| **Analyzer** | tree-sitter + LLM 提取项目对外接口 | `agents/analyzer.py` |
| **Designer** | 按接口生成 fun/abn 两类测试用例 | `agents/designer.py` |
| **Reviewer** | 静态检查 + ShellCheck + LLM 代码审查 | `agents/reviewer.py` |
| **Runner** | Docker 容器内编译执行测试 | `agents/runner.py` |

### 目录结构

```
ctest/
├── main.py                  # 入口
├── orchestrator.py          # 调度器（状态管理 + 轮次控制）
├── llm_client.py            # LLM API 客户端（OpenAI 兼容）
├── constants.py             # 全局常量（测试类型/超时/框架黑名单）
├── config.yaml              # 运行配置
├── ruff.toml                # Python lint 配置
├── Dockerfile.oetest        # openEuler 测试镜像
├── agents/
│   ├── analyzer.py          # 接口提取
│   ├── designer.py          # 用例生成（支持并发 + 精准上下文注入）
│   ├── reviewer.py          # 用例审查（静态 + ShellCheck + LLM）
│   └── runner.py            # 容器执行
├── skills/                  # 测试类型 Skill 指南（可扩展）
│   ├── fun/guide.md         # 功能测试生成指南
│   └── abn/guide.md         # 异常测试生成指南
├── prompts/
│   ├── analyzer.md          # Analyzer system prompt
│   ├── designer.md          # Designer system prompt（含编码规范）
│   ├── reviewer_text.md     # Reviewer 覆盖性 prompt
│   └── reviewer_code.md     # Reviewer 代码审查 prompt
├── templates/
│   ├── lib_test.h           # C 测试共享库（TEST_ASSERT 等宏）
│   └── lib_test.sh          # Shell 测试共享库（assert_eq 等函数）
├── utils/
│   ├── source_reader.py     # tree-sitter C 解析 + 文件读取
│   ├── context_builder.py   # 精准上下文注入（调用示例 + 类型追溯）
│   ├── docker_manager.py    # Docker 镜像构建 + 容器执行
│   └── report.py            # 覆盖率 + 执行报告生成
└── workspace/               # 目标项目源码 + 生成的测试用例
```

## 快速开始

### 安装依赖

```bash
# Python 依赖
python -m venv --copies .venv
source .venv/bin/activate
pip install -r requirements.txt

# 可选系统依赖（增强 Reviewer 检查能力）
brew install shellcheck       # macOS
# dnf install ShellCheck      # openEuler/Fedora
# apt install shellcheck      # Debian/Ubuntu
```

> **说明**: ShellCheck 用于 Shell 脚本静态分析，未安装时 Reviewer 会自动跳过此检查，不影响基本功能。

### 配置

编辑 `config.yaml`：

```yaml
llm:
  api_url: "https://your-llm-api/v1/chat/completions"
  api_key: "your-api-key"
  model: "model-name"
  temperature: 0.3
  max_tokens: 32768

designer:
  concurrency: 2  # 并发 LLM 调用数

runner:
  base_image: "openeuler:24.03-lts-sp1"
  test_image: "oetest:latest"
  max_rounds: 20
```

### 运行

```bash
python main.py --project ./workspace/your_project
```

输出目录：`workspace/your_project_test/`

## 核心流程

1. **Analyzer**（一次性）：tree-sitter 提取函数/结构体/宏 → LLM 语义分析 → `interfaces.json`
2. **Designer**：逐接口、逐类型（fun/abn）生成测试用例
   - 精准上下文注入：自动提取目标 API 的调用示例、构造/析构器、类型定义
   - Skill 指南注入：按类型（fun/abn）加载 `skills/{type}/guide.md`
   - 即时审查自修复 → `.c`/`.sh` 文件
3. **Reviewer**（确定性验证 + LLM 审查）：
   - 阶段 1：覆盖性检查（按接口名匹配文件名）
   - 阶段 2：静态检查
     - `bash -n` 语法检查 + ShellCheck 静态分析
     - C 反模式检测（7 类高频 LLM 错误）
     - **目标 API 调用检查**：验证测试确实调用了目标函数
     - **断言充分性检查**：验证测试至少有 1 个断言
   - 阶段 3：LLM 代码逻辑审查（分批 3 个文件）
4. **Runner**：Docker 容器编译 + 执行，失败反馈回 Designer

未通过的用例交回 Designer 修复，最多循环 `max_rounds` 轮。

## 生成用例规范

- C 测试：必须 `#include "../lib/lib_test.h"`，使用 `TEST_ASSERT`、`TEST_START`、`TEST_END` 宏
- Shell 测试：必须 `source "../lib/lib_test.sh"`，使用 `assert_eq`、`assert_ok`、`test_start`、`test_end`
- 每个文件 ≤ 5 个测试点，≤ 150 行
- 先写 `main()` 再写辅助函数，防止 LLM 截断
- 禁止 `TEST_ASSERT(1, ...)` 假通过

## 扩展测试类型

新增一种测试类型（如 `sec` 安全测试），只需两步：

1. 创建 `skills/sec/guide.md`（包含生成指南和典型场景）
2. 在 `constants.py` 的 `TEST_CATEGORIES` 字典中加一行

Designer、Reviewer 自动适配，无需改其他代码。

## 开发

### 代码质量

```bash
# lint 检查
.venv/bin/ruff check .

# 自动修复
.venv/bin/ruff check . --fix
```

### 状态恢复

中断后重跑会自动从 `state.json` 恢复：
- 已有 `interfaces.json` → 跳过 Analyzer
- 已有测试文件且无 feedback → 跳过 Designer
- `current_round` 记录当前轮次

### 日志

- 文件日志：`logs/caesar.log`（RotatingFileHandler，10MB × 5 备份）
- 控制台同步输出
- 实时查看：`tail -f logs/caesar.log`
