"""Docker 容器管理模块

管理测试容器的构建、运行和清理。
基于 openEuler 24.03-LTS-SP1 镜像。
"""

import contextlib
import logging
import os
import shutil
import subprocess
import time

from constants import (
    BUILD_SYSTEM_MACRO_OVERRIDES,
    CRASH_DIAG_CFLAGS,
    CRASH_DIAG_ENV,
    SYS_HEADER_DIRS,
    TEST_DIR_EXCLUDE_PATTERNS,
    TEST_LIB_DIR_NAME,
    TIMEOUT_DOCKER_BUILD,
    TIMEOUT_DOCKER_CLEANUP,
    TIMEOUT_DOCKER_INSPECT,
    TIMEOUT_TEST_EXEC,
)

logger = logging.getLogger(__name__)

# docker 二进制路径（PATH 已在 main.py 入口补全）
_DOCKER = shutil.which("docker") or "docker"

_YUM_INSTALL_CMD = "yum install -y --skip-broken"

# 容器复用：用命名容器避免每次重新 yum install
_CONTAINER_NAME_PREFIX = "caesar_runner"


def _derive_link_flags(packages: list[str] | None) -> str:
    """从依赖列表推导链接 flags（静态部分）

    支持三种格式：
    - yum provides: '*/uuid.h' → -luuid（仅直接头文件，不含 sys/ 等子目录）
    - devel 包名: 'libuuid-devel' → -luuid
    - 裸包名:     'libuuid' → -luuid

    sys/ 等子目录下的头文件无法静态推导（capability.h → cap 没有规律），
    由 _build_batch_script 在容器内 yum install 后动态解析。
    """
    if not packages:
        return ""
    _SKIP = {"glibc", "c", "m", "pthread", "rt", "dl"}  # 编译器自动链接
    _SKIP_PKG = {"gcc", "gcc-c++", "make", "cmake", "clang", "binutils"}

    flags = []
    seen = set()
    for pkg in packages:
        name = ""
        if pkg.startswith("*/"):
            header = pkg[2:]
            first_part = header.split("/")[0].removesuffix(".h")
            # sys/capability.h 等无法静态推导，跳过（由 batch script 动态处理）
            if first_part not in SYS_HEADER_DIRS:
                name = first_part
        elif pkg.endswith("-devel") and pkg.startswith("lib"):
            name = pkg.removesuffix("-devel").removeprefix("lib")
        elif pkg.startswith("lib") and pkg not in _SKIP_PKG:
            name = pkg.removeprefix("lib")
        if name and name not in _SKIP and name not in seen:
            flags.append(f"-l{name}")
            seen.add(name)
    return " ".join(flags)


class RunResult:
    """测试执行结果"""

    def __init__(self, exit_code: int, stdout: str, stderr: str,
                 command: str = "", duration: float = 0.0):
        self.exit_code = exit_code
        self.stdout = stdout
        self.stderr = stderr
        self.command = command
        self.duration = duration

    @property
    def success(self) -> bool:
        return self.exit_code == 0

    def __repr__(self):
        status = "PASS" if self.success else f"FAIL(exit={self.exit_code})"
        return f"RunResult({status}, cmd='{self.command[:50]}')"


