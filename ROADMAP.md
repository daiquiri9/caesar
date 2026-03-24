# ctest-gen 路线图

## 已支持

### 用户空间 C 库
- 公开 API 从 `.h` 头文件自动提取
- 四层过滤：static → visibility(hidden) → .h-only → 非库目录排除
- 自动生成 fun/abn 测试用例（C + Shell）
- Docker 容器内编译执行 + LLVM 覆盖率插桩
- 代表项目：libcap

---

## 待支持

### CLI 工具类项目
- **特征**：对外接口是命令行参数（`argv`），不是 C 函数签名
- **挑战**：入口在 `.c` 的 `main()` 中，参数解析用 `getopt` 等，`.h` 里提取不到
- **方案思路**：
  - 识别 `progs/` 或项目根的 `main()` 入口
  - 解析 `getopt`/`argp` 参数定义，提取子命令和选项
  - 生成 shell 脚本测试（调用编译后的二进制）
- **代表项目**：coreutils, sudo(progs), capsh

### 内核驱动/模块类项目
- **特征**：依赖 `<linux/*.h>` 内核头文件，无法在用户空间编译
- **挑战**：需要内核构建环境（`make -C /lib/modules/...`），无法用普通 Docker
- **方案思路**：
  - 识别 `module_init`/`module_exit` 入口
  - 提取 `ioctl` handler、`sysfs` 属性等对外接口
  - 测试方式：用户空间通过 `/dev/` 设备节点 + `ioctl` 调用
  - 构建环境：带内核头的专用 Docker 镜像或 VM
- **代表项目**：设备驱动，netfilter 模块
