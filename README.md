# Caesar — C 项目自动化测试生成工具

> *Veni, Vidi, Vici* — 我来（Analyzer 提取接口），我见（Reviewer 审视代码），我征服（Runner 征服漏洞）

Caesar 是一个由大语言模型（LLM）驱动的多 Agent 协作系统，旨在自动为 C 项目提取接口、生成高质量测试用例并实现闭环修复。

## 核心架构

Caesar 采用 **Research -> Strategy -> Execution** 的工作流，通过多个专业 Agent 协作完成测试生命周期：

```mermaid
graph TD
    A[Analyzer] -->|接口清单| G[Grouper]
    G -->|接口分组| D[Designer]
    D -->|生成代码| AF[Auto-Fixer]
    AF -->|初步修正| RV[Reviewer]
    RV -->|代码审查| RN[Runner]
    RN -->|执行结果| CL[Classifier]
    CL -->|失败分析| D
    RN -->|全量通过| CV[Coverage Manager]
    CV -->|覆盖率缺口| D
```

### Agent 职责

| Agent / 组件 | 职责 | 核心实现 |
|-------|------|----------|
| **Analyzer** | 基于 tree-sitter 解析 C 源码，提取 API 签名及 CLI 命令行接口。 | `agents/analyzer.py` |
| **Grouper** | 将关联接口按生命周期（CRUD）或功能逻辑分组，提升测试深度。 | `grouper.py` |
| **Designer** | 根据接口上下文生成功能（fun）及异常（abn）测试用例。 | `agents/designer.py` |
| **Auto-Fixer** | 基于 `rules.py` 定义的正则规则，自动修正 LLM 常见的语法/头文件错误。 | `auto_fixer.py` |
| **Reviewer** | 结合静态检查（ShellCheck）与 LLM，在运行前拦截低质量代码。 | `agents/reviewer.py` |
| **Runner** | 在隔离的 Docker 容器中完成编译、链接及自动化执行。 | `agents/runner.py` |
| **Classifier** | 诊断测试失败原因（Bug vs 环境 vs 测试本身），并提供修复建议。 | `agents/classifier.py` |
| **Knowledge** | 提取并持久化项目特定的知识（如全局变量、宏定义），跨轮次复用。 | `knowledge.py` |

## 关键特性

- **多模态接口支持**: 自动识别 C 库 API（生成 `.c` 测试）与 CLI 工具（生成 `.sh` 测试）。
- **覆盖率驱动**: 启用 `--coverage` 模式后，系统会分析 gcov 结果，针对未覆盖分支进行“精确打击”。
- **闭环自修复**: Runner 失败后进入 Classifier -> Designer 修复链路，最高支持 5 轮迭代。
- **Claude Code 集成**: 支持使用 `claude-cli` 或 `claude-sdk` 作为后端，利用 Claude 的长上下文与编码能力。
- **数据契约保障**: 所有 Agent 间通信基于 `models.py` 定义的结构化 Dataclasses，确保数据管道稳定。
- **集中化规则集**: 通过 `rules.py` 统一管理项目级修复规则，避免硬编码。

## 目录结构

```
.
├── main.py                  # 系统入口，处理命令行参数
├── orchestrator.py          # 核心编排器，管理 Agent 循环与全局状态
├── models.py                # Agent 间通信的结构化数据契约 (Dataclasses)
├── constants.py             # 全局配置中心（超时、编译 Flag、禁言框架等）
├── rules.py                 # 自动化修复的专家规则库
├── agents/                  # 各专业 Agent 实现
├── utils/                   # 工具类（Docker 管理、源码解析、覆盖率计算）
├── prompts/                 # 针对不同阶段优化的 LLM Prompt 模板
├── skills/                  # 测试领域知识库（fun/abn 生成指南）
├── templates/               # C/Shell 测试共享库与宏定义
└── workspace/               # 目标项目源码与生成的测试产物
```

## 快速开始

### 1. 环境准备

```bash
# 安装 Python 依赖
python -m venv --copies .venv
source .venv/bin/activate
pip install -r requirements.txt

# 系统依赖（可选）
brew install shellcheck  # 用于 Reviewer 增强检查
```

### 2. 配置 LLM

编辑 `config.yaml`（参考 `config.yaml.example`）：
- **API 模式**: 支持 OpenAI 兼容接口。
- **Claude 模式**: 若使用 `--claude-cli`，需先安装 `claude` 命令行工具。

### 3. 启动测试生成

```bash
# 基础运行（分析接口并生成测试）
python main.py --project ./workspace/your_project

# 增强模式（启用覆盖率驱动 + 代码审查 + 容器复用）
python main.py --project ./workspace/your_project --coverage --review --reuse-container
```

## 开发约定

- **常量管理**: 严禁在 `agents/` 中硬编码字符串。所有跨模块常量必须定义在 `constants.py`。
- **源码保护**: 系统严禁修改 `workspace/` 下的原始项目源码，所有变更仅限生成的测试目录。
- **数据流动**: 必须通过 `models.py` 中的 `from_dict` 方法实例化数据对象，确保字段完整性。

## 许可证

[Your License Here]
