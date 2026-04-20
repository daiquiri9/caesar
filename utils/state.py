"""状态持久化模块

管理 pipeline 的断点续跑状态：state.json 的加载、保存、恢复。
从 orchestrator.py 拆分出来，职责单一化。
"""

import contextlib
import json
import logging
import os
import shutil

from models import InterfaceCatalog

logger = logging.getLogger(__name__)


class StatePersister:
    """Pipeline 状态持久化管理器

    负责 state.json 的：
      - 原子写入（tmp → rename）
      - 自动备份（覆盖前先 .bak）
      - 断点恢复（.bak fallback）
      - structural_analysis.json 加载
    """

    def __init__(self, output_dir: str, clean: bool = False):
        self.output_dir = output_dir
        self.state_file = os.path.join(output_dir, "state.json")

        if clean and os.path.isfile(self.state_file):
            bak = self.state_file + ".bak"
            shutil.copy2(self.state_file, bak)
            os.remove(self.state_file)
            # 同时删除 .bak，避免 load 自动恢复把 --clean 抵消
            if os.path.isfile(bak):
                os.remove(bak)
            logger.info("--clean: 已备份 state.json → .bak 并清除，从头开始")

    def load(self) -> dict:
        """加载上次运行状态（支持断点续跑）

        优先加载 state.json，如果不存在则尝试从 state.json.bak 恢复。
        """
        target = self.state_file
        bak = self.state_file + ".bak"

        if not os.path.isfile(target) and os.path.isfile(bak):
            logger.warning("state.json 不存在，从 .bak 自动恢复")
            shutil.copy2(bak, target)

        if os.path.isfile(target):
            try:
                with open(target, encoding="utf-8") as f:
                    state = json.load(f)
                logger.info(
                    f"恢复上次状态: 第 {state.get('current_round', 0)} 轮, "
                    f"阶段: {state.get('phase', 'unknown')}"
                )
                return state
            except Exception as e:
                logger.warning(f"状态文件加载失败，将从头开始: {e}")
        return {}

    def save(self, state: dict):
        """保存当前运行状态（原子写入 + 自动备份）

        写入前自动将现有 state.json 备份为 state.json.bak，
        防止误删或损坏时无法恢复。
        """
        os.makedirs(os.path.dirname(self.state_file) or ".", exist_ok=True)
        # 备份上一份 state（覆盖旧 .bak）
        if os.path.isfile(self.state_file):
            bak_path = self.state_file + ".bak"
            with contextlib.suppress(OSError):
                shutil.copy2(self.state_file, bak_path)
        # 原子写入：先写临时文件再 rename，防止中途 kill 导致损坏
        tmp_path = self.state_file + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, self.state_file)

    @staticmethod
    def restore_catalog(state: dict) -> InterfaceCatalog | None:
        """从 state dict 还原 InterfaceCatalog（断点续跑兼容）"""
        raw = state.get("interfaces")
        if raw is None:
            return None
        return InterfaceCatalog.from_dict(raw)

    def load_structural(self) -> dict:
        """加载 tree-sitter 结构化分析数据（供 context_builder 精准上下文注入）"""
        structural_path = os.path.join(self.output_dir, "structural_analysis.json")
        if os.path.isfile(structural_path):
            try:
                with open(structural_path, encoding="utf-8") as f:
                    return json.load(f)
            except Exception as e:
                logger.warning(f"加载结构化分析数据失败: {e}")
        return {}
