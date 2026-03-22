# C 项目自动化测试生成工具（ctest-gen）

基于 Python 实现的自动化测试生成工具，通过 LLM 驱动的 4 个 Agent（analyzer → designer → reviewer → runner）闭环协作，自动为 C 项目提取对外接口并生成全量测试用例，在 openEuler 容器内编译执行直到全部通过。

- **LLM API**：OpenAI 兼容格式（`/v1/chat/completions`）
- **代码分析**：tree-sitter 结构化解析 + LLM 语义理解
- **编译工具链**：clang + llvm
- **测试目标**：直接使用 workspace/sudo 源码验证

## 项目目录结构

```
ctest/
├── config.yaml              # LLM API 配置 + 运行参数
├── main.py                   # 入口：解析参数 → 启动 orchestrator
├── orchestrator.py           # 主控：调度 agent 循环，状态管理
├── llm_client.py             # LLM 客户端：封装 API 调用
├── agents/
│   ├── __init__.py
│   ├── analyzer.py           # 接口提取 agent
│   ├── designer.py           # 测试用例生成 agent
│   ├── reviewer.py           # 用例审查 agent
│   └── runner.py             # 容器编译执行 agent
├── prompts/
│   ├── analyzer.md           # analyzer 的 system prompt
│   ├── designer.md           # designer 的 system prompt
│   ├── reviewer_text.md      # reviewer 覆盖性审查 prompt
│   └── reviewer_code.md      # reviewer 代码审查 prompt
├── utils/
│   ├── __init__.py
│   ├── source_reader.py      # 源码读取与预处理
│   ├── docker_manager.py     # Docker 镜像构建与容器管理
│   └── report.py             # 报告生成
├── Dockerfile.oetest         # 测试容器镜像定义
└── requirements.txt          # Python 依赖
```

## Proposed Changes

### 1. 配置与入口

---

#### [NEW] [config.yaml](file:///Users/air9/Documents/work/ctest/config.yaml)

LLM API 和运行参数配置：

```yaml
llm:
  api_url: "http://your-internal-api/v1/chat/completions"
  api_key: "your-api-key"
  model: "your-model-name"
  temperature: 0.3
  max_tokens: 16384        # 输出 token 上限，模型支持 200k 上下文

runner:
  base_image: "openeuler:24.03-lts-sp1"
  test_image: "oetest:latest"
  max_rounds: 20           # 最大迭代轮次

logging:
  level: "INFO"
  dir: "logs"
```

#### [NEW] [main.py](file:///Users/air9/Documents/work/ctest/main.py)

CLI 入口，使用 `argparse`：

```
python main.py --project ./workspace/sudo --config config.yaml
```

- 解析参数，加载配置
- 调用 `orchestrator.run(project_path, config)`

#### [NEW] [requirements.txt](file:///Users/air9/Documents/work/ctest/requirements.txt)

```
requests
pyyaml
docker
tree-sitter==0.24.0
tree-sitter-c==0.23.5
```

---

### 2. LLM 客户端

---

#### [NEW] [llm_client.py](file:///Users/air9/Documents/work/ctest/llm_client.py)

封装 LLM API 调用，兼容 OpenAI Chat Completions 格式：

- `class LLMClient`
  - `__init__(config)` — 从配置初始化 api_url / api_key / model
  - `chat(messages: list[dict], temperature=None) -> str` — 发送 messages，返回 assistant 回复文本
  - 内置重试机制（3 次），超时处理
  - 记录每次请求的 token 用量到日志

---

### 3. 工具模块

---

#### [NEW] [utils/source_reader.py](file:///Users/air9/Documents/work/ctest/utils/source_reader.py)

源码读取与预处理（tree-sitter + 文件遍历）：

- `read_project(project_path) -> dict` — 遍历项目所有 `.c`/`.h`/`Makefile`/`configure`/`CMakeLists.txt` 文件
- `parse_c_file(filepath) -> list[dict]` — 用 tree-sitter C parser 提取函数签名、结构体、宏定义、全局变量
- `extract_interfaces_structural(project_path) -> dict` — 聚合所有 .c/.h 的结构化信息（函数名、参数、返回类型、注释）
- 返回结构化数据供 analyzer agent 参考，减少 LLM 负担
- 对大文件截断（每文件最多 800 行），优先读取入口文件（main.c, *.h）

