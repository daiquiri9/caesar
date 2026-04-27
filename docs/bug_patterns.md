# Bug 模式库

从 git fix commit 中提取的可复用 bug 模式。由 `/learn` workflow 维护。

---

### BP-001: 信任 LLM 输出的标识符
- **根因**：LLM 返回的 id/文件名/路径被代码直接使用
- **案例**：`3e3614d` LLM 修复时在文件名前加了 `libuuid_` 前缀，导致命名不一致
- **防范**：标识符由代码从输入数据推导（如 interface+category），忽略 LLM 返回值
- **检视项**：2h

### BP-002: from_dict 静默丢弃字段
- **根因**：dataclass 和上游数据源的字段定义不同步
- **案例**：`1247788` ReviewIssue 缺少 interface/suggestion 字段导致数据管道断裂
- **案例**：`c305e97` Analyzer prompt 要求 LLM 返回 type/details/test_priority，但 InterfaceInfo 不消费这些字段（方向相反：prompt 多了而非 dataclass 缺了）
- **防范**：① `_warn_dropped_fields()` 检测未知字段 ② 契约测试覆盖所有 dataclass ③ prompt JSON schema 从 dataclass 自动生成（`schema_example`），消除双重维护
- **检视项**：2a

### BP-003: 推测性 LLM 意见导致死循环
- **根因**：LLM 审查返回"可能会"、"在某些平台上"等无法验证的建议
- **案例**：`3513d50` medium 级别建议每轮换角度报，Designer 改不完
- **防范**：prompt 明确禁止推测性措辞，所有 issue 必须是 100% 确定的缺陷
- **检视项**：2j

### BP-004: grep 搜索遗漏文件类型
- **根因**：全局删除/重命名时只 grep 了 .py，遗漏了 .md/.yaml/.json 等
- **案例**：`9476c75` 删 severity 时 reviewer_text.md 中残留引用
- **防范**：全局变更不限 `--include`，搜所有文本文件
- **检视项**：2k

### BP-005: 危险的全量 fallback
- **根因**：定向修复失败时 fallback 为全量重生成，影响范围不可控
- **案例**：`1247788` coverage_gap 无 interface 字段触发全量重生成 42 个任务
- **防范**：fallback 应为跳过+WARNING，不应扩大影响范围
- **检视项**：2i

### BP-006: LLM 生成代码格式随机
- **根因**：prompt 约束不够精确，LLM 对同一结构生成多种风格
- **案例**：`3b4d11b` 测试函数有 4 种写法（static void/void/内联 main），3 个文件 0 测试点
- **防范**：prompt 用正例+反例固定格式，Reviewer 用确定性检查强制验证
- **检视项**：2h

### BP-007: LLM 返回嵌套 JSON 结构
- **根因**：LLM 在 `{issues: [...]}` 内部再嵌套一层 `{issues: [...]}`，`from_dict` 解析后所有字段为空默认值
- **案例**：`9bf39e4` 空壳 issue（type=unknown, detail='', file=''）导致 18 轮死循环
- **防范**：① prompt 加正例+反例约束平坦结构 ② `from_dict` 后过滤 detail+file 都为空的 issue ③ 自动补全 file 字段
- **检视项**：2h, 2j

### BP-008: 信任 LLM 返回的元数据字段
- **根因**：LLM 被要求生成 abn 测试但返回 `category: "fun"`，代码用 LLM 的 category 推导文件名
- **案例**：`95ebb46` 每轮覆写 fun 文件而 abn 永远缺失 → coverage_gap 死循环
- **防范**：元数据字段（category/interface/id）由调用方强制覆盖，LLM 只负责返回 code_content
- **检视项**：2h（BP-001 的变体，扩展到所有元数据字段）

### BP-009: 错误类型匹配不完整导致降级失效
- **根因**：端点降级计数只匹配 "timeout" 关键字，ProxyError/SSLError 不触发降级
- **案例**：`6f821b3` 代理不通时 5 次重试全打同一个挂掉的端点
- **防范**：错误分类用关键字列表（timeout/proxy/ssl/remotedisconnected），覆盖所有端点级故障
- **检视项**：2d

