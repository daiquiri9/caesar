# Caesar Pipeline 流程详解

## 1. 宏观流程 (Top-level Workflow)

Caesar 采用“单次分析 + 分组迭代 + 全量验证 + 覆盖率补充”的策略。

```mermaid
graph TD
    Start((开始)) --> Analyzer[Analyzer: 提取接口/CLI]
    Analyzer --> Grouper[Grouper: 逻辑分组]
    Grouper --> LoopStart{开始组迭代}
    
    subgraph "组内闭环 (Per-Group Loop)"
        LoopStart --> Designer[Designer: 生成设计与代码]
        Designer --> AutoFix[Auto-Fix: 规则修复]
        AutoFix --> Reviewer[Reviewer: 静态检查+LLM审查]
        Reviewer -- Pass --> Runner[Runner: 容器执行]
        Reviewer -- Fail --> Designer
        Runner -- Fail --> Classifier[Classifier: 失败归因]
        Classifier --> Designer
    end
    
    Runner -- Group Pass --> NextGroup{所有组完成?}
    NextGroup -- No --> LoopStart
    NextGroup -- Yes --> FinalVerify[Final Runner: 全量集成验证]
    
    FinalVerify -- Fail --> FinalFix[全量回环修复]
    FinalVerify -- Pass --> Coverage[Coverage: 覆盖率分析]
    
    Coverage -- 有缺口 --> TargetedGen[Designer: 精确打击未覆盖分支]
    TargetedGen --> FinalVerify
    Coverage -- 满意 --> End((结束))
```

---

## 2. 核心阶段详解

### 2.1 Analyzer (初始化阶段)
- **C API**: 基于 tree-sitter 解析 `.h`，提取函数签名、注释说明。
- **CLI**: 检测 `main` 函数、`getopt` 调用，甚至自动执行 `--help` 获取用法。
- **产物**: `interfaces.json` (InterfaceCatalog)。

### 2.2 Grouper (策略阶段)
- **逻辑**: 避免孤立测试单个函数。LLM 将有关联的接口（如 `open/read/write/close`）聚合成组。
- **优势**: 提高测试用例的业务深度，减少冗余的初始化代码。

### 2.3 Designer (生成阶段)
- **多模态**: C 接口生成 `.c` (基于 lib_test.h)，CLI 接口生成 `.sh` (基于 lib_test.sh)。
- **上下文注入**: 利用 `Knowledge` 模块注入项目特定的宏、全局变量定义及调用示例。
- **两步走**: 
    1. 生成 `test_*.md` (Text Design)
    2. 生成 `test_*.c/sh` (Implementation)

### 2.4 Auto-Fixer (快速修正)
- **原理**: 不消耗 Token，基于 `rules.py` 的正则规则库。
- **任务**: 修复 LLM 常犯的低级错误（如遗漏 `<sys/types.h>`、错误的宏语法等）。

### 2.5 Reviewer (拦截阶段)
- **确定性检查 (0 Token)**: 
    - 语法检查 (`bash -n`)
    - 静态分析 (`shellcheck`)
    - 模板一致性（是否包含必要的宏和头文件）
- **LLM 审查**: 仅在静态检查通过后触发，关注逻辑错误、资源泄露。

### 2.6 Runner & Classifier (执行与反馈)
- **隔离环境**: Docker 容器内编译与执行，支持 ASan/UBSan 崩溃诊断。
- **Classifier (归因)**: 当测试失败时，LLM 分析日志判断：
    - **Test Issue**: 测试脚本写错了 -> 返回 Designer 修复。
    - **Environment Issue**: 缺少依赖库 -> 记录到环境配置。
    - **Potential Bug**: 发现源码漏洞 -> 标记并记录。

---

## 3. 覆盖率驱动 (Precision Strike)

当全量测试通过后，系统进入覆盖率优化模式：
1. **收集**: 执行 `llvm-cov` / `gcov` 获取行、分支覆盖率。
2. **分析**: 识别已通过测试未覆盖的代码段（Dead Code / Rare Paths）。
3. **定向生成**: Designer 接收未覆盖代码段作为 Context，专门针对这些路径编写用例。

---

## 4. 数据契约 (Data Contracts)

所有 Agent 间通过 `models.py` 定义的 Dataclasses 交换数据：

| 数据对象 | 生产者 | 消费者 | 说明 |
|----------|--------|--------|------|
| `InterfaceCatalog` | Analyzer | Grouper/Designer | 项目全量接口视图 |
| `InterfaceGroup` | Grouper | Designer | 测试逻辑单元 |
| `TestFileInfo` | Designer | Reviewer/Runner | 生成的文件元数据 |
| `ReviewReport` | Reviewer | Designer/Runner | 审查发现的问题列表 |
| `RunReport` | Runner | Classifier | 执行结果与错误日志 |
| `Knowledge` | Knowledge | Designer | 项目特定知识（宏、类型） |

---

## 5. 状态恢复 (Checkpoints)

系统在 `workspace/[project]_test/state.json` 中实时持久化状态：
- **已完成的分组**: `completed_groups`
- **当前轮次**: `current_round`
- **历史反馈**: 记录每轮的失败原因，避免 Designer 重蹈覆辙。

中断后只需重新运行 `main.py`，Orchestrator 会自动从最后一个 Checkpoint 恢复。