#### [NEW] [utils/docker_manager.py](file:///Users/air9/Documents/work/ctest/utils/docker_manager.py)

Docker 管理：

- `class DockerManager`
  - `build_image(dockerfile_path, tag)` — 构建测试镜像
  - `run_tests(test_dir, commands) -> RunResult` — 挂载用例目录，在容器内执行编译+运行
  - `RunResult` 包含：exit_code, stdout, stderr, duration

#### [NEW] [utils/report.py](file:///Users/air9/Documents/work/ctest/utils/report.py)

报告生成：

- `generate_coverage_report(interfaces, test_cases) -> str` — 接口覆盖率
- `generate_run_report(results) -> str` — 执行结果汇总

---

### 4. Agent 实现

---

#### [NEW] [agents/analyzer.py](file:///Users/air9/Documents/work/ctest/agents/analyzer.py)

**Analyzer Agent — 接口提取**

输入：项目源码
输出：`interfaces.json`（结构化接口清单）

流程：
1. 用 `source_reader.extract_interfaces_structural()` 做 tree-sitter 结构化解析，提取函数签名、宏、结构体等
2. 将结构化数据 + 关键源文件内容发给 LLM，prompt 要求识别对外接口（CLI/API/config/ioctl/procfs）
3. LLM 返回 JSON 格式的接口清单（tree-sitter 结果作为辅助校验）
4. 解析并保存到 `[proj]_test/interfaces.json`

接口清单结构：
```json
{
  "project": "sudo",
  "interfaces": [
    {
      "type": "cli",
      "name": "sudo",
      "subcommands": [],
      "args": ["-u user", "-i", "-l", "-k", ...],
      "description": "execute a command as another user"
    },
    {
      "type": "config",
      "name": "sudoers",
      "path": "/etc/sudoers",
      "key_directives": ["Defaults", "User_Alias", ...]
    }
  ]
}
```

#### [NEW] [agents/designer.py](file:///Users/air9/Documents/work/ctest/agents/designer.py)

**Designer Agent — 用例生成**

输入：`interfaces.json` + 源码（可选） + reviewer/runner 反馈（如有）
输出：在 `[proj]_test/` 下生成测试文件

流程：
1. 读取接口清单
2. 对每个接口，调用 LLM 生成 3 类用例（fun / abn / sec）
3. 每类用例生成：
   - 文本用例 `test_[proj]_[fun|abn|sec].001.md`
   - 自动化用例 `test_[proj]_[fun|abn|sec].001.c` 或 `.sh`（一一对应）
4. 如果收到 reviewer/runner 反馈，只重新生成有问题的用例

文本用例格式（markdown）：
```markdown
# 测试用例：test_sudo_fun.001
## 测试目标
sudo -u 指定用户执行命令
## 前置条件
- 系统中存在 testuser 用户
## 测试步骤
1. 执行 `sudo -u testuser whoami`
2. 检查输出是否为 "testuser"
## 预期结果
- 命令成功执行，返回码 0
- 输出为 "testuser"
## 用例类型
功能测试 (fun)
```

#### [NEW] [agents/reviewer.py](file:///Users/air9/Documents/work/ctest/agents/reviewer.py)

**Reviewer Agent — 用例审查**

输入：`interfaces.json` + 生成的测试文件
输出：审查报告（pass / 问题列表）

两阶段审查：
1. **覆盖性检查**（LLM）：对照接口清单，检查每个接口是否都有 fun/abn/sec 用例
2. **代码质量检查**：
   - `.c` 文件：调用 `clang -fsyntax-only` 做语法检查（在容器内）
   - `.sh` 文件：调用 `bash -n` 做语法检查
   - LLM 辅助检查逻辑错误

审查结果结构：
```json
{
  "status": "fail",
  "issues": [
    {
      "file": "test_sudo_abn.003.c",
      "type": "syntax_error",
      "detail": "missing semicolon at line 42"
    },
    {
      "type": "coverage_gap",
      "interface": "visudo -c",
      "missing": ["abn", "sec"]
    }
  ]
}
```