### BP-010: issue 路由错误 — 文件类型与修复动作不匹配
- **根因**：Reviewer 报 `missing_pair(file=xxx.md)`，Designer 按 file 字段"修复 .md"，但修 .md 无法生成 .c
- **案例**：`28bef25` 有 .md 无 .c 的 issue 12 轮修不好
- **防范**：缺代码文件的 issue 应设 interface+category 走重新生成路径，而非设 file 走修复路径
- **检视项**：2i

### BP-011: 子串过滤误伤 — `in` 匹配路径段
- **根因**：排除模式用 `"lib" in path` 子串匹配，`"lib"` 匹配了 `"libuuid"` 导致整个项目目录被跳过
- **案例**：`d9b4ce6` `_discover_workspace` 发现 0 个源文件 / 0 个头文件目录，编译命令无 -I 和 .c 文件，Runner 始终 0/N 通过
- **防范**：路径过滤用路径段精确匹配（`split("/")` 后 `in parts`），不用子串 `in`
- **检视项**：2k

### BP-012: shell 参数长度限制（ARG_MAX）
- **根因**：43 个测试的编译+执行命令拼成一个超长字符串通过 `bash -c` 传入，超过 ARG_MAX
- **案例**：`e0be185` 容器内 shell 直接退出，所有测试无输出，错误信息为空
- **防范**：批量命令写入 .sh 脚本文件执行，不通过命令行参数传递
- **检视项**：2d

### BP-013: 启发式路径推断 — 可由调用方显式传入的信息不要猜
- **根因**：`run_tests` 从 `test_dir` 名用 `removesuffix("_test")` 推断项目目录，workspace 下有多个项目时猜错
- **案例**：`d9b4ce6` + `a790fc8` 扫描了整个 workspace，把 sudo 项目的源文件混入 libuuid 的编译
- **防范**：调用方已知的信息显式传参（`project_path`），不在被调方做启发式推断
- **检视项**：2a（BP-005 的变体：fallback 扩大了作用域）

### BP-014: LLM 输出含不可见控制字符
- **根因**：LLM 偶尔在代码中输出 SOH（U+0001）等 C0 控制字符，粘在 `#include` 前面导致整行变成裸字符串
- **案例**：`5c08c6e` `#include "../lib/lib_test.h"` 前有 SOH 字符 → 编译报 `expected identifier`，clang-tidy/fixit 无法修复
- **防范**：auto_fixer 规则 0 用正则清除所有 C0 控制字符（保留 TAB/LF/CR）
- **检视项**：2h

### BP-015: macOS Docker volume mount 文件同步延迟
- **根因**：macOS Docker Desktop 的 VirtioFS/gRPC-FUSE 文件共享存在传播延迟，host 写完文件后容器内可能仍读到旧内容
- **案例**：`ec57ecf` 修复循环写 2-test 版 `_caesar_run.sh`，0.6s 后覆写为 45-test 版，容器仍执行旧脚本 → 45 个测试中 43 个 exit=-1
- **防范**：① 写文件后 `f.flush()` + `os.fsync()` ② 执行前用 `docker exec stat` 轮询确认容器内文件大小与 host 一致
- **检视项**：2d（外部调用的异常处理/前置校验）

### BP-016: LLM 修复单文件时返回多个 test_case
- **根因**：要求 LLM 修复一个 abn 文件，LLM 把对应的 fun 也塞进返回 JSON，多余的 test_case 缺 interface 字段或 interface 值错误
- **案例**：`ec57ecf` 产生 `test_uuid_unparse_upper_abn_001_c_test_uuid_unparse_upper_fun.001.c` 等 5 个畸形文件
- **防范**：修复单文件时只保留 LLM 返回的第一个 test_case，丢弃多余的
- **检视项**：2h（BP-001 的变体：LLM 返回超出请求范围的内容）

