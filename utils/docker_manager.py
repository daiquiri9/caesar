"""Docker 容器管理模块

管理测试容器的构建、运行和清理。
基于 openEuler 24.03-LTS-SP1 镜像。
"""

import logging
import os
import subprocess
import time

from constants import (
    TEST_DIR_EXCLUDE_PATTERNS,
    TEST_FILE_PREFIX,
    TIMEOUT_DOCKER_BUILD,
    TIMEOUT_DOCKER_CLEANUP,
    TIMEOUT_DOCKER_INSPECT,
)

logger = logging.getLogger(__name__)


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

    def __init__(self, config: dict):
        runner_cfg = config.get("runner", {})
        self.base_image = runner_cfg.get("base_image", "openeuler:24.03-lts-sp1")
        self.test_image = runner_cfg.get("test_image", "oetest:latest")
        self._image_built = False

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
            command = f"yum install -y {pkg_str} > /dev/null 2>&1; {command}"

        docker_cmd = [
            "docker", "run", "--rm",
            "-v", f"{workspace_dir}:/workspace",
            "-w", f"/workspace/{test_basename}",
            self.test_image,
            "bash", "-c", command,
        ]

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

    def run_tests(self, test_dir: str, test_files: list[dict], extra_packages: list[str] | None = None) -> list[dict]:
        """在容器内编译并执行测试文件

        Args:
            test_dir: 测试目录路径
            test_files: 测试文件信息列表 [{"filename": "test_xxx.c", "type": "c"}, ...]
            extra_packages: 容器运行时需要额外安装的包

        Returns:
            执行结果列表
        """
        results = []

        # 自动发现项目源码中的头文件目录，生成 -I 参数
        abs_test_dir = os.path.abspath(test_dir)
        workspace_dir = os.path.dirname(abs_test_dir)
        include_flags = self._discover_include_dirs(workspace_dir)
        source_files = self._discover_source_files(workspace_dir)

        if include_flags:
            logger.info(f"自动发现头文件目录: {include_flags}")
        if source_files:
            logger.info(f"自动发现源文件: {source_files}")

        # LLVM 覆盖率编译参数
        cov_flags = "-fprofile-instr-generate -fcoverage-mapping"

        for tf in test_files:
            filename = tf["filename"]
            file_type = tf.get("type", "c")

            if file_type == "c":
                # 编译：测试文件 + 被测源码，带覆盖率插桩
                basename = os.path.splitext(filename)[0]
                src_str = " ".join(source_files)
                compile_cmd = (
                    f"clang -o {basename} {filename} {src_str} "
                    f"{include_flags} {cov_flags} "
                    f"-Wall -Wno-error -lpthread 2>&1"
                )
                compile_result = self.run_command_in_container(
                    test_dir, compile_cmd, extra_packages=extra_packages,
                )

                if not compile_result.success:
                    results.append({
                        "filename": filename,
                        "phase": "compile",
                        "success": False,
                        "exit_code": compile_result.exit_code,
                        "stdout": compile_result.stdout,
                        "stderr": compile_result.stderr,
                        "duration": compile_result.duration,
                    })
                    continue

                # 执行（设置 LLVM_PROFILE_FILE 收集覆盖率数据）
                run_cmd = (
                    f"LLVM_PROFILE_FILE='{basename}.profraw' "
                    f"./{basename} 2>&1"
                )
                run_result = self.run_command_in_container(test_dir, run_cmd)
                results.append({
                    "filename": filename,
                    "phase": "run",
                    "success": run_result.success,
                    "exit_code": run_result.exit_code,
                    "stdout": run_result.stdout,
                    "stderr": run_result.stderr,
                    "duration": run_result.duration,
                })

            elif file_type == "sh":
                # 直接执行
                run_cmd = f"bash {filename} 2>&1"
                run_result = self.run_command_in_container(
                    test_dir, run_cmd, extra_packages=extra_packages,
                )
                results.append({
                    "filename": filename,
                    "phase": "run",
                    "success": run_result.success,
                    "exit_code": run_result.exit_code,
                    "stdout": run_result.stdout,
                    "stderr": run_result.stderr,
                    "duration": run_result.duration,
                })

        return results

    def _discover_include_dirs(self, workspace_dir: str) -> str:
        """扫描 workspace 下所有 .h 文件，收集其所在目录作为 -I 参数

        Args:
            workspace_dir: 宿主机上的 workspace 目录

        Returns:
            编译用的 -I 参数字符串，如 "-I /workspace/obmm/src/libobmm"
        """
        include_dirs = set()
        for root, _dirs, files in os.walk(workspace_dir):
            for f in files:
                if f.endswith(".h"):
                    # 转换为容器内路径
                    rel_path = os.path.relpath(root, workspace_dir)
                    container_path = f"/workspace/{rel_path}"
                    include_dirs.add(container_path)

        # 排除测试目录本身
        include_dirs = {
            d for d in include_dirs
            if not any(pat in d for pat in TEST_DIR_EXCLUDE_PATTERNS)
        }

        if not include_dirs:
            return ""

        return " ".join(f"-I {d}" for d in sorted(include_dirs))

    def _discover_source_files(self, workspace_dir: str) -> list[str]:
        """扫描 workspace 下项目源码 .c 文件（排除测试文件）

        Args:
            workspace_dir: 宿主机上的 workspace 目录

        Returns:
            容器内源文件路径列表，如 ["/workspace/obmm/src/libobmm/libobmm.c"]
        """
        source_files = []
        for root, _dirs, files in os.walk(workspace_dir):
            # 跳过测试目录和公共库目录
            rel_root = os.path.relpath(root, workspace_dir)
            if any(pat in rel_root for pat in TEST_DIR_EXCLUDE_PATTERNS):
                continue
            for f in files:
                if f.endswith(".c") and not f.startswith(TEST_FILE_PREFIX):
                    container_path = f"/workspace/{rel_root}/{f}"
                    source_files.append(container_path)

        return sorted(source_files)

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