#### [NEW] [agents/runner.py](file:///Users/air9/Documents/work/ctest/agents/runner.py)

**Runner Agent — 编译执行**

输入：`[proj]_test/` 目录
输出：执行报告

流程：
1. 首次运行时，分析测试文件中的 `#include` 和依赖，调用 LLM 生成 Dockerfile
2. 基于 `openeuler:24.03-lts-sp1` 构建 `oetest` 镜像（Dockerfile 缓存，不重复 build）
3. 挂载 `[proj]_test/` 到容器 `/tests/`
4. 在容器内：
   - 编译所有 `.c` 文件：`clang -o test_xxx test_xxx.c -Wall -Werror`
   - 执行所有测试：先 `.c` 编译产物，再 `.sh` 脚本
5. 收集每个用例的 exit_code / stdout / stderr
6. 生成执行报告，标记失败用例

---

### 5. 主控制器

---

#### [NEW] [orchestrator.py](file:///Users/air9/Documents/work/ctest/orchestrator.py)

Agent 循环调度：

```python
def run(project_path, config):
    # 1. Analyzer（仅执行一次）
    interfaces = analyzer.run(project_path)
    
    for round in range(1, max_rounds + 1):
        log(f"=== Round {round} ===")
        
        # 2. Designer
        designer.run(interfaces, feedback=prev_feedback)
        
        # 3. Reviewer
        review = reviewer.run(interfaces, test_dir)
        if review has issues:
            prev_feedback = review.issues
            continue  # 回到 designer
        
        # 4. Runner
        result = runner.run(test_dir)
        if result has failures:
            prev_feedback = result.failures
            continue  # 回到 designer
        
        # 全部通过
        report.generate_final(interfaces, result)
        break
    else:
        log("达到最大轮次，生成问题报告")
        report.generate_issue_report(...)
```

状态管理：每轮保存 `state.json` 到 `[proj]_test/`，记录当前轮次、各用例状态，支持断点续跑。

---

### 6. Prompt 文件

---

#### [NEW] [prompts/analyzer.md](file:///Users/air9/Documents/work/ctest/prompts/analyzer.md)

Analyzer 的 system prompt，指导 LLM 如何从 C 源码中提取接口（CLI、API、config、ioctl、procfs 等）。

#### [NEW] [prompts/designer.md](file:///Users/air9/Documents/work/ctest/prompts/designer.md)

Designer 的 system prompt，指导 LLM 生成 fun/abn/sec 三类测试用例，包含文本和自动化代码。

#### [NEW] [prompts/reviewer_text.md](file:///Users/air9/Documents/work/ctest/prompts/reviewer_text.md)

Reviewer 覆盖性审查 prompt，对照接口清单检查用例完整性。

#### [NEW] [prompts/reviewer_code.md](file:///Users/air9/Documents/work/ctest/prompts/reviewer_code.md)

Reviewer 代码审查 prompt，专注于自动化用例的代码质量。

---

### 7. 容器镜像

---

#### [NEW] [Dockerfile.oetest](file:///Users/air9/Documents/work/ctest/Dockerfile.oetest)

基础测试镜像模版（runner 会根据具体项目依赖动态生成最终 Dockerfile）：

```dockerfile
FROM openeuler:24.03-lts-sp1
RUN yum install -y clang llvm make sudo pam-devel \
    && yum clean all
WORKDIR /tests
```

---

## Verification Plan

### 自动化验证

1. **单元测试**：暂不设计独立单元测试，因为核心逻辑依赖 LLM 输出，适合端到端验证
2. **端到端测试**：直接用 workspace 下已有的 sudo 源码运行完整流程：
   ```bash
   python main.py --project ./workspace/sudo --config config.yaml
   ```
   验证：
   - `sudo_test/` 目录被正确创建
   - `interfaces.json` 包含提取到的接口（sudo CLI、visudo、sudoers 配置等）
   - 生成了 fun/abn/sec 三类用例文件
   - 文本用例和自动化用例一一对应
   - 容器内 clang 编译和执行通过

### 手动验证

1. 人工检查 sudo 接口提取是否全面（CLI 参数、配置指令、PAM 集成等）
2. 人工审查生成的用例是否有意义
3. 检查容器是否正确构建和清理