### BP-017: LLM 编造不在测试目标中的接口
- **根因**：LLM 在 test_case 中返回项目里确实存在但不在 Analyzer 提取的接口列表中的 interface 名
- **案例**：`b02e983` LLM 生成了 `uuid_namespace` 的测试，但该接口不在 21 个目标接口中，成为孤儿文件
- **防范**：`_write_test_files` 维护合法接口白名单（`valid_interfaces`），非目标接口的 test_case 直接 skip
- **检视项**：2h（不信任 LLM 返回的元数据）

### BP-018: 批量输出解析的子串提取脆弱
- **根因**：`_parse_batch_output` 用 `end_tag` 后取固定偏移（+10 字节）提取 exit code，当行末恰好与下一行标记相邻时 `split()[-1]` 获取到非数字内容
- **案例**：`671f853` exit_code 永远解析为 -1，即使测试实际通过
- **防范**：定位标记后用 `find('\n')` 截到行尾再提取，不用固定偏移
- **检视项**：2d（外部数据的精确解析）

### BP-019: HTTP timeout 单值在代理层不生效
- **根因**：`requests.post(timeout=300)` 的 timeout 是 read timeout，当代理层 TCP 连接挂死时 connect 阶段无限阻塞，timeout 参数不触发
- **案例**：`db3f790` 代理断连后每次重试卡 60+ 分钟（5 次重试 = 5 小时），pipeline 看起来像死了
- **防范**：timeout 改为 `(connect_timeout, read_timeout)` 元组，如 `(30, 300)`，确保代理层连接失败在 30s 内被捕获
- **检视项**：2d（与 BP-009 互补：BP-009 关注降级触发条件，BP-019 关注 timeout 本身的语义陷阱）

### BP-020: 动态查询范围失控 — 扫全量而非扫增量
- **根因**：容器内动态推导 link flags 时用 `rpm -qa '*-devel'` 扫描所有已装 devel 包，glibc-devel 的 `libthread_db.so` 等无关库被拉入链接
- **案例**：`08a259a` `-lthread_db` 有未解析符号 `ps_lsetregs`，导致所有测试编译失败（undefined reference）
- **防范**：查询范围限定为"刚安装的包"（`rpm -ql {pkg_str}`），不扫系统全量。通用原则：动态查询应限定增量范围，不查全量
- **检视项**：2f（性能 / 精确性）

### BP-021: 路径前缀不是库名 — 头文件路径推导的语义陷阱
- **根因**：`*/sys/capability.h` 的 `sys/` 是标准路径前缀不是库名，但代码把第一级目录名当成库名推导 `-lsys`；yum provides `*/sys/capability.h` 解析到 `dietlibc-devel` 而非 `libcap-devel`
- **案例**：`b1bee5b` 推导出 `-lsys`（不存在的库），`6bc9255` yum 装错包（dietlibc-devel）
- **防范**：① 系统子目录前缀（sys/linux/net/arpa/bits/asm）集中定义，静态推导时跳过 ② 项目依赖直接从项目名推导 `-devel` 包（`libcap → libcap-devel`），不走 yum provides
- **检视项**：2c（常量集中管理 — SYS_HEADER_DIRS）

### BP-022: 流水线只退出不回环 — 验证失败的"最后一公里"缺失
- **根因**：全量验证（阶段3）发现失败后只 `return False`，不把失败接口送回阶段2重新修复。逐接口闭环（阶段2）给每个接口 3 轮修复机会，但全量验证揭示的交叉问题无法被捕获
- **案例**：`c33dd36` `cap_iab_to_text` 单接口 Runner 通过但全量验证失败（编译环境差异），pipeline 直接退出而非自动修复；`5e7d6b1` 回环修复时误传 `is_first_gen=True` 触发不必要的 LLM 语义审查
- **防范**：阶段2+3 包在回环循环中（最多 N 次），全量验证失败时把失败接口从 completed 移除、回到阶段2只修失败接口；回环进入时传 `is_retry=True` 跳过语义审查（失败是编译/运行错误）
- **检视项**：2e（流程完整性 — 验证失败必须有自动修复路径）

