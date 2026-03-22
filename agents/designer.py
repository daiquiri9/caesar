"""Designer Agent

基于接口清单生成全量测试用例（fun/abn/sec）。
生成文本用例 (.md) 和自动化用例 (.c/.sh)，一一对应。
"""

import json
import logging
import os

from llm_client import LLMClient

logger = logging.getLogger(__name__)

# 每次调用 LLM 处理的接口数量上限
INTERFACES_PER_BATCH = 5


class DesignerAgent:
    """测试用例生成 Agent"""

    def __init__(self, llm: LLMClient, prompts_dir: str):
        self.llm = llm
        self.prompts_dir = prompts_dir
        self._system_prompt = self._load_prompt("designer.md")

    def _load_prompt(self, filename: str) -> str:
        path = os.path.join(self.prompts_dir, filename)
        with open(path, "r", encoding="utf-8") as f:
            return f.read()

    def run(
        self,
        interfaces: dict,
        output_dir: str,
        feedback: list[dict] | None = None,
    ) -> list[dict]:
        """生成测试用例

        Args:
            interfaces: 接口清单
            output_dir: 输出目录 ([proj]_test/)
            feedback: reviewer/runner 反馈的问题列表

        Returns:
            生成的测试文件信息列表
        """
        project_name = interfaces.get("project", "unknown")
        interface_list = interfaces.get("interfaces", [])
        logger.info(f"[Designer] 开始生成测试用例，项目: {project_name}")

        os.makedirs(output_dir, exist_ok=True)
        all_test_cases = []

        if feedback:
            # 修复模式：只重新生成有问题的用例
            logger.info(f"[Designer] 修复模式，{len(feedback)} 个问题需要修正")
            test_cases = self._fix_test_cases(
                project_name, interfaces, feedback, output_dir
            )
            all_test_cases.extend(test_cases)
        else:
            # 全量生成模式：按批次处理接口
            batches = self._batch_interfaces(interface_list)
            logger.info(f"[Designer] 全量生成，{len(interface_list)} 个接口，{len(batches)} 批")

            for batch_idx, batch in enumerate(batches):
                logger.info(
                    f"[Designer] 处理批次 {batch_idx + 1}/{len(batches)} "
                    f"({len(batch)} 个接口)"
                )
                test_cases = self._generate_batch(project_name, batch, output_dir)
                all_test_cases.extend(test_cases)

        # 写入文件
        written_files = self._write_test_files(all_test_cases, output_dir)

        logger.info(f"[Designer] 生成完成，共 {len(written_files)} 个测试文件")
        return written_files

    def _batch_interfaces(self, interfaces: list) -> list[list]:
        """将接口列表分批"""
        batches = []
        for i in range(0, len(interfaces), INTERFACES_PER_BATCH):
            batches.append(interfaces[i : i + INTERFACES_PER_BATCH])
        return batches

    def _generate_batch(
        self, project_name: str, interfaces: list, output_dir: str
    ) -> list[dict]:
        """为一批接口生成测试用例"""
        interfaces_text = json.dumps(interfaces, ensure_ascii=False, indent=2)

        user_message = f"""请为以下接口生成测试用例。项目名: {project_name}

## 接口列表

{interfaces_text}

## 要求

1. 每个接口必须生成 fun、abn、sec 三类用例（各至少 1 个）
2. CLI 相关测试优先使用 shell 脚本 (.sh)
3. API/库函数测试使用 C 代码 (.c)
4. 必须使用 prompt 中定义的自定义测试框架，不要使用任何第三方测试框架
5. 用例编号格式: test_{project_name}_[fun|abn|sec].NNN
6. 每个用例必须包含 text_content（md 格式）和 code_content（c 或 sh）

请返回 JSON 格式的测试用例列表。
"""
        messages = [
            {"role": "system", "content": self._system_prompt},
            {"role": "user", "content": user_message},
        ]

        result = self.llm.chat_json(messages)
        return result.get("test_cases", [])

    def _fix_test_cases(
        self,
        project_name: str,
        interfaces: dict,
        feedback: list[dict],
        output_dir: str,
    ) -> list[dict]:
        """根据反馈修复测试用例"""
        # 读取需要修复的文件现有内容
        files_to_fix = set()
        for issue in feedback:
            filename = issue.get("file", issue.get("filename", ""))
            if filename:
                files_to_fix.add(filename)

        existing_content = {}
        for filename in files_to_fix:
            filepath = os.path.join(output_dir, filename)
            if os.path.isfile(filepath):
                with open(filepath, "r", encoding="utf-8") as f:
                    existing_content[filename] = f.read()

        feedback_text = json.dumps(feedback, ensure_ascii=False, indent=2)
        existing_text = json.dumps(existing_content, ensure_ascii=False, indent=2)
        interfaces_text = json.dumps(
            interfaces.get("interfaces", [])[:10], ensure_ascii=False, indent=2
        )

        user_message = f"""以下测试用例有问题，需要修复。项目名: {project_name}

## 问题反馈

{feedback_text}

## 现有文件内容

{existing_text}

## 接口参考

{interfaces_text}

## 要求

1. 只修复有问题的用例，保持其他用例不变
2. 返回修复后的完整用例内容
3. 必须使用自定义测试框架，不要使用任何第三方测试框架
4. 确保修复后能编译通过并正确执行

请返回 JSON 格式的修复后测试用例列表。
"""
        messages = [
            {"role": "system", "content": self._system_prompt},
            {"role": "user", "content": user_message},
        ]

        result = self.llm.chat_json(messages)
        return result.get("test_cases", [])

    def _write_test_files(self, test_cases: list[dict], output_dir: str) -> list[dict]:
        """将测试用例写入文件

        Returns:
            写入的文件信息列表
        """
        written = []
        counters = {"fun": 0, "abn": 0, "sec": 0}

        for tc in test_cases:
            tc_id = tc.get("id", "")
            category = tc.get("category", "fun")
            code_type = tc.get("code_type", "sh")
            text_content = tc.get("text_content", "")
            code_content = tc.get("code_content", "")

            if not tc_id:
                # 自动生成 ID
                counters[category] = counters.get(category, 0) + 1
                tc_id = f"test_unknown_{category}.{counters[category]:03d}"

            # 写入文本用例
            md_filename = f"{tc_id}.md"
            md_path = os.path.join(output_dir, md_filename)
            if text_content:
                with open(md_path, "w", encoding="utf-8") as f:
                    f.write(text_content)
                written.append({"filename": md_filename, "type": "md"})

            # 写入自动化用例
            code_ext = ".c" if code_type == "c" else ".sh"
            code_filename = f"{tc_id}{code_ext}"
            code_path = os.path.join(output_dir, code_filename)
            if code_content:
                with open(code_path, "w", encoding="utf-8") as f:
                    f.write(code_content)
                # 给 shell 脚本加执行权限
                if code_type == "sh":
                    os.chmod(code_path, 0o755)
                written.append({
                    "filename": code_filename,
                    "type": code_type,
                    "dependencies": tc.get("dependencies", []),
                })

        logger.info(f"[Designer] 写入 {len(written)} 个文件到 {output_dir}")
        return written
