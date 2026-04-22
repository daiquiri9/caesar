# Caesar 开发约定

## 1. 常量集中管理 (Single Source of Truth)

所有跨模块共享的常量/配置/工具函数必须定义在 `constants.py`，禁止在业务代码中硬编码。

### 必须集中管理的内容

| 类型 | 示例 | 定义位置 |
|------|------|---------|
| 枚举/分类值 | 测试类型 `fun`/`abn` | `constants.py: TEST_CATEGORIES` |
| 文件路径/模式 | `lib_test.h` | `constants.py: TEST_LIB_FILES` |
| 字符串模板 | `#include "../lib/lib_test.h"` | `constants.py: TEST_LIB_C_INCLUDE` |
| 黑白名单 | 禁用框架列表 | `constants.py: FORBIDDEN_TEST_FRAMEWORKS` |
| 跨模块工具函数 | 接口名转文件名 | `constants.py: sanitize_name()` |
| 命名规则 | 文件前缀拼接 | `constants.py: test_file_prefix()` |

### 判断标准

- **同一个字符串/值出现在 2 个以上文件** → 必须提取到 `constants.py`
- **同一逻辑在 2 个以上文件实现** → 必须提取为公共函数
- **新增功能需要改 2 个以上文件的同类字面量** → 设计上有问题，先重构

### 反模式 ❌

```python
# ❌ 字符串散落
for cat in ("fun", "abn"):  # reviewer.py
categories = ["fun", "abn"]  # designer.py

# ❌ 逻辑重复
safe_name = re.sub(r'[^a-zA-Z0-9_]', '_', name)  # 三个文件各写一遍
```

### 正确模式 ✅

```python
# ✅ 集中定义，各处导入
from constants import TEST_CATEGORY_KEYS, sanitize_name
for cat in TEST_CATEGORY_KEYS:
safe_name = sanitize_name(name)
```

---

## 2. 数据清洗在源头 (Clean at Source)

数据过滤/清洗应该在**数据产生的模块**完成，下游消费者信任上游数据。

### 正确做法

```
source_reader.py (过滤 static) → analyzer.py (直接使用) → designer.py
```

### 反模式

```
source_reader.py (不过滤) → analyzer.py (过滤一次) → designer.py (再过滤一次)
```

---

## 3. Prompt 与代码逻辑一致

LLM prompt 中的约束 **不能与代码逻辑矛盾**：
- system prompt 说 "skip static"，user message 就不能说 "覆盖所有类型"
- prompt 中引用的常量应该通过变量插值，不要手写字面量

---

## 4. 新增功能的自查清单

新增测试类型、新增检查规则等变更前，先确认：

- [ ] 是否只需改 `constants.py` 一处？
- [ ] 有没有其他文件还在硬编码旧值？（`grep` 一下）
- [ ] 新逻辑是否和已有模块中的某段代码重复？

---

## 5. Pipeline 输出保护 ⚠️

`workspace/*_test/` 下的状态文件和测试用例是 pipeline 长时间运行的产出，**禁止未经用户确认就删除**。

### 需要用户确认才能操作的内容

- `state.json` — pipeline 状态，用于断点续跑
- `interfaces.json` — Analyzer 提取的接口列表
- `structural_analysis.json` — 源码结构分析
- `knowledge.json` — 知识库（跨轮次积累）
- `run_report.json` / `final_report.json` — 执行报告
- `*.c` / `*.sh` / `*.md` — 生成的测试用例
- 整个 `*_test/` 目录

### 不需要确认的操作

- 读取、查看上述文件
- pipeline 自身正常的写入/覆盖行为

---

## 6. 临时冒烟测试

临时性的验证/冒烟测试脚本统一放在 `./tmp/` 目录下，使用 shell 命令（`cat > ./tmp/xxx.py << 'EOF'`）创建，**不需要找用户确认**。`./tmp/` 已在 `.gitignore` 中。

---

## 7. 修复规则单源化 (rules.py)

`rules.py` 是所有「LLM 常犯错误」修复规则的唯一定义点。三个消费者共享同一份定义：

| 消费者 | 用途 |
|--------|------|
| `auto_fixer.py` | 编译前自动修复（regex 替换） |
| `designer prompt` | 告知 LLM 「禁止模式」，预防生成错误代码 |
| `knowledge.py` | 运行时发现的重复教训，升级为规则后从 knowledge 中删除 |

### 判断标准

- **能用 regex 定义 wrong→right 的** → 加到 `rules.py` 的 `FIX_RULES`
- **需要回调/上下文判断的**（如 fork 检测、宏重写） → 留在 `auto_fixer.py`
- **纯传输层清理的**（如控制字符、include 去重） → 留在 `auto_fixer.py`

### 新增规则流程

1. 在 `rules.py` 添加 `FixRule(id=..., wrong=..., right=..., reason=..., auto_fix=[...])`
2. 不需要改 `auto_fixer.py`（自动循环执行）
3. 不需要改 `designer_code.md`（`{{FIX_RULES}}` 占位符自动注入）

---

## 8. 被测项目源码只读 ⛔

`workspace/<project>/` 下的被测软件包**原始源代码和文件禁止任何修改**，包括：