### BP-023: 指标统计口径遗漏 — 部分数据源不计入
- **根因**：覆盖率只统计 Caesar 生成的测试文件，被 `scan_existing_test_coverage` 跳过的接口（项目自带测试已覆盖）不纳入分母/分子，导致覆盖率 73% 而非 100%
- **案例**：`7a6ba6e` 17 个被项目自带测试覆盖的接口不计入覆盖率，报告数字与实际不符
- **防范**：指标计算时枚举所有数据来源（Caesar 生成 + 项目自带 + 未来新增），每个来源都必须有对应的统计分支。新增跳过逻辑时同步更新报告模块
- **检视项**：2f（数据准确性 — 指标统计覆盖所有来源）

### BP-024: 架构切换后遗留死入口 — 新增替代函数未清理旧函数
- **根因**：架构从"全量批次"切换到"逐接口闭环"时，新增了 `generate_interface()` / `review_interface()` 替代旧的 `run()`，但旧 `run()` 没有删除。`designer.run()` 的全量生成分支（`_generate_all`）和 `reviewer.run()` 变成 0 调用者的死代码，存活 6 天
- **案例**：`4a6baa8` 清理 125 行死代码（`designer._generate_all` 58行 + `reviewer.run()` 67行）
- **防范**：架构切换 commit 的 checklist — ① grep 旧函数名确认 0 调用 ② 旧函数标记 deprecated 或直接删除 ③ 如果旧函数部分分支仍存活，拆分为独立函数（如 `run()` → `fix()`）
- **检视项**：2g（代码卫生 — DRY / 死代码）

### BP-025: 修改被测项目源文件 — 工具侵入源码导致分析/覆盖率失真
- **根因**：`docker_manager` 为避免头文件路径冲突，将容器内源码 `.h` 重命名为 `.h.bak`，该操作通过 Docker volume mount 穿透到宿主机，使 tree-sitter 扫描丢失被重命名的函数声明
- **案例**：`fc18534` + `a185ff7` 接口数从 22 骤降到 8，触发 `.h.bak` 兜底 hack 的连锁问题
- **防范**：被测项目 `workspace/<project>/` 下的文件**禁止任何写操作**（包括 rename/delete/overwrite）。头文件路径冲突改用编译参数（`-I`/`-idirafter`）解决，不改源文件
- **检视项**：2k（读写边界 — 输入数据只读）

### BP-026: 编译器不一致导致覆盖率工具链失效
- **根因**：`rpmbuild -bc` 默认用 GCC 编译，产生 `.o`/`.a`；后续 `make CC=clang` 检测到构建产物已存在，跳过编译；Clang 的 `llvm-cov` 与 GCC 的 profiling 格式不兼容，导致覆盖率输出 0/0
- **案例**：`3367d39` + `48769a8` 所有接口覆盖率显示 `0/0`，pipeline 误判"覆盖率已满足"
- **防范**：① 容器内所有编译命令（`make`/`rpmbuild`/直接调用编译器）必须显式传 `CC=clang` ② 新增编译代码时自查：是否传了 `CC=clang`？是否有 `|| true` 兜底（Clang 可能不支持 GCC 专属 `-specs=` flag）？
- **检视项**：2d（§10 Clang-only 规则）

### BP-027: 子进程 PATH 继承缺失 — macOS 工具命令找不到
- **根因**：Python 子进程（`subprocess.run`）继承的 PATH 是精简版系统 PATH（无 `/opt/homebrew/bin`），在 macOS 上 Homebrew 安装的 `docker`/`clang`/`shellcheck` 等工具无法被找到，抛 `FileNotFoundError`
- **案例**：`fffeb88` + `6cb1b1f` Runner 在 macOS 上直接报 docker 命令找不到，pipeline 不可用
- **防范**：① 在 `main.py` 入口用 `os.environ["PATH"] = "/opt/homebrew/bin:..." + os.environ["PATH"]` 补全 PATH ② 对外部命令优先用构建时解析的绝对路径常量（如 `_DOCKER = shutil.which("docker") or "docker"`），不依赖运行时 PATH
- **检视项**：2d（外部依赖 — 工具可用性前置校验）