class DockerManager:
    """Docker 容器管理器"""

    def __init__(self, config: dict, reuse_container: bool = False):
        runner_cfg = config.get("runner", {})
        self.base_image = runner_cfg.get("base_image", "openeuler:24.03-lts-sp1")
        self.test_image = runner_cfg.get("test_image", "oetest:latest")
        self._image_built = False
        self._reuse_container = reuse_container
        self._container_ready = False  # yum 已在复用容器中安装过
        self._last_include_flags = ""  # 缓存头文件发现日志，避免重复打印

    def image_exists(self) -> bool:
        """检查测试镜像是否已存在"""
        try:
            result = subprocess.run(
                [_DOCKER, "image", "inspect", self.test_image],
                capture_output=True, timeout=TIMEOUT_DOCKER_INSPECT,
            )
            return result.returncode == 0
        except (subprocess.TimeoutExpired, FileNotFoundError) as e:
            logger.warning(f"Docker 镜像检查失败: {e}")
            return False

    def build_image(self, dockerfile_path: str) -> bool:
        """构建测试镜像（如果已存在则跳过）

        Args:
            dockerfile_path: Dockerfile 路径

        Returns:
            是否构建成功
        """
        if self.image_exists():
            logger.info(f"测试镜像已存在，跳过构建: {self.test_image}")
            self._image_built = True
            return True

        logger.info(f"构建测试镜像: {self.test_image}")
        try:
            result = subprocess.run(
                [_DOCKER, "build", "-t", self.test_image, "-f", dockerfile_path, "."],
                capture_output=True,
                text=True,
                timeout=TIMEOUT_DOCKER_BUILD,
                cwd=os.path.dirname(dockerfile_path) or ".",
            )

            if result.returncode != 0:
                logger.error(f"镜像构建失败:\n{result.stderr}")
                return False

            logger.info(f"镜像构建成功: {self.test_image}")
            self._image_built = True
            return True

        except subprocess.TimeoutExpired:
            logger.error("镜像构建超时 (600s)")
            return False
        except FileNotFoundError:
            logger.error("docker 命令未找到，请确认 Docker 已安装")
            return False

    def run_command_in_container(
        self,
        test_dir: str,
        command: str,
        timeout: int = 120,
        extra_packages: list[str] | None = None,
    ) -> RunResult:
        """在容器内执行命令

        Args:
            test_dir: 宿主机上的测试目录（将挂载到容器 /tests/）
            command: 要在容器内执行的命令
            timeout: 命令超时（秒）
            extra_packages: 在执行前需要安装的额外包

        Returns:
            RunResult
        """

        abs_test_dir = os.path.abspath(test_dir)
        # 挂载 test_dir 的父目录（workspace/），使 ../lib/ 可见
        workspace_dir = os.path.dirname(abs_test_dir)
        test_basename = os.path.basename(abs_test_dir)

        # 如需额外依赖，在命令前追加 yum install
        if extra_packages:
            pkg_str = " ".join(extra_packages)
            command = f"{_YUM_INSTALL_CMD} {pkg_str} > /dev/null 2>&1; {command}"

        docker_cmd = [
            _DOCKER, "run", "--rm",
            "-v", f"{workspace_dir}:/workspace",
            "-w", f"/workspace/{test_basename}",
            self.test_image,
            "bash", "-c", command,
        ]
        # 注意：run_command_in_container 不走容器复用，仅 run_tests 走

        logger.debug(f"容器执行: {command}")
        start_time = time.time()

        try:
            result = subprocess.run(
                docker_cmd,
                capture_output=True,
                text=False,
                timeout=timeout,
            )
            duration = time.time() - start_time

            return RunResult(
                exit_code=result.returncode,
                stdout=result.stdout.decode("utf-8", errors="replace"),
                stderr=result.stderr.decode("utf-8", errors="replace"),
                command=command,
                duration=duration,
            )

        except subprocess.TimeoutExpired:
            duration = time.time() - start_time
            return RunResult(
                exit_code=-1,
                stdout="",
                stderr=f"命令超时 ({timeout}s)",
                command=command,
                duration=duration,
            )

    def run_tests(
        self, test_dir: str, test_files: list[dict],
        extra_packages: list[str] | None = None,
        project_path: str | None = None,
        coverage_mode: bool = False,
        coverage_src_files: list[str] | None = None,
    ) -> list[dict]:
        """在容器内编译并执行测试文件（批量模式：1 次 docker run）

        Args:
            test_dir: 测试目录路径
            test_files: 测试文件信息列表 [{"filename": "test_xxx.c", "type": "c"}, ...]
            extra_packages: 容器运行时需要额外安装的包
            project_path: 项目源码目录（用于发现头文件和源文件）

        Returns:
            执行结果列表
        """
        if not test_files:
            return []

        abs_test_dir = os.path.abspath(test_dir)
        workspace_dir = os.path.dirname(abs_test_dir)

        # 直接用调用方传入的项目路径，不猜
        if project_path:
            scan_dir = os.path.abspath(project_path)
        else:
            scan_dir = workspace_dir
            logger.warning("未传入 project_path，回退扫描整个 workspace")
        include_flags, src_include_dirs = self._discover_workspace(scan_dir, workspace_dir)

        if include_flags and include_flags != self._last_include_flags:
            logger.info(f"自动发现头文件目录: {include_flags}")
            self._last_include_flags = include_flags

        # 从 -devel 包推导链接 flags（如 libuuid-devel → -luuid）
        link_flags = _derive_link_flags(extra_packages)

        # 构建批量执行脚本并写入文件（避免 bash -c 参数过长导致容器启动失败）
        batch_script = self._build_batch_script(
            test_files, include_flags, extra_packages,
            link_flags=link_flags,
            src_include_dirs=src_include_dirs,
            coverage_mode=coverage_mode,
            coverage_src_files=coverage_src_files,
        )
        script_path = os.path.join(abs_test_dir, "_caesar_run.sh")
        with open(script_path, "w", encoding="utf-8") as f:
            f.write("#!/bin/bash\nset +e\n")
            f.write(batch_script)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(script_path, 0o755)
        expected_size = os.path.getsize(script_path)

        # 单次容器执行
        logger.info(f"[DockerManager] 批量执行 {len(test_files)} 个测试（1 次容器启动）")
        total_timeout = TIMEOUT_TEST_EXEC * len(test_files)

        test_basename = os.path.basename(abs_test_dir)
        if self._reuse_container:
            # macOS Docker VirtioFS 有文件同步延迟：host 写入后容器可能仍读到旧内容。
            # 在容器内校验文件大小，确认 sync 完成后再执行。
            self._wait_for_file_sync(
                test_basename, "_caesar_run.sh", expected_size,
            )
            batch_result = self._exec_in_reused_container(
                workspace_dir, test_basename,
                extra_packages, total_timeout,
            )
        else:
            yum_budget = 120 if extra_packages else 0
            batch_result = self.run_command_in_container(
                test_dir, "bash _caesar_run.sh",
                timeout=total_timeout + yum_budget,
            )

        # 诊断日志：容器执行异常时打印原始输出
        has_error = batch_result.exit_code != 0 or self._MARKER_START not in batch_result.stdout
        if has_error:
            logger.warning(
                f"[DockerManager] 容器退出码={batch_result.exit_code}, "
                f"stdout长度={len(batch_result.stdout)}, stderr长度={len(batch_result.stderr)}"
            )
            if batch_result.stderr:
                logger.warning(f"[DockerManager] stderr: {batch_result.stderr[:500]}")
            if not batch_result.stdout.strip():
                logger.warning("[DockerManager] stdout 为空，可能超时或容器崩溃")

        # 清理临时脚本（失败时保留，便于 docker exec bash _caesar_run.sh 复现）
        if not has_error:
            with contextlib.suppress(OSError):
                os.remove(script_path)

        # 解析批量输出
        return self._parse_batch_output(batch_result.stdout + batch_result.stderr, test_files)

    # 批量执行内部标记
    _MARKER_START = "===CAESAR_TEST_START==="
    _MARKER_END = "===CAESAR_TEST_END==="

    # macOS Docker volume mount 文件同步
    _SYNC_MAX_WAIT = 5       # 最长等待秒数
    _SYNC_POLL_INTERVAL = 0.3  # 轮询间隔

    def _wait_for_file_sync(
        self, test_basename: str, filename: str, expected_size: int,
    ):
        """等待容器内通过 volume mount 看到最新文件（macOS VirtioFS 同步延迟）

        在 host 侧 fsync 后，容器内可能仍读到旧内容。
        通过 docker exec stat 轮询文件大小，确认与 host 一致后才返回。
        """
        container_name = f"{_CONTAINER_NAME_PREFIX}_{self.test_image.replace(':', '_')}"
        workdir = f"/workspace/{test_basename}"
        waited = 0.0
        while waited < self._SYNC_MAX_WAIT:
            try:
                result = subprocess.run(
                    [_DOCKER, "exec", "-w", workdir, container_name,
                     "stat", "-c", "%s", filename],
                    capture_output=True, text=True, timeout=5,
                )
                if result.returncode == 0:
                    container_size = int(result.stdout.strip())
                    if container_size == expected_size:
                        if waited > 0:
                            logger.info(
                                f"[DockerManager] 文件同步完成，等待了 {waited:.1f}s"
                            )
                        return
                    logger.debug(
                        f"[DockerManager] 文件同步中: "
                        f"容器={container_size}, 期望={expected_size}"
                    )
            except (subprocess.TimeoutExpired, ValueError):
                pass
            time.sleep(self._SYNC_POLL_INTERVAL)
            waited += self._SYNC_POLL_INTERVAL
        logger.warning(
            f"[DockerManager] 文件同步等待超时 ({self._SYNC_MAX_WAIT}s)，继续执行"
        )

    def _exec_in_reused_container(
        self, workspace_dir: str, test_basename: str,
        extra_packages: list[str] | None,
        timeout: int,
    ) -> RunResult:
        """在命名容器中执行，首次创建+安装依赖，后续复用"""
        container_name = f"{_CONTAINER_NAME_PREFIX}_{self.test_image.replace(':', '_')}"
        workdir = f"/workspace/{test_basename}"

        # 检查容器是否存在
        inspect = subprocess.run(
            [_DOCKER, "inspect", container_name],
            capture_output=True, timeout=TIMEOUT_DOCKER_INSPECT,
        )

        if inspect.returncode != 0:
            # 首次：创建并启动容器（sleep infinity 保活）
            logger.info(f"[DockerManager] 创建复用容器: {container_name}")
            subprocess.run(
                [_DOCKER, "run", "-d", "--name", container_name,
                 "-v", f"{workspace_dir}:/workspace",
                 self.test_image, "sleep", "infinity"],
                capture_output=True, timeout=30,
            )
            self._container_ready = False
        else:
            # 容器存在但可能已停止
            subprocess.run(
                [_DOCKER, "start", container_name],
                capture_output=True, timeout=10,
            )

        # 首次安装依赖
        if not self._container_ready and extra_packages:
            pkg_str = " ".join(extra_packages)
            install_cmd = f"{_YUM_INSTALL_CMD} {pkg_str}"
            logger.info(f"[DockerManager] 安装依赖（仅首次）: {pkg_str}")
            try:
                subprocess.run(
                    [_DOCKER, "exec", container_name,
                     "bash", "-c", install_cmd],
                    capture_output=True, text=True, timeout=1200,
                )
            except subprocess.TimeoutExpired:
                logger.warning("[DockerManager] yum 安装超时，继续执行（部分依赖可能缺失）")
            self._container_ready = True

        # 执行测试脚本
        start_time = time.time()
        try:
            result = subprocess.run(
                [_DOCKER, "exec", "-w", workdir, container_name,
                 "bash", "_caesar_run.sh"],
                capture_output=True, text=True, timeout=timeout,
            )
            duration = time.time() - start_time
            return RunResult(
                exit_code=result.returncode,
                stdout=result.stdout,
                stderr=result.stderr,
                command="bash _caesar_run.sh (reused container)",
                duration=duration,
            )
        except subprocess.TimeoutExpired:
            duration = time.time() - start_time
            return RunResult(
                exit_code=-1, stdout="", stderr=f"容器执行超时 ({timeout}s)",
                command="bash _caesar_run.sh", duration=duration,
            )

    # ------------------------------------------------------------------
    # openEuler 源码准备
    # ------------------------------------------------------------------

    _OE_REPO_DEFAULT = "https://repo.openeuler.org/openEuler-24.03-LTS-SP1"
    _OE_PREP_TIMEOUT = 1200  # 20 分钟（yum-builddep 可能较慢）
    _OE_SOURCE_MARKER = ".caesar_oe_ready"  # 成功标记

    def prepare_oe_source(
        self,
        package_name: str,
        workspace_dir: str,
        repo_base_url: str = "",
    ) -> str:
        """从 openEuler 源码仓库下载 src.rpm，在容器中 rpmbuild -bp 打补丁。

        流程:
          1. yum install <包名>，rpm -q 查询对应的源码包名
          2. 从 repo 下载 src.rpm
          3. rpm -i 安装 src.rpm
          4. yum-builddep 安装构建依赖（rpmbuild -bp %prep 可能需要）
          5. rpmbuild -bp 解压并应用所有 patch
          6. 将打补丁后的源码树复制到 /workspace/<pkg>/

        Args:
            package_name: 二进制包名（如 'libuuid'），自动查找对应的源码包
            workspace_dir: workspace 宿主机目录（需已被容器 -v 挂载）
            repo_base_url: openEuler 仓库根 URL，留空用默认值

        Returns:
            宿主机目录路径（含打补丁后的完整源码树）

        Raises:
            RuntimeError: 任何阶段失败
        """
        repo_url = repo_base_url or self._OE_REPO_DEFAULT
        abs_workspace = os.path.abspath(workspace_dir)
        dest_name = package_name
        host_dest = os.path.join(abs_workspace, dest_name)

        # 幂等：已有成功标记则跳过
        marker = os.path.join(host_dest, self._OE_SOURCE_MARKER)
        if os.path.isfile(marker):
            logger.info(f"[OE-Source] 已存在，跳过: {host_dest}")
            return host_dest

        # === 确保容器运行 ===
        container_name = (
            f"{_CONTAINER_NAME_PREFIX}_{self.test_image.replace(':', '_')}"
        )
        inspect = subprocess.run(
            [_DOCKER, "inspect", container_name],
            capture_output=True, timeout=TIMEOUT_DOCKER_INSPECT,
        )
        if inspect.returncode != 0:
            # 需要先 build_image
            logger.info(
                f"[OE-Source] 创建容器: {container_name}"
            )
            subprocess.run(
                [_DOCKER, "run", "-d", "--name", container_name,
                 "-v", f"{abs_workspace}:/workspace",
                 self.test_image, "sleep", "infinity"],
                capture_output=True, timeout=30,
            )
        else:
            subprocess.run(
                [_DOCKER, "start", container_name],
                capture_output=True, timeout=10,
            )

        # === 构建容器内脚本 ===
        script = self._build_oe_prep_script(package_name, repo_url)
        script_host = os.path.join(abs_workspace, "_caesar_oe_prep.sh")
        with open(script_host, "w", encoding="utf-8") as f:
            f.write(script)
        # VirtioFS sync
        fd = os.open(script_host, os.O_RDONLY)
        os.fsync(fd)
        os.close(fd)

        # === 执行 ===
        logger.info(
            f"[OE-Source] 准备源码: {package_name} (repo: {repo_url})"
        )
        try:
            result = subprocess.run(
                [_DOCKER, "exec", "-w", "/workspace",
                 container_name, "bash", "_caesar_oe_prep.sh"],
                capture_output=True, text=True,
                timeout=self._OE_PREP_TIMEOUT,
            )
        except subprocess.TimeoutExpired as err:
            raise RuntimeError(
                f"源码准备超时 ({self._OE_PREP_TIMEOUT}s): {package_name}"
            ) from err
        finally:
            with contextlib.suppress(OSError):
                os.remove(script_host)

        # 打印子进程日志（方便排查）
        for line in result.stdout.splitlines():
            logger.info(f"[OE-Source] {line}")
        if result.stderr.strip():
            logger.debug(f"[OE-Source] stderr: {result.stderr[:500]}")

        if result.returncode != 0:
            raise RuntimeError(
                f"源码准备失败 (exit={result.returncode}): {package_name}\n"
                f"{result.stderr[:1000]}"
            )

        # 解析输出，取 OE_SOURCE_READY 行
        for line in result.stdout.splitlines():
            if line.startswith("OE_SOURCE_READY="):
                container_path = line.split("=", 1)[1].strip()
                rel = container_path.removeprefix("/workspace/")
                host_path = os.path.join(abs_workspace, rel)
                logger.info(f"[OE-Source] 源码就绪: {host_path}")
                return host_path

        raise RuntimeError(
            f"源码准备完成但未获取到输出路径: {package_name}"
        )

    @staticmethod
    def _build_oe_prep_script(package_name: str, repo_url: str) -> str:
        """生成容器内执行的 rpmbuild -bp 脚本"""
        return f"""#!/bin/bash
set -eo pipefail

PKG="{package_name}"
REPO="{repo_url}"
DEST="/workspace/${{PKG}}"
MARKER="$DEST/.caesar_oe_ready"

# ── 0. 幂等检查 ──
if [ -f "$MARKER" ]; then
    echo "OE_SOURCE_READY=$DEST"
    exit 0
fi

# ── 1. 安装基础工具 ──
echo ">>> 安装 rpmbuild 工具链..."
yum install -y rpm-build yum-utils dnf-plugins-core 2>/dev/null || true

# ── 2. 安装二进制包（用于查询源码包名） ──
yum install -y "$PKG" 2>/dev/null || true

# ── 3. 查询源码包名 ──
#   libuuid → util-linux-2.39.3-8.oe2403sp1.src.rpm
SRC_RPM=""
# 优先从已安装包查
SRC_RPM=$(rpm -q --queryformat '%{{SOURCERPM}}\n' "$PKG" 2>/dev/null | head -1 || true)
# 回退到 dnf repoquery
if [ -z "$SRC_RPM" ] || [ "$SRC_RPM" = "(none)" ]; then
    SRC_RPM=$(dnf repoquery --source "$PKG" 2>/dev/null | head -1 || true)
fi
if [ -z "$SRC_RPM" ]; then
    echo "ERROR: 无法找到 $PKG 对应的源码包" >&2
    exit 1
fi
echo ">>> 源码包: $SRC_RPM"

# ── 4. 推导 spec 名称 ──
#   util-linux-2.39.3-8.oe2403sp1.src.rpm → util-linux
SPEC_NAME=$(echo "$SRC_RPM" | sed 's/-[0-9].*//')
echo ">>> Spec 推导名: $SPEC_NAME"

# ── 5. 下载 src.rpm ──
echo ">>> dnf download --source $PKG ..."
dnf download --source "$PKG" --destdir /tmp

# ── 6. 安装 src.rpm（→ ~/rpmbuild/SOURCES + SPECS） ──
rpm -i "/tmp/$SRC_RPM" 2>/dev/null || true
rm -f "/tmp/$SRC_RPM"

# ── 7. 定位 spec 文件 ──
SPEC=""
if [ -f ~/rpmbuild/SPECS/$SPEC_NAME.spec ]; then
    SPEC=~/rpmbuild/SPECS/$SPEC_NAME.spec
else
    SPEC=$(ls ~/rpmbuild/SPECS/*.spec 2>/dev/null | head -1)
fi
if [ -z "$SPEC" ]; then
    echo "ERROR: 未找到 spec 文件" >&2
    exit 1
fi
echo ">>> Spec 文件: $SPEC"

# ── 8. 安装构建依赖（%prep 可能需要 autoconf 等） ──
echo ">>> 安装构建依赖..."
yum-builddep -y "$SPEC" 2>/dev/null || true

# ── 9. rpmbuild -bp: 解压 + 应用所有 patch ──
echo ">>> rpmbuild -bp ..."
rpmbuild -bp --define '_topdir /root/rpmbuild' "$SPEC"

# ── 9.5. rpmbuild -bc with Clang+coverage: configure 生成 config.h，同时尝试产出带仪测码的静态库 ──
# CC=clang + -fprofile-instr-generate 两个目的：
#   (a) 若编译成功 → .a 直接带仪测码，coverage 阶段 make 无需重编
#   (b) 若某些 OE spec 包含 GCC 专属 -specs= 导致 clang 编译失败 → || true 兜底，
#       ./configure 已经完成，config.h 存在，coverage 阶段从零 clang 编译
echo ">>> rpmbuild -bc (CC=clang, coverage flags) ..."
CC=clang CXX=clang++ \
  CFLAGS='-fprofile-instr-generate -fcoverage-mapping -fsanitize=address -fno-omit-frame-pointer -g -O0' \
  CXXFLAGS='-fprofile-instr-generate -fcoverage-mapping -fsanitize=address -fno-omit-frame-pointer -g -O0' \
  rpmbuild -bc --short-circuit --nocheck --define '_topdir /root/rpmbuild' "$SPEC" || true


# ── 10. 定位 BUILD 目录 ──
BUILD_DIR=$(ls -d /root/rpmbuild/BUILD/*/ 2>/dev/null | head -1)
if [ -z "$BUILD_DIR" ]; then
    echo "ERROR: rpmbuild BUILD 目录为空" >&2
    exit 1
fi
echo ">>> BUILD 目录: $BUILD_DIR"

# ── 11. 复制到 /workspace 并写标记 ──
rm -rf "$DEST"
cp -a "$BUILD_DIR" "$DEST"
touch "$MARKER"

echo "OE_SOURCE_READY=$DEST"
"""

    def _build_batch_script(
        self,
        test_files: list[dict],
        include_flags: str,
        extra_packages: list[str] | None,
        link_flags: str = "",
        src_include_dirs: list[str] | None = None,
        coverage_mode: bool = False,
        coverage_src_files: list[str] | None = None,
    ) -> str:
        """构建批量编译+执行的 shell 脚本

        yum 安装 -devel 包后动态扫描 .so 推导 link flags，
        每个测试用 subshell + timeout 隔离，一个崩溃不影响其他测试。
        """
        parts: list[str] = []
        parts.append("_DYN_LIBS=''")

        # 项目源码头文件可能用 EXPORT 等构建系统宏，独立编译时需定义为空
        if include_flags and BUILD_SYSTEM_MACRO_OVERRIDES:
            include_flags += f" {BUILD_SYSTEM_MACRO_OVERRIDES}"

        # 安装额外依赖（仅 1 次）+ 动态推导 link flags
        if extra_packages:
            pkg_str = " ".join(extra_packages)
            parts.append(f"{_YUM_INSTALL_CMD} {pkg_str} > /dev/null 2>&1")
            # 动态推导：从刚安装的包中扫描 .so，提取 -lXXX 作为兜底
            # 只查我们安装的包，不扫所有 -devel（避免 glibc-devel 的垃圾库如 libthread_db）
            parts.append(
                f"_DYN_LIBS=$(rpm -ql {pkg_str} 2>/dev/null"
                " | grep -E '/lib(64)?/lib[^/]+\\.so$'"
                " | xargs -r -n1 basename"
                " | sed 's/^lib//;s/\\.so$//' | sort -u"
                " | awk '{printf \"-l%s \", $0}')"
            )

        # NOTE: 曾有将冲突源码头文件 rename 为 .bak 的逻辑（避免与 devel 包同名头文件冲突）。
        # 已删除该逻辑：工具不应修改被测项目源码，且 _grep_include_directive 已能
        # 从源码提取正确的 #include 写法（如 <attr/attributes.h>），不会产生路径冲突。

        # 覆盖率模式：在项目目录内用构建系统编译带仪测码的 .o 文件
        # coverage_src_files 传来的是源文件路径，从中推导项目目录
        cov_obj_var = ""  # shell 变量名，存放收集到的 .o/.a 路径
        if coverage_mode and coverage_src_files:
            # 从源文件路径推导项目目录：/workspace/attr/libattr/libattr.c → /workspace/attr
            src = coverage_src_files[0]
            # 取 /workspace/XXXX 部分
            ws_parts = src.split("/workspace/")
            if len(ws_parts) > 1:
                proj_name = ws_parts[1].split("/")[0]
                proj_dir = f"/workspace/{proj_name}"
            else:
                proj_dir = os.path.dirname(src)

            cov_flags = "-fprofile-instr-generate -fcoverage-mapping"
            cov_obj_var = "_COV_OBJS"

            parts.append("# ── 覆盖率构建：在项目目录内编译带仪测码的目标文件 ──")
            parts.append("_COV_BUILD_OK=0")
            parts.append("_COV_OBJS=''")
            # 安装构建依赖（autopoint 来自 gettext-devel，很多项目 configure.ac 需要）
            parts.append(
                f"{_YUM_INSTALL_CMD} gettext-devel > /dev/null 2>&1"
            )
            # 必须 clean + 重新 configure，否则 libtool 缓存的 gcc 导致链接阶段
            # 不认 -fprofile-instr-generate（Clang 专属 flag），整个 make 失败
            parts.append(
                f"(cd {proj_dir} && "
                # autotools: 需要 configure 生成 config.h
                f"(test -f configure || autoreconf -fi 2>&1 | tail -3 || "
                f"bash autogen.sh 2>&1 | tail -3 || true) && "
                f"test -f configure && "
                f"make clean > /dev/null 2>&1; "
                f"CC=clang CFLAGS='{cov_flags} -g -O0' "
                f"./configure --quiet 2>&1 | tail -5 && "
                f"make CC=clang CFLAGS='{cov_flags} -g -O0' -j$(nproc) 2>&1 | tail -5"
                f") && _COV_BUILD_OK=1 || "
                f"echo '[Coverage] 项目构建失败' >&2"
            )
            # 收集带仪测的库文件：优先 .a 静态库，
            # libtool 项目可能只产 .so（在 .libs/ 下），也收集 .libs/*.o
            parts.append(
                f"if [ $_COV_BUILD_OK -eq 1 ]; then "
                f"_COV_OBJS=$(find {proj_dir} "
                f"\\( -name '*.a' -o -path '*/.libs/*.o' \\) "
                f"! -path '*/test/*' 2>/dev/null "
                f"| tr '\\n' ' '); "
                f"echo \"[Coverage] 收集到仪测对象: $_COV_OBJS\"; "
                f"fi"
            )

        for tf in test_files:
            filename = tf["filename"]
            file_type = tf.get("type", "c")
            basename = os.path.splitext(filename)[0]

            parts.append(f"echo '{self._MARKER_START} {filename}'")

            if file_type == "c":
                # clang-tidy 自动修复（仅安全检查项，不改逻辑）
                tidy_checks = "-*,bugprone-*,misc-*,readability-implicit-bool-conversion"
                parts.append(
                    f"clang-tidy --fix --fix-errors --quiet "
                    f"--checks='{tidy_checks}' "
                    f"{filename} -- {include_flags} -Wall 2>/dev/null || true"
                )
                # 覆盖率模式：链接已仪测的 .o 文件
                if coverage_mode and coverage_src_files:
                    cov_flags = "-fprofile-instr-generate -fcoverage-mapping"
                    compile_cmd = (
                        f"clang {cov_flags} {CRASH_DIAG_CFLAGS} -o {basename} {filename} "
                        f"${cov_obj_var} "
                        f"{include_flags} "
                        f"-Wall -Wno-error -Wno-deprecated-declarations -lpthread {link_flags}"
                    )
                    parts.append(
                        f"if [ $_COV_BUILD_OK -eq 1 ]; then "
                        f"(({compile_cmd} 2>&1) && "
                        f"(LLVM_PROFILE_FILE={basename}.profraw "
                        f"{CRASH_DIAG_ENV} "
                        f"timeout {TIMEOUT_TEST_EXEC} ./{basename} 2>&1; "
                        f"_cov_exit=$?; "
                        f"llvm-profdata merge -sparse {basename}.profraw "
                        f"-o {basename}.profdata 2>/dev/null && "
                        f"llvm-cov export ./{basename} "
                        f"-instr-profile={basename}.profdata "
                        f"--format=lcov > {basename}.lcov 2>/dev/null; "
                        f"exit $_cov_exit)); "
                        f"echo '{self._MARKER_END} {filename}' $?; "
                        f"else "
                        # 构建失败时回退到标准模式
                        f"echo '[Coverage] 构建失败，回退标准模式' >&2; "
                    )
                    # 回退的标准编译
                    std_compile = (
                        f"clang {CRASH_DIAG_CFLAGS} -o {basename} {filename} "
                        f"{include_flags} "
                        f"-Wall -Wno-error -Wno-deprecated-declarations -lpthread {link_flags} $_DYN_LIBS"
                    )
                    parts.append(
                        f"({std_compile} 2>&1 && "
                        f"{CRASH_DIAG_ENV} "
                        f"timeout {TIMEOUT_TEST_EXEC} ./{basename} 2>&1); "
                        f"echo '{self._MARKER_END} {filename}' $?; "
                        f"fi"
                    )
                else:
                    # 标准模式：链接 .so
                    compile_cmd = (
                        f"clang {CRASH_DIAG_CFLAGS} -o {basename} {filename} "
                        f"{include_flags} "
                        f"-Wall -Wno-error -Wno-deprecated-declarations -lpthread {link_flags} $_DYN_LIBS"
                    )
                    parts.append(
                        f"({compile_cmd} 2>&1 || "
                        f"(clang -fsyntax-only -fixit {filename} {include_flags} 2>/dev/null && "
                        f"{compile_cmd} 2>&1) && "
                        f"{CRASH_DIAG_ENV} "
                        f"timeout {TIMEOUT_TEST_EXEC} ./{basename} 2>&1); "
                        f"echo '{self._MARKER_END} {filename}' $?"
                    )
            elif file_type == "sh":
                parts.append(
                    f"(timeout {TIMEOUT_TEST_EXEC} bash {filename} 2>&1); "
                    f"echo '{self._MARKER_END} {filename}' $?"
                )



        return "\n".join(parts) + "\n"

    def _parse_batch_output(self, raw_output: str, test_files: list[dict]) -> list[dict]:
        """解析批量执行的输出，按标记分割每个测试的结果"""
        results: list[dict] = []

        for tf in test_files:
            filename = tf["filename"]
            file_type = tf.get("type", "c")

            # 提取该测试的输出段
            start_tag = f"{self._MARKER_START} {filename}"
            end_tag = f"{self._MARKER_END} {filename}"

            start_idx = raw_output.find(start_tag)
            end_idx = raw_output.find(end_tag)

            if start_idx == -1 or end_idx == -1:
                # 测试可能因容器级崩溃未执行
                results.append({
                    "filename": filename,
                    "phase": "run",
                    "success": False,
                    "exit_code": -1,
                    "stdout": "",
                    "stderr": "批量执行中未找到该测试的输出",
                    "duration": 0,
                })
                continue

            # 提取输出内容（标记行之间）
            test_output = raw_output[start_idx + len(start_tag):end_idx].strip()

            # 从 end_tag 行提取 exit code（截到行尾，避免 +N 捞到下一行碎片）
            line_end = raw_output.find('\n', end_idx)
            if line_end == -1:
                line_end = len(raw_output)
            end_line = raw_output[end_idx:line_end]
            exit_code = -1
            with contextlib.suppress(ValueError, IndexError):
                exit_code = int(end_line.split()[-1])

            # 判断阶段：C 文件编译失败 vs 运行失败
            phase = "run"
            if file_type == "c" and exit_code != 0:
                # 如果输出中有典型编译错误特征，标记为 compile 阶段
                compile_keywords = (
                    "undefined reference", "undeclared", "expected",
                    "implicit declaration", "redefinition",
                    "conflicting types", "no such file", "cannot find",
                )
                if "error:" in test_output and any(
                    kw in test_output for kw in compile_keywords
                ):
                    phase = "compile"

            results.append({
                "filename": filename,
                "phase": phase,
                "success": exit_code == 0,
                "exit_code": exit_code,
                "stdout": test_output,
                "stderr": "",
                "duration": 0,
            })

        return results

    def _discover_workspace(self, scan_dir: str, workspace_root: str) -> tuple[str, list[str]]:
        """一次 os.walk 扫描项目目录，收集头文件目录（-I flags）

        不收集 .c 源文件——链接系统 .so（-lcap 等）即可。

        Args:
            scan_dir: 实际扫描的目录（项目目录 or workspace）
            workspace_root: workspace 根目录（容器内映射为 /workspace）

        Returns:
            (include_flags, include_dirs): 编译用 -I 参数字符串 + 目录列表
        """
        include_dirs: set[str] = set()

        for root, _dirs, files in os.walk(scan_dir):
            rel_root = os.path.relpath(root, workspace_root)
            # 路径段列表，用于精确匹配
            parts = rel_root.replace("\\", "/").split("/")
            # 跳过测试目录、公共测试库目录
            skip = (
                any(p.endswith(pat) for p in parts for pat in TEST_DIR_EXCLUDE_PATTERNS)
                or TEST_LIB_DIR_NAME in parts  # 精确匹配路径段，不匹配 "libuuid" 等
            )

            if not skip:
                for f in files:
                    if f.endswith(".h"):
                        include_dirs.add(f"/workspace/{rel_root}")

        dirs = sorted(include_dirs)
        flags = " ".join(f"-I {d}" for d in dirs) if dirs else ""
        return flags, dirs

    def cleanup(self):
        """清理测试镜像"""
        try:
            subprocess.run(
                [_DOCKER, "rmi", self.test_image],
                capture_output=True,
                timeout=TIMEOUT_DOCKER_CLEANUP,
            )
            logger.info(f"已清理镜像: {self.test_image}")
        except Exception as e:
            logger.warning(f"清理镜像失败: {e}")
