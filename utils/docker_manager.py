"""Docker 容器管理模块

管理测试容器的构建、运行和清理。
基于 openEuler 24.03-LTS-SP1 镜像。
"""

import contextlib
import logging
import os
import subprocess
import time

from constants import (
    TEST_DIR_EXCLUDE_PATTERNS,
    TEST_FILE_PREFIX,
    TEST_LIB_DIR_NAME,
    TIMEOUT_DOCKER_BUILD,
    TIMEOUT_DOCKER_CLEANUP,
    TIMEOUT_DOCKER_INSPECT,
    TIMEOUT_TEST_EXEC,
)

logger = logging.getLogger(__name__)

_YUM_INSTALL_CMD = "yum install -y --skip-broken"

# 容器复用：用命名容器避免每次重新 yum install
_CONTAINER_NAME_PREFIX = "caesar_runner"


def _derive_link_flags(packages: list[str] | None) -> str:
    """从依赖列表推导链接 flags

    支持两种格式：
    - yum provides: '*/uuid.h' → -luuid
    - 包名: 'libuuid-devel' → -luuid
    """
    if not packages:
        return ""
    _SKIP = {"glibc", "c", "m", "pthread", "rt", "dl"}  # 编译器自动链接
    flags = []
    for pkg in packages:
        name = ""
        if pkg.startswith("*/"):
            # yum provides 模式：*/uuid.h → uuid, */curl/curl.h → curl
            header = pkg[2:]  # 去掉 */
            name = header.split("/")[0].removesuffix(".h")
        elif pkg.endswith("-devel") and pkg.startswith("lib"):
            # 传统包名模式：libuuid-devel → uuid
            name = pkg.removesuffix("-devel").removeprefix("lib")
        if name and name not in _SKIP:
            flags.append(f"-l{name}")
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

    def image_exists(self) -> bool:
        """检查测试镜像是否已存在"""
        try:
            result = subprocess.run(
                ["docker", "image", "inspect", self.test_image],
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
                ["docker", "build", "-t", self.test_image, "-f", dockerfile_path, "."],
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
            "docker", "run", "--rm",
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
                text=True,
                timeout=timeout,
            )
            duration = time.time() - start_time

            return RunResult(
                exit_code=result.returncode,
                stdout=result.stdout,
                stderr=result.stderr,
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
        include_flags, source_files = self._discover_workspace(scan_dir, workspace_dir)

        if include_flags:
            logger.info(f"自动发现头文件目录: {include_flags}")
        if source_files:
            logger.info(f"自动发现源文件: {source_files}")

        # 从 -devel 包推导链接 flags（如 libuuid-devel → -luuid）
        link_flags = _derive_link_flags(extra_packages)

        # 构建批量执行脚本并写入文件（避免 bash -c 参数过长导致容器启动失败）
        batch_script = self._build_batch_script(
            test_files, include_flags, source_files, extra_packages,
            link_flags=link_flags,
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
                    ["docker", "exec", "-w", workdir, container_name,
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
            ["docker", "inspect", container_name],
            capture_output=True, timeout=TIMEOUT_DOCKER_INSPECT,
        )

        if inspect.returncode != 0:
            # 首次：创建并启动容器（sleep infinity 保活）
            logger.info(f"[DockerManager] 创建复用容器: {container_name}")
            subprocess.run(
                ["docker", "run", "-d", "--name", container_name,
                 "-v", f"{workspace_dir}:/workspace",
                 self.test_image, "sleep", "infinity"],
                capture_output=True, timeout=30,
            )
            self._container_ready = False
        else:
            # 容器存在但可能已停止
            subprocess.run(
                ["docker", "start", container_name],
                capture_output=True, timeout=10,
            )

        # 首次安装依赖
        if not self._container_ready and extra_packages:
            pkg_str = " ".join(extra_packages)
            install_cmd = f"{_YUM_INSTALL_CMD} {pkg_str}"
            logger.info(f"[DockerManager] 安装依赖（仅首次）: {pkg_str}")
            try:
                subprocess.run(
                    ["docker", "exec", container_name,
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
                ["docker", "exec", "-w", workdir, container_name,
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

    def _build_batch_script(
        self,
        test_files: list[dict],
        include_flags: str,
        source_files: list[str],
        extra_packages: list[str] | None,
        link_flags: str = "",
    ) -> str:
        """构建批量编译+执行的 shell 脚本

        源文件预编译为静态库（一次），每个测试只做链接。
        每个测试用 subshell + timeout 隔离，一个崩溃不影响其他测试。
        """
        parts: list[str] = []

        # 安装额外依赖（仅 1 次）
        if extra_packages:
            pkg_str = " ".join(extra_packages)
            parts.append(f"{_YUM_INSTALL_CMD} {pkg_str} > /dev/null 2>&1")

        # 预编译项目源文件为静态库（仅 1 次，所有测试共享）
        lib_name = "_caesar_project.a"
        if source_files:
            parts.append("# 预编译项目源文件（逐个编译，记录失败的）")
            parts.append("_COMPILE_FAILED=''")
            for src in source_files:
                basename = os.path.basename(src)
                parts.append(
                    f"if ! clang -c {src} {include_flags} -Wall -Wno-error 2>/tmp/_cc_err.txt; then"
                    f" echo '[WARN] 源文件编译失败: {basename}' >&2;"
                    f" cat /tmp/_cc_err.txt >&2;"
                    f" _COMPILE_FAILED=\"$_COMPILE_FAILED {basename}\";"
                    f" fi"
                )
            parts.append(f"ar rcs {lib_name} *.o 2>/dev/null || true")
            parts.append("rm -f *.o /tmp/_cc_err.txt")
            parts.append('[ -n "$_COMPILE_FAILED" ] && echo "[WARN] 以下源文件未编入静态库:$_COMPILE_FAILED" >&2')
            lib_link = lib_name
        else:
            lib_link = ""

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
                # 编译测试文件并链接静态库
                compile_cmd = (
                    f"clang -o {basename} {filename} {lib_link} "
                    f"{include_flags} "
                    f"-Wall -Wno-error -lpthread {link_flags}"
                )
                parts.append(
                    f"({compile_cmd} 2>&1 || "
                    f"(clang -fsyntax-only -fixit {filename} {include_flags} 2>/dev/null && "
                    f"{compile_cmd} 2>&1) && "
                    f"timeout {TIMEOUT_TEST_EXEC} ./{basename} 2>&1); "
                    f"echo '{self._MARKER_END} {filename}' $?"
                )
            elif file_type == "sh":
                parts.append(
                    f"(timeout {TIMEOUT_TEST_EXEC} bash {filename} 2>&1); "
                    f"echo '{self._MARKER_END} {filename}' $?"
                )

        # 清理静态库
        if source_files:
            parts.append(f"rm -f {lib_name}")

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
        """一次 os.walk 扫描项目目录，同时收集头文件目录和源文件

        Args:
            scan_dir: 实际扫描的目录（项目目录 or workspace）
            workspace_root: workspace 根目录（容器内映射为 /workspace）

        Returns:
            (include_flags, source_files) — 编译用 -I 参数字符串 + 容器内源文件列表
        """
        include_dirs: set[str] = set()
        source_files: list[str] = []

        for root, _dirs, files in os.walk(scan_dir):
            rel_root = os.path.relpath(root, workspace_root)
            # 路径段列表，用于精确匹配
            parts = rel_root.replace("\\", "/").split("/")
            # 跳过测试目录、公共测试库目录
            skip = (
                any(p.endswith(pat) for p in parts for pat in TEST_DIR_EXCLUDE_PATTERNS)
                or TEST_LIB_DIR_NAME in parts  # 精确匹配路径段，不匹配 "libuuid" 等
            )

            for f in files:
                if f.endswith(".h"):
                    container_path = f"/workspace/{rel_root}"
                    if not skip:
                        include_dirs.add(container_path)
                elif f.endswith(".c") and not f.startswith(TEST_FILE_PREFIX) and not skip:
                    source_files.append(f"/workspace/{rel_root}/{f}")

        include_flags = " ".join(f"-I {d}" for d in sorted(include_dirs)) if include_dirs else ""
        return include_flags, sorted(source_files)

    def cleanup(self):
        """清理测试镜像"""
        try:
            subprocess.run(
                ["docker", "rmi", self.test_image],
                capture_output=True,
                timeout=TIMEOUT_DOCKER_CLEANUP,
            )
            logger.info(f"已清理镜像: {self.test_image}")
        except Exception as e:
            logger.warning(f"清理镜像失败: {e}")