### BP-028: 复制方法导致输出契约漂移
- **根因**：新增功能时复制已有方法改了个名（如 `_write_test_files` → `_write_supplement_files`），副本遗漏了原版的关键逻辑（`.md` 生成、锁保护、序号推导），且未跟随原版的返回值契约演进
- **案例**：`fb5a75f` `_supplement_text` 直接返回 `llm.chat()` 的 tuple 而非 string（原版 `_generate_text` 已正确解包）；`113ce09` supplement 调用签名与 `llm.chat()` 不匹配；`291b6c1` supplement 改用 `chat_json` 未同步其他签名；`6d0e938` 删除 `_write_supplement_files`，统一走 `_write_test_files` 彻底修复
- **防范**：① 新增功能路径时禁止复制已有方法——提取公共逻辑为参数化函数，新旧路径都调同一个 ② code review 时用 `grep` 搜同前缀函数名（如 `_write_*_files`）检测平行实现 ③ 每个输出路径必须有契约测试验证输出文件集一致
- **检视项**：2m, 2c

### BP-029: prompt 模板跨文件内容重复
- **根因**：多个 `.md` 模板文件通过 `{{TEXT_COMMON}}` 嵌入公共规范，但"宿主文件"里又用不同语言/措辞重复了公共规范的内容（如格式要求在 common 定义一次、在 raw 又用中文写一次），导致 LLM 看到两份矛盾的指令、且维护时只改一处导致指令不同步
- **案例**：`2ce63d6` `designer_text_raw.md` 的中文"要求"章节（15 行）与 `designer_text_common.md` 的英文格式模板完全重复，展开后 LLM 收到双重格式说明
- **防范**：① 模板文件只定义**场景特化内容**（变量占位 + 场景专属规则），格式/通用规则只在一个被 `{{INCLUDE}}` 的文件里定义一次 ② 新增模板时检查展开后的完整 prompt，确认无重复段落 ③ 保持统一语言（中/英选一种）
- **检视项**：2c, 1c


### BP-030: 多阶段 Prompt 上下文断层 — Phase 1 注入的约束 Phase 2 丢失
- **根因**：Designer 的 Phase 1（文本设计）prompt 注入了 CLI `--help` 输出作为 flag 白名单，但 Phase 2（代码生成）prompt 未注入同一约束，LLM 在写代码时丢失了上下文，幻觉出 `-V` 等不存在的参数
- **案例**：`08f0fc6` Phase 2 缺少 `interface.usage` 注入，LLM 代码生成时凭记忆编造 flag；`e779190` 分组 prompt 缺少 `IFACE_NAME`/`IFACE_TEXT` 占位符，render_template 直接崩溃
- **防范**：① 多阶段 prompt 必须在每个阶段都注入关键约束（接口签名、CLI help、头文件路径），不能假定 LLM 记住前一阶段 ② 新增 prompt 模板时检查其引用的 `{{VAR}}` 是否在调用点都被传入 ③ `render_template` 已改为残余占位符 `ValueError` 快速失败（`734cebd`）
- **检视项**：1b（上下文连续性）

### BP-031: 基础设施路径硬编码 — 假设特定系统库存在
- **根因**：`LD_PRELOAD=libSegFault.so` 被硬编码在 `constants.py` 中，假设 glibc 一定提供此共享库。而 glibc 2.35+ (openEuler 24.03+) 已将 libSegFault 移至独立包 `glibc-utils`（默认不装），导致容器内 preload 失败，crash 诊断全线失效
- **案例**：`08f0fc6` 在 openEuler 容器中 `libSegFault.so` 不存在，所有崩溃测试丢失堆栈输出，pipeline 无法区分 SIGSEGV 的来源
- **防范**：① 不依赖特定发行版的可选库路径，改用 POSIX 标准方案（如 `backtrace()` + signal handler） ② 对运行时环境依赖做 `which`/`ldconfig -p | grep` 检查，缺失时自动降级而非静默失败 ③ 诊断功能采用多层防御：环境变量层（`LIBC_FATAL_STDERR_`）+ 框架层（`lib_test.h` signal handler）
- **检视项**：2i（基础设施泛化 / Fallback）

