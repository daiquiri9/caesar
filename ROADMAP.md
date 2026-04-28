# Caesar 路线图

## 已支持

### 1. 用户空间 C 库 (API-based)
- **多层接口提取**: 基于 tree-sitter 自动解析 `.h` 声明，过滤 static/hidden 接口。
- **结构化上下文**: 自动追溯自定义类型（struct/enum）定义、宏常量及项目内真实的调用示例（Grep-based Context）。
- **生命周期分组**: 自动识别 CRUD 关联接口并聚合成测试单元。
- **闭环修复**: 编译/执行失败后进入 Classifier 归因并由 Designer 定向修复。

### 2. 命令行工具 (CLI-based)
- **静态提取**: 识别 `main()` 函数、解析 `getopt`/`getopt_long` 定义的选项与子命令。
- **动态探测**: 自动执行 `--help` 抓取 usage 文本辅助生成。
- **Shell 测试框架**: 生成基于 `lib_test.sh` 的规范脚本，支持断言、超时隔离与崩溃诊断。

### 3. 质量与诊断 (Quality & Diagnostics)
- **ASan 集成**: 自动开启 AddressSanitizer 检测内存泄漏、堆栈溢出。
- **双层崩溃捕获**: 结合 `signal handler` 堆栈打印与 `LIBC_FATAL_STDERR_=1`。
- **缺陷定责 Agent**: Classifier Agent 自动区分“测试用例写错”与“发现源码 Bug”。

### 4. 覆盖率驱动 (Coverage-driven)
- **OE 源码支持**: 自动处理 src.rpm，执行 `rpmbuild -bp` 准备带补丁的插桩环境。
- **精确打击**: 分析未覆盖分支，定向生成针对性用例以弥补覆盖率缺口。

---

## 待支持 (Future Works)

### 1. 内核驱动/模块类项目
- **挑战**: 依赖 `<linux/*.h>` 且需要特定的内核构建环境（`make -C /lib/modules/...`）。
- **方案**: 识别 `ioctl` handler 和 `sysfs` 属性，在带内核头的专有容器或 VM 中编译，通过用户空间程序调用设备节点进行测试。

### 2. 跨文件逻辑追踪
- **现状**: 目前上下文提取主要局限于头文件和同名 `.c` 文件的简单 Grep。
- **优化**: 引入静态分析索引（如 clangd-index 或 global），实现真正的跨文件符号追溯，解决复杂对象初始化问题。

### 3. 多端点模型协同
- **方案**: 引入“模型投票”或“专家模型分工”（例如 DeepSeek 用于逻辑分析，Claude 用于编码实现），进一步提升首次生成通过率。
