"""Agent 抽象基类

定义所有 Agent 共享的初始化模式和工具方法，确保：
1. 统一的 __init__(llm, prompts_dir) 签名
2. 通用的 _load_prompt() 不再在每个 Agent 中重复
3. 新增 Agent 只需继承 BaseAgent 并实现业务逻辑
"""

from __future__ import annotations

import os
from abc import ABC

from constants import LLMBackend


class BaseAgent(ABC):
    """所有 LLM 驱动的 Agent 的抽象基类

    子类通过 super().__init__(llm, prompts_dir) 获得：
      - self.llm: LLM 客户端（任何实现 LLMBackend Protocol 的对象）
      - self.prompts_dir: 提示词目录
      - self._load_prompt(): 加载提示词文件
    """

    def __init__(self, llm: LLMBackend, prompts_dir: str):
        self.llm = llm
        self.prompts_dir = prompts_dir

    def _load_prompt(self, filename: str) -> str:
        """从 prompts 目录加载系统提示词"""
        path = os.path.join(self.prompts_dir, filename)
        with open(path, encoding="utf-8") as f:
            return f.read()