### BP-032: LLM 网络瞬断误触鸽巢删除 — 外部故障导致内部数据丢失
- **根因**：`_review_run_loop` 的鸽巢检测（pigeonhole）逻辑判定"同一文件连续两轮错误类型不变 → 顽固纠删"，但当 LLM API 返回 500/timeout 时 `_fix_and_merge` 写入 0 个文件，文件状态自然不变，被误判为"修不动的顽疾"而删除
- **案例**：`665a9a1` API 瞬断导致鸽巢检测把本轮 0 写入的文件全部删除，pipeline 丢失已生成的有效用例
- **防范**：① 鸽巢检测前先判 `last_fix_succeeded`（即 `_fix_and_merge` 返回 >0），API 失败轮不计入连续计数 ② 删除操作前 double-check：文件内容是否确实与上轮一致（hash 比较），而非仅看错误类型字符串
- **检视项**：2j（收敛性保证 — 外部故障不应触发内部数据变更）

### BP-033: Prompt 模板占位符泄漏到生成代码 — {{COMMAND}} 被 LLM 原样复制
- **根因**：`designer_code_cli_common.md` 中用 `{{COMMAND}}` 作为示例 shell 命令的占位符，该模板在 `__init__` 时加载但未替换 `{{COMMAND}}`（与 `{{FIX_RULES}}` 等其他占位符处理方式不同）。LLM 有时将 `{{COMMAND}}` 原样复制到生成的 test scripts 中，导致：① `bash: {{COMMAND}}: command not found` (测试失败)；② classifier 端 `render_template` 检测到残余占位符崩溃
- **案例**：`edc9f1f` designer 在 `_generate_code()` 新增 `interface.command` 替换；`e430e55` classifier 端先做转义兜底（紧急止血，后被 revert）
- **防范**：① 模板中支持延迟替换的占位符必须在**离开 Agent 边界之前**全部替换完毕，不可假定 LLM 会自行替换 ② `render_template` 的残余占位符 ValueError（BP-030 中的 `734cebd`）已提供了最终防线，但应在源头就替换，不应依赖下游报错
- **检视项**：1c（Prompt 与代码逻辑一致）

### BP-034: 截断反模式群 — 6 个独立 commit 清理散落的 `[:N]` 截断
- **根因**：开发早期为防止 LLM prompt 过长，在多处代码中散布了硬编码截断（`[:5]`、`[:300]`、`[:1000]` 等）。这些截断会丢弃 AST 节点、错误现场、knowledge 条目等关键信息，导致 LLM 拿到残缺上下文后生成/修复质量下降。用户 §11 规则明确禁止此类截断，但新开发者仍会不自觉地加入
- **案例**：`59e7af7` knowledge `[:5]` 截断；`23533d5` failure detail `[:300]`；`40669ff` runner error content 多处截断；`78680d5` AST nodes/report 4 处截断；`b341f2a` source_reader AST slice；`191cb8b` context_builder struct/enum 截断 — 共 6 个 commit，跨 5 个文件
- **防范**：① 数据流中**任何 `[:N]` 切片**都需要在 PR 里显式说明为何需要截断，送往 LLM 或存入数据结构的内容一律禁止截断 ② 仅在终端日志展示层允许截断（§11） ③ tree-sitter 节点天然有界，不需要额外截断
- **检视项**：2d（§11 禁截断规则）

