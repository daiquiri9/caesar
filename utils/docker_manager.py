"""Docker 容器管理模块

管理测试容器的构建、运行和清理。
基于 openEuler 24.03-LTS-SP1 镜像。
"""

import logging
import os
import subprocess
import tempfile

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

    def build_image(self, dockerfile_path: str, extra_packages: list[str] = None) -> bool:
        """构建测试镜像

        Args:
            dockerfile_path: Dockerfile 路径
            extra_packages: 额外需要安装的包（项目特定依赖）

        Returns:
            是否构建成功
        """
        if extra_packages:
            # 动态生成包含额外依赖的 Dockerfile
            dockerfile_path = self._create_extended_dockerfile(
                dockerfile_path, extra_packages
            )

        logger.info(f"构建测试镜像: {self.test_image}")
        try:
            result = subprocess.run(
                ["docker", "build", "-t", self.test_image, "-f", dockerfile_path, "."],
                capture_output=True,
                text=True,
                timeout=600,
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

    def _create_extended_dockerfile(
        self, base_dockerfile: str, extra_packages: list[str]
    ) -> str:
        """在基础 Dockerfile 上追加项目特定依赖"""
        with open(base_dockerfile, "r") as f:
            base_content = f.read()

        pkg_str = " ".join(extra_packages)
        extended = base_content.rstrip() + f"\n\n# 项目特定依赖 (由 runner agent 动态添加)\nRUN yum install -y {pkg_str} && yum clean all\n"

        # 写入临时文件（与 base 同目录以确保 docker build context 正确）
        fd = tempfile.NamedTemporaryFile(
            mode="w", suffix=".Dockerfile", dir=os.path.dirname(base_dockerfile),
            delete=False,
        )
        fd.write(extended)
        fd.close()

        logger.info(f"生成扩展 Dockerfile，额外包: {pkg_str}")
        return fd.name

    def run_command_in_container(
        self,
        test_dir: str,
        command: str,
        timeout: int = 120,
    ) -> RunResult:
        """在容器内执行命令

        Args:
            test_dir: 宿主机上的测试目录（将挂载到容器 /tests/）
            command: 要在容器内执行的命令
            timeout: 命令超时（秒）

        Returns:
            RunResult
        """
        import time

        abs_test_dir = os.path.abspath(test_dir)
        # 挂载 test_dir 的父目录（workspace/），使 ../lib/ 可见
        workspace_dir = os.path.dirname(abs_test_dir)
        test_basename = os.path.basename(abs_test_dir)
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

    def run_tests(self, test_dir: str, test_files: list[dict]) -> list[dict]:
        """在容器内编译并执行测试文件

        Args:
            test_dir: 测试目录路径
            test_files: 测试文件信息列表 [{"filename": "test_xxx.c", "type": "c"}, ...]

        Returns:
            执行结果列表
        """
        results = []

        for tf in test_files:
            filename = tf["filename"]
            file_type = tf.get("type", "c")

            if file_type == "c":
                # 编译
                basename = os.path.splitext(filename)[0]
                compile_cmd = f"clang -o {basename} {filename} -Wall -Werror 2>&1"
                compile_result = self.run_command_in_container(test_dir, compile_cmd)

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

                # 执行
                run_cmd = f"./{basename} 2>&1"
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

        return results

    def image_exists(self) -> bool:
        """检查测试镜像是否已存在"""
        try:
            result = subprocess.run(
                ["docker", "image", "inspect", self.test_image],
                capture_output=True,
                timeout=10,
            )
            return result.returncode == 0
        except Exception:
            return False

    def cleanup(self):
        """清理测试镜像"""
        try:
            subprocess.run(
                ["docker", "rmi", self.test_image],
                capture_output=True,
                timeout=30,
            )
            logger.info(f"已清理镜像: {self.test_image}")
        except Exception as e:
            logger.warning(f"清理镜像失败: {e}")
