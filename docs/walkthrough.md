# ctest-gen 实现总结

## 完成内容

基于 Python 实现了完整的 C 项目自动化测试生成工具，包含 4 个 LLM 驱动的 Agent 闭环协作。

## 项目结构

```
ctest/
├── config.yaml              # LLM API + 运行参数配置
├── main.py                   # CLI 入口 (--project / --config)
├── orchestrator.py           # Agent 循环调度 + 状态管理
├── llm_client.py             # OpenAI 兼容 API 客户端
├── agents/
│   ├── analyzer.py           # tree-sitter + LLM 接口提取
│   ├── designer.py           # 测试用例生成（fun/abn/sec）
│   ├── reviewer.py           # 3 阶段审查（覆盖性/语法/逻辑）
│   └── runner.py             # Docker 容器编译执行
├── prompts/                  # 各 Agent 的 system prompt
│   ├── analyzer.md
│   ├── designer.md
│   ├── reviewer_text.md
│   └── reviewer_code.md
├── utils/
│   ├── source_reader.py      # tree-sitter C 解析 + 文件遍历
│   ├── docker_manager.py     # Docker 镜像/容器管理
│   └── report.py             # 覆盖率和执行报告
├── Dockerfile.oetest         # 基础镜像（通用工具链）
└── requirements.txt          # Python 依赖
```

## Agent 工作流

```
Analyzer (一次)
    ↓
┌→ Designer → Reviewer → Runner ─┐
│                                  │
│   (失败则回到 Designer，         │
│    最多 20 轮)                   │
└──────────────────────────────────┘
```

## 关键设计决策

| 决策 | 说明 |
|------|------|
| **tree-sitter 解析** | 结构化提取函数签名、结构体、宏等，减少 LLM 负担 |
| **自定义测试框架** | 不依赖任何第三方测试库，内嵌轻量 `TEST_ASSERT` 宏 |
| **clang 工具链** | 容器内使用 clang+llvm 编译 |
| **基础镜像分层** | Dockerfile 只装通用工具链，项目特定依赖由 runner 动态追加 |
| **状态持久化** | `state.json` 支持断点续跑 |

## 验证结果

- ✅ 全部 10 个 Python 文件通过 `py_compile` 语法检查
- ✅ 所有 pip 依赖可正常解析安装
- ⏳ 端到端测试需用户配置 `config.yaml` 中的 LLM API 后运行

## 使用方法

```bash
# 1. 安装依赖
pip install -r requirements.txt

# 2. 编辑配置文件，填入 LLM API 地址和密钥
vim config.yaml

# 3. 运行
python main.py --project ./workspace/sudo --config config.yaml
```

生成的测试用例将输出到 `./workspace/sudo_test/` 目录。