### BP-035: 文件名前缀松匹配 — `startswith('test_attr_')` 吞掉其他接口的文件
- **根因**：reviewer 在按接口筛选目标文件时，使用 `f.startswith(f'test_{safe_name}_')` 做前缀匹配。当接口名是另一个接口名的前缀时（如 `attr` 是 `attr_set`、`attr_removef` 的前缀），松匹配会把不属于该接口的文件全部拉进来参与语法检查，既浪费资源又可能产生误报
- **案例**：`2e50725` 审查 CLI 接口 `attr` 时，`startswith('test_attr_')` 匹配到了 40 个文件（包括 `test_attr_set_fun`、`test_attr_removef_abn` 等完全无关的 API 测试），改用 `extract_interface_from_filename()` 精确反解后修复
- **防范**：① 文件名→接口归属的映射必须用**精确反解**（`extract_interface_from_filename`），禁止用 `startswith` 做前缀匹配 ② 相同的教训在 BP-002（文件名拆解逻辑不一致）中已出现过，说明「文件名是接口标识的唯一真实来源」这条原则需要更强调
- **检视项**：2g（DRY / 单源化 — 接口标识唯一通过 `extract_interface_from_filename` 获取）

### BP-036: 容器缺少基础系统工具 — 测试依赖的命令不在默认镜像中
- **根因**：Docker 基础镜像（openEuler minimal）默认不安装 `mount`/`umount`/`findmnt` 等文件系统工具，但 LLM 生成的测试用例（如 getfattr 的 tmpfs 遍历测试）会调用这些命令，导致 `command not found` 失败。类似地，`man` 命令缺失导致 manpage 注入功能失效
- **案例**：`88be836` 添加 `util-linux` 到 `DOCKER_BASE_PACKAGES`（`mount`/`umount`）；类似的案例在 BP-031 中 `libSegFault.so` 缺失
- **防范**：① `DOCKER_BASE_PACKAGES` 是容器工具依赖的唯一定义点，新增容器内命令依赖时必须同步更新 ② LLM 生成的测试脚本应在使用系统命令前做 `command -v xxx || skip_test` 的可用性检查 ③ 每次新增 CLI 测试类型后，在容器里手动验证一次依赖工具链是否齐全
- **检视项**：2i（基础设施泛化 / Fallback）

### BP-037: 分组文件名碰撞 — 同一 CLI 工具的多个分组覆盖同一文件
- **根因**：`designer.generate_group()` 使用 `primary.name`（主接口名，如 `attr`）而非 `group.name`（分组名，如 `attr_attribute_operations`）生成文件名。当同一 CLI 工具按功能分出 3-4 个组时，所有组都写入 `test_cli_attr_fun.001.sh`，后写的覆盖前写的，导致只有最后一个分组的用例存活
- **案例**：`38b95be` attr 工具的 4 个分组（`attribute_crud_operations`、`symlink_resolution`、`output_verbosity`、`namespace_selection`）全部写入同名文件，只有最后一个分组存活。修复：文件名改用 `group.name`
- **防范**：① 文件名生成时必须包含能区分**最小生成单元**的所有维度（接口名 + 分组名 + 类别 + 序号） ② 新增生成模式时（如分组生成 vs 单接口生成），先验证输出的文件名集合无碰撞 ③ `_write_test_files` 可加碰撞检测：写入前检查同名文件是否已存在且内容不同
- **检视项**：2g（DRY / 标识唯一性 — 生成文件名必须唯一映射到生成单元）

### BP-038: render_template 占位符遗漏 — 新增模板路径未传必要变量
- **根因**：新增代码路径（分组生成、覆盖率补充）调用 `render_template` 时，遗漏模板中引用的关键变量（如 `{{CATEGORY}}`、`{{IFACE_NAME}}`），导致 `render_template` 抛 ValueError。根因是模板文件通过 `{{TEXT_COMMON}}` 嵌入公共模板后，间接引入了调用者不知道的变量依赖
- **案例**：`e779190` 分组 text prompt 缺 `IFACE_NAME`/`IFACE_TEXT`；`0ca7e70` supplement 缺 `CATEGORY`
- **防范**：① `render_template` 的残余占位符 ValueError 是最后防线，但应在开发期就发现 ② 新增 render_template 调用点时，`grep '{{' <模板文件>` 列出所有变量，逐个确认传入 ③ 考虑在模板文件头部用注释声明必需变量列表（如 `<!-- requires: CATEGORY, IFACE_NAME -->`）
- **检视项**：1c（Prompt 与代码逻辑一致）