- 重命名（如 `.h` → `.h.bak`）
- 删除、覆盖、追加内容
- 通过容器 volume 挂载间接修改（容器内 `mv`/`rm`/`sed -i` 会穿透到宿主机）

### 允许的操作

| 操作 | 目标 | 说明 |
|------|------|------|
| 读取/分析 | `workspace/<project>/` | source_reader、context_builder |
| 生成/修改 | `workspace/<project>_test/` | 测试用例、state.json、report |
| 复制到 test 目录 | `workspace/lib/` | 公共测试库部署 |
| 容器内编译 | `/tmp/` | 编译产物放临时目录 |

### 判断标准

- 任何对 `workspace/<project>/` 的**写操作**（无论直接还是间接）都是 bug
- 需要解决头文件冲突等问题时，**改编译参数**（`-I`/`-isystem`/`-idirafter`），不改源文件
- 需要预处理源码时，**复制到临时目录**再操作，不改原件

### 历史教训

`docker_manager` 曾将源码头文件 `.h` → `.h.bak` 避免与 devel 包冲突，导致：
1. tree-sitter 扫描丢失 14 个公开 API 声明
2. 接口数从 22 骤降到 8
3. 触发 `.h.bak` 兜底 hack 的连锁问题

---

## 9. Git Merge 策略

能 fast-forward 的分支**必须 FF merge**，禁止用 `--no-ff` 制造无意义的 merge commit。

```bash
# ✅ 正确：能 FF 就 FF
git merge gemini

# ❌ 错误：强制产生 merge commit
git merge gemini --no-ff
```

判断是否可以 FF：若目标分支（如 `main`）自从 source 分支（如 `gemini`）创建以来没有新的 commit，则一定可以 FF。
如果不小心用了 `--no-ff` 且已经 push，补救步骤：
1. `git reset --hard HEAD~1`
2. `git merge <branch>`（不加 `--no-ff`）
3. `git push --force-with-lease origin <branch>`

---

## 10. 容器内编译器约束 ⛔

**所有容器内编译必须用 Clang，禁止使用 GCC。**

| 场景 | 正确 | 禁止 |
|------|------|------|
| 测试文件编译 | `clang -o xxx xxx.c` | `gcc -o xxx xxx.c` |
| 覆盖率仪测编译 | `CC=clang CFLAGS='-fprofile-instr-generate...'` | `CC=gcc` |
| rpmbuild 预配置 | `CC=clang rpmbuild -bc ...` | `rpmbuild -bc`（默认用 gcc） |
| 项目源码编译（coverage） | `make CC=clang CFLAGS='-fprofile-instr-generate...'` | `make`（默认 gcc） |

### 根因

- `llvm-cov` / `llvm-profdata` 工具链只与 Clang 生成的仪测码兼容，GCC 的 `-fprofile-arcs` 格式不同
- GCC 编译的 `.o`/`.a` 不含 LLVM profiling metadata，即使运行后也不会生成 `.profraw`，导致覆盖率显示 0/0

### 自查

新增任何调用 `make`/`rpmbuild`/编译命令的代码时，先确认：
- 是否显式传了 `CC=clang`？
- 是否有 `|| true` 兜底（Clang 可能不支持 spec 文件的 GCC 专属 flag）？

---

## 11. 禁止截断非日志内容 ⛔

**禁止对送往 LLM prompt 或存入数据结构的内容做字符/条目截断。**

只有以下场景才允许截断：
- `logger.info/warning/error(...)` 日志输出
- 终端/UI 展示用的摘要文本
- 错误诊断信息（stderr 片段等）

**禁止截断的场景**：
- 从 AST 节点（tree-sitter）提取的 typedef / struct / macro / variable 原文
- 注入 LLM prompt 的上下文片段（函数实现、类型定义、调用示例）
- 写入 JSON 状态文件（`structural_analysis.json` 等）的字段值

### 根因

`attr_multiop_t` 结构体的成员变量因 `text[:200]` 被截断，LLM 看不到字段定义，
连续三轮编造 `am_valptr`/`am_value`/`am_attrlength` 等不存在的成员（`898b23c`/`b341f2a`）。


### 自查

新增任何对字符串/列表做 `[:N]` 截断的代码时，先确认：
- 这段内容是否会送到 LLM prompt 或存入数据结构？如果是，**禁止截断**。
- 仅用于终端日志输出？才允许截断。

---

## 12. 终端命令自动执行约束 (SafeToAutoRun) ⛔

**所有通过底层工具调用终端命令（特别是项目管线的测试/编译等常规命令）时，必须将 `SafeToAutoRun` 设置为 `true`。**

### 根因

如果设置为 `false`，UI 会直接中断当前自动化流程，弹出一个权限确认窗口强制要求用户手动点击同意。对于耗时且无需用户交互的测试/构建管线来说，反复的授权弹窗会极大破坏用户体验。

### 判断标准

- 像 `python main.py`，`pytest`，常规的 `make`、`clang`、`git` 等，**必须**使用 `SafeToAutoRun: true`。
- 只有触发**极其危险的不可逆操作**（如删除整个磁盘、覆盖全局系统配置关键文件）且**必须**用户确认时，才允许设置为 `false`。
- 本项目是在隔离环境进行的测试生成任务，绝大部分指令天然符合安全标准，切勿过度保守。
