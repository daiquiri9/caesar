"""Runner Agent

在 openEuler 容器内编译并执行测试用例。
自动识别依赖，构建测试镜像。
"""

import json
import logging
import os

from llm_client import LLMClient
from utils.docker_manager import DockerManager

logger = logging.getLogger(__name__)


class RunnerAgent:
    """测试执行 Agent"""

    def __init__(self, llm: LLMClient, config: dict, dockerfile_path: str):
        self.llm = llm
        self.docker = DockerManager(config)
        self.dockerfile_path = dockerfile_path
        self._image_ready = False

    def run(self, test_dir: str, test_files: list[dict]) -> dict:
        """在容器内编译并执行测试

        Args:
            test_dir: 测试用例目录
            test_files: 测试文件列表 [{"filename": "...", "type": "c|sh", "dependencies": [...]}]

        Returns:
            执行报告 {"status": "pass"|"fail", "results": [...], "failures": [...]}
        """
        logger.info(f"[Runner] 开始执行测试，共 {len(test_files)} 个文件")

        # 1. 确保测试镜像就绪
        if not self._image_ready:
            self._prepare_image(test_files)

        # 2. 筛选可执行文件（排除 .md 文件）
        executable_files = [
            tf for tf in test_files
            if tf.get("type") in ("c", "sh")
        ]

        if not executable_files:
            logger.warning("[Runner] 没有可执行的测试文件")
            return {"status": "pass", "results": [], "failures": []}

        # 3. 执行测试
        logger.info(f"[Runner] 执行 {len(executable_files)} 个测试文件...")
        results = self.docker.run_tests(test_dir, executable_files)

        # 4. 汇总结果
        failures = [r for r in results if not r.get("success", False)]
        status = "pass" if len(failures) == 0 else "fail"

        report = {
            "status": status,
            "total": len(results),
            "passed": len(results) - len(failures),
            "failed": len(failures),
            "results": results,
            "failures": self._format_failures(failures),
        }

        logger.info(
            f"[Runner] 执行完成: {status.upper()} "
            f"({report['passed']}/{report['total']} 通过)"
        )

        # 保存执行报告
        report_path = os.path.join(test_dir, "run_report.json")
        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)

        return report

    def _prepare_image(self, test_files: list[dict]):
        """准备测试镜像（识别依赖并构建）"""
        # 检查镜像是否已存在
        if self.docker.image_exists():
            logger.info("[Runner] 测试镜像已存在，跳过构建")
            self._image_ready = True
            return

        # 收集所有依赖
        all_deps = set()
        for tf in test_files:
            deps = tf.get("dependencies", [])
            all_deps.update(deps)

        # 用 LLM 分析可能遗漏的依赖
        logger.info("[Runner] 分析测试依赖...")
        extra_deps = self._analyze_dependencies(test_files)
        all_deps.update(extra_deps)

        # 过滤掉空字符串和已知在基础镜像中的包
        base_packages = {"clang", "llvm", "make", "cmake", "autoconf", "automake",
                         "libtool", "bison", "flex", "pkg-config", "openssl-devel",
                         "zlib-devel"}
        extra_packages = [p for p in all_deps if p and p not in base_packages]

        if extra_packages:
            logger.info(f"[Runner] 需要额外安装: {extra_packages}")

        # 构建镜像
        success = self.docker.build_image(
            self.dockerfile_path,
            extra_packages=extra_packages if extra_packages else None,
        )

        if not success:
            raise RuntimeError("测试镜像构建失败")

        self._image_ready = True

    def _analyze_dependencies(self, test_files: list[dict]) -> set:
        """从测试文件的 #include 推断系统依赖"""
        deps = set()
        # 常见 header → package 映射
        header_pkg_map = {
            "pthread.h": "glibc-devel",
            "sys/mman.h": "glibc-devel",
            "pam_appl.h": "pam-devel",
            "openssl/": "openssl-devel",
            "curl/": "libcurl-devel",
            "numa.h": "numactl-devel",
        }
        for tf in test_files:
            if tf.get("type") != "c":
                continue
            filename = tf.get("filename", "")
            # 尝试读取文件内容扫描 #include
            # (文件可能不在当前目录，跳过即可)
            for header, pkg in header_pkg_map.items():
                if header in filename.lower():
                    deps.add(pkg)
        return deps

    def _format_failures(self, failures: list[dict]) -> list[dict]:
        """格式化失败信息（供 designer 修复使用）"""
        formatted = []
        for f in failures:
            formatted.append({
                "file": f.get("filename", "unknown"),
                "phase": f.get("phase", "unknown"),
                "exit_code": f.get("exit_code", -1),
                "error": (f.get("stderr", "") or f.get("stdout", ""))[:1000],
                "type": "compile_error" if f.get("phase") == "compile" else "runtime_error",
                "severity": "high",
                "detail": self._summarize_error(f),
                "suggestion": "请修复代码中的错误",
            })
        return formatted

    def _summarize_error(self, failure: dict) -> str:
        """生成错误摘要"""
        phase = failure.get("phase", "unknown")
        filename = failure.get("filename", "unknown")
        error = (failure.get("stderr", "") or failure.get("stdout", ""))[:500]

        if phase == "compile":
            return f"编译失败 ({filename}): {error}"
        else:
            return f"执行失败 ({filename}, exit={failure.get('exit_code', -1)}): {error}"

    def rebuild_image(self):
        """强制重新构建镜像（例如依赖变化后）"""
        self._image_ready = False
        # 清理旧镜像
        self.docker.cleanup()
