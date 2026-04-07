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
| **Analyzer** | tree-sitter + LLM 提取 API 接口 + CLI 工具检测 | `agents/analyzer.py` |
| **Designer** | 按接口生成 fun/abn 测试用例（`.c` 或 `.sh`） | `agents/designer.py` |
| **Reviewer** | 静态检查 + ShellCheck + LLM 代码审查 | `agents/reviewer.py` |
| **Runner** | Docker 容器内编译/执行测试 | `agents/runner.py` |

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
│   ├── analyzer.md          # Analyzer system prompt（API 接口提取）
│   ├── analyzer_cli.md      # Analyzer CLI prompt（命令行工具接口提取）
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

```mermaid
flowchart TD
    subgraph "阶段 1: 分析"
        A1["tree-sitter 结构化解析"]
        A2["LLM 提取 API 接口"]
        A3["detect_cli_tools — 找 main()"]
        A4["提取 getopt/long_options 片段"]
        A5["LLM 提取 CLI 接口"]
        A6["合并接口列表<br/>CLI 在前 · API 在后"]

        A1 --> A2
        A1 --> A3 --> A4 --> A5
        A2 --> A6
        A5 --> A6
    end

    subgraph "阶段 2: 逐接口闭环"
        B1["Designer 生成<br/>.c（API）或 .sh（CLI）"]
        B2["AutoFix 规则修复"]
        B3["Reviewer<br/>确定性检查 + LLM 审查"]
        B4{"通过?"}
        B5["Runner<br/>Docker 编译/执行"]
        B6{"通过?"}
        B7["✅ 完成"]
        B8["Designer 修复<br/>≤ 3 轮"]

        A6 --> B1 --> B2 --> B3 --> B4
        B4 -- "PASS" --> B5
        B4 -- "FAIL" --> B8
        B5 --> B6
        B6 -- "PASS" --> B7
        B6 -- "FAIL" --> B8
        B8 --> B2
    end
```

### 各阶段详述

**1. Analyzer（一次性）**

- tree-sitter 提取函数/结构体/宏 → LLM 语义分析 → `interfaces.json`
- 自动检测 CLI 工具（含 `main()` 的 .c 文件），从 `getopt`/`long_options` 提取选项定义
- 扫描项目自带测试覆盖（纯静态分析，0 LLM 调用），已覆盖接口跳过生成

**2. Designer（逐接口 × 逐类型 fun/abn）**

- 两阶段生成：先文本测试设计方案（`.md`），再可执行代码（`.c`/`.sh`）
- 精准上下文注入：目标 API 的签名、实现、调用示例、构造/析构器、类型定义
- Skill 指南：按类型加载 `skills/{type}/guide.md`

**3. Reviewer（确定性优先 + LLM 兜底）**

- 覆盖性检查：按接口名匹配文件名
- 静态检查：`bash -n` + ShellCheck + C 反模式检测 + 目标 API 调用检查 + 断言充分性
- LLM 代码逻辑审查（分批，确定性检查已拦截则跳过 LLM 节省 token）

**4. Runner（Docker 容器执行）**

- 自动推导 `-I`/`-l` 编译参数，安装依赖包
- C：clang 编译 → clang-tidy 自动修复 → 执行
- Shell：`bash file.sh` 直接执行

### API vs CLI 差异

| 环节 | API（C 库函数） | CLI（命令行工具） |
|------|----------|----------|
| **检测** | `.h` 中非 static 函数 | 含 `main()` 的 `.c` + getopt 调用 |
| **分析 prompt** | `analyzer.md` | `analyzer_cli.md` |
| **上下文注入** | 签名 + 实现 + 调用示例 | 跳过（注入 CLI 测试策略） |
| **输出文件** | `.c` | `.sh` |
| **编译** | clang + 链接系统库 | 无 |
| **执行** | `./binary` | `bash file.sh` |
| **容器依赖** | `xxx-devel` 包 | 二进制包本身 |

> **设计原则**: 只在 Analyzer 和 Designer 生成阶段区分 API/CLI；Reviewer、Runner、Orchestrator 通过文件扩展名（`.c`/`.sh`）自动分流，新增接口类型无需改下游代码。

## 生成用例规范

- C 测试：必须 `#include "../lib/lib_test.h"`，使用 `TEST_ASSERT`、`TEST_START`、`TEST_END` 宏
- Shell 测试：必须 `source "../lib/lib_test.sh"`，使用 `assert_eq`、`assert_succ`、`assert_fail`、`test_start`、`test_end`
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
