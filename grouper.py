"""接口分组模块

将接口按功能关系分组，使测试生成以组为单位进行，
提高初始覆盖率并减少冗余代码。
"""

from __future__ import annotations

import logging
import os

from constants import GROUP_TYPE_API_LIFECYCLE, GROUP_TYPE_CLI_OPTIONS, INTERFACE_TYPE_CLI, render_template
from models import InterfaceCatalog, InterfaceGroup, InterfaceInfo

logger = logging.getLogger(__name__)


def _load_cli_prompt(prompts_dir: str) -> str:
    path = os.path.join(prompts_dir, "grouper.md")
    with open(path, encoding="utf-8") as f:
        return f.read()


# ============================================================
# CLI 分组 — LLM 辅助
# ============================================================

def group_cli_interfaces(
    cli_iface: InterfaceInfo,
    llm,
    prompts_dir: str,
) -> list[InterfaceGroup]:
    """将一个 CLI 工具的所有选项按功能分组

    Args:
        cli_iface: CLI 接口信息（包含 options 列表）
        llm: LLM 客户端实例

    Returns:
        分组列表，每组包含该 CLI 接口和分配到的选项
    """
    options = cli_iface.options
    if not options:
        # 没有选项则整体作为一个组
        return [InterfaceGroup(
            name=cli_iface.name,
            interfaces=[cli_iface],
            group_type=GROUP_TYPE_CLI_OPTIONS,
            description=f"All tests for {cli_iface.name}",
        )]

    # 构建选项文本
    options_lines = []
    all_flags: set[str] = set()
    for opt in options:
        flag = opt.get("flag", "")
        long_opt = opt.get("long", "")
        desc = opt.get("desc", "")
        has_arg = opt.get("has_arg", False)
        parts = []
        if flag:
            parts.append(flag)
            all_flags.add(flag)
        if long_opt:
            parts.append(long_opt)
            all_flags.add(long_opt)
        label = ", ".join(parts)
        arg_hint = " (takes argument)" if has_arg else ""
        options_lines.append(f"- {label}{arg_hint}: {desc}")

    options_text = "\n".join(options_lines)
    command = cli_iface.command or cli_iface.name
    usage = cli_iface.usage or f"{command} [options] ..."

    cli_prompt = _load_cli_prompt(prompts_dir)
    user_message = render_template(
        cli_prompt,
        COMMAND=command,
        USAGE=usage,
        OPTIONS_TEXT=options_text,
    )

    messages = [
        {"role": "system", "content": "You are a senior test architect. Return valid JSON only."},
        {"role": "user", "content": user_message},
    ]

    logger.info(f"[Grouper] CLI 选项分组: {command} ({len(options)} 个选项)")
    result = llm.chat_json(messages)
    if not result:
        logger.warning(f"[Grouper] LLM 分组失败，回退为单组: {command}")
        return [InterfaceGroup(
            name=cli_iface.name,
            interfaces=[cli_iface],
            group_type=GROUP_TYPE_CLI_OPTIONS,
            description=f"All tests for {cli_iface.name}",
            options=options,
        )]

    # 解析 LLM 返回的分组
    raw_groups = result.get("groups", []) if isinstance(result, dict) else result
    groups: list[InterfaceGroup] = []
    covered_flags: set[str] = set()

    for g in raw_groups:
        g_name = g.get("name", "misc")
        g_opts_raw = g.get("options", [])
        g_desc = g.get("description", "")

        # 匹配分组中的选项到原始 options 数据
        g_options = []
        for opt_flag in g_opts_raw:
            for opt in options:
                if opt.get("flag") == opt_flag or opt.get("long") == opt_flag:
                    g_options.append(opt)
                    covered_flags.add(opt.get("flag", ""))
                    if opt.get("long"):
                        covered_flags.add(opt["long"])
                    break

        if g_options:
            groups.append(InterfaceGroup(
                name=f"{cli_iface.name}_{g_name}",
                interfaces=[cli_iface],
                group_type=GROUP_TYPE_CLI_OPTIONS,
                description=g_desc,
                options=g_options,
            ))

    # 兜底：检查未覆盖的选项，追加到 misc 组
    uncovered = [
        opt for opt in options
        if opt.get("flag", "") not in covered_flags
        and opt.get("long", "") not in covered_flags
    ]
    if uncovered:
        uncov_names = [o.get("flag") or o.get("long") for o in uncovered]
        logger.warning(f"[Grouper] {len(uncovered)} 个选项未被 LLM 分组: {uncov_names}")
        # 找 misc 组追加，或新建
        misc = next((g for g in groups if g.name.endswith("_misc")), None)
        if misc:
            misc.options.extend(uncovered)
        else:
            groups.append(InterfaceGroup(
                name=f"{cli_iface.name}_misc",
                interfaces=[cli_iface],
                group_type=GROUP_TYPE_CLI_OPTIONS,
                description="Uncovered options",
                options=uncovered,
            ))

    logger.info(
        f"[Grouper] {cli_iface.name}: {len(groups)} 个分组 — "
        + ", ".join(f"{g.name}({len(g.options)})" for g in groups)
    )
    return groups


# ============================================================
# API 分组 — 确定性规则
# ============================================================

def group_api_interfaces(
    api_ifaces: list[InterfaceInfo],
) -> list[InterfaceGroup]:
    """将 API 接口按命名规则和 CRUD 关系分组

    规则优先级：
    1. xxx / xxxf 配对
    2. CRUD 生命周期（set+get+remove+list）
    3. 前缀聚合（如 attr_copy_*）
    """
    if not api_ifaces:
        return []

    by_name: dict[str, InterfaceInfo] = {i.name: i for i in api_ifaces}
    used: set[str] = set()
    groups: list[InterfaceGroup] = []

    # ── 规则 1: 前缀聚合（如 attr_copy_*）──
    # 找具有共同前缀的接口（至少 3 个共享同一前缀）
    prefix_map: dict[str, list[str]] = {}
    for name in by_name:
        # 取最长公共前缀（至少到第二个下划线）
        parts = name.split("_")
        for depth in range(len(parts) - 1, 1, -1):
            prefix = "_".join(parts[:depth])
            prefix_map.setdefault(prefix, []).append(name)

    # 从最长前缀开始匹配
    sorted_prefixes = sorted(prefix_map.keys(), key=len, reverse=True)
    for prefix in sorted_prefixes:
        members = [n for n in prefix_map[prefix] if n not in used]
        if len(members) >= 3:
            ifaces = [by_name[n] for n in members]
            groups.append(InterfaceGroup(
                name=prefix,
                interfaces=ifaces,
                group_type=GROUP_TYPE_API_LIFECYCLE,
                description=f"Prefix cluster: {prefix}_*",
            ))
            used.update(members)

    # ── 规则 2: CRUD 生命周期 ──
    # 检测 set/get/remove/list 模式
    crud_suffixes = {"set", "get", "remove", "list"}
    base_prefixes: set[str] = set()
    for name in by_name:
        if name in used:
            continue
        parts = name.rsplit("_", 1)
        if len(parts) == 2 and parts[1] in crud_suffixes:
            base_prefixes.add(parts[0])

    for base in sorted(base_prefixes):
        # 收集 base_set, base_get, ... 和 base_setf, base_getf, ...
        path_members = []
        fd_members = []
        for suffix in ("set", "get", "remove", "list"):
            path_name = f"{base}_{suffix}"
            fd_name = f"{base}_{suffix}f"
            if path_name in by_name and path_name not in used:
                path_members.append(path_name)
            if fd_name in by_name and fd_name not in used:
                fd_members.append(fd_name)

        if len(path_members) >= 2:
            ifaces = [by_name[n] for n in path_members]
            lifecycle = " → ".join(path_members)
            groups.append(InterfaceGroup(
                name=f"{base}_path_crud",
                interfaces=ifaces,
                group_type=GROUP_TYPE_API_LIFECYCLE,
                description=f"Path-based CRUD for {base}",
                lifecycle=lifecycle,
            ))
            used.update(path_members)

        if len(fd_members) >= 2:
            ifaces = [by_name[n] for n in fd_members]
            lifecycle = " → ".join(fd_members)
            groups.append(InterfaceGroup(
                name=f"{base}_fd_crud",
                interfaces=ifaces,
                group_type=GROUP_TYPE_API_LIFECYCLE,
                description=f"FD-based CRUD for {base}",
                lifecycle=lifecycle,
            ))
            used.update(fd_members)

    # ── 规则 3: xxx/xxxf 配对（剩余的）──
    remaining = [n for n in by_name if n not in used]
    paired: set[str] = set()
    for name in remaining:
        if name.endswith("f") and name[:-1] in by_name and name[:-1] not in used:
            base = name[:-1]
            groups.append(InterfaceGroup(
                name=f"{base}_pair",
                interfaces=[by_name[base], by_name[name]],
                group_type=GROUP_TYPE_API_LIFECYCLE,
                description=f"Path/FD pair: {base} + {name}",
            ))
            paired.update([base, name])
            used.update([base, name])

    # ── 剩余：每个 API 单独成组 ──
    for name in by_name:
        if name not in used:
            groups.append(InterfaceGroup(
                name=name,
                interfaces=[by_name[name]],
                group_type=GROUP_TYPE_API_LIFECYCLE,
                description=f"Standalone API: {name}",
            ))

    logger.info(
        f"[Grouper] API 分组: {len(api_ifaces)} 个接口 → {len(groups)} 个组 — "
        + ", ".join(f"{g.name}({len(g.interfaces)})" for g in groups)
    )
    return groups


# ============================================================
# 跨工具集成分组 — LLM 辅助
# ============================================================

def _load_integration_prompt(prompts_dir: str) -> str:
    path = os.path.join(prompts_dir, "grouper_integration.md")
    if not os.path.isfile(path):
        return ""
    with open(path, encoding="utf-8") as f:
        return f.read()


def group_cross_tool_workflows(
    catalog: InterfaceCatalog,
    llm,
    prompts_dir: str,
) -> list[InterfaceGroup]:
    """识别跨工具/跨 API 的端到端工作流，生成集成测试组。

    一次 LLM 调用，将所有工具/API 摘要发给 LLM，
    让它识别需要多个工具协作的场景。
    """
    from constants import GROUP_TYPE_INTEGRATION

    prompt_template = _load_integration_prompt(prompts_dir)
    if not prompt_template:
        logger.debug("[Grouper] 未找到 grouper_integration.md，跳过集成分组")
        return []

    if len(catalog.interfaces) < 2:
        return []

    # 构建接口摘要
    summaries = []
    by_name: dict[str, InterfaceInfo] = {}
    for iface in catalog.interfaces:
        by_name[iface.name] = iface
        kind = "CLI tool" if iface.type == INTERFACE_TYPE_CLI else "API function"
        desc = iface.description or ""
        opts_hint = ""
        if iface.options:
            opt_names = [o.get("flag", "") or o.get("long", "") for o in iface.options]
            opts_hint = f" (options: {', '.join(opt_names)})"
        summaries.append(f"- **{iface.name}** [{kind}]: {desc}{opts_hint}")

    interfaces_summary = "\n".join(summaries)
    user_message = render_template(
        prompt_template,
        INTERFACES_SUMMARY=interfaces_summary,
    )

    messages = [
        {"role": "system", "content": "You are a senior test architect. Return valid JSON only."},
        {"role": "user", "content": user_message},
    ]

    logger.info(f"[Grouper] 跨工具集成分组: {len(catalog.interfaces)} 个接口")
    try:
        result = llm.chat_json(messages)
    except Exception as e:
        logger.warning(f"[Grouper] 集成分组 LLM 调用失败: {e}")
        return []

    if not result:
        return []

    raw_workflows = result.get("workflows", []) if isinstance(result, dict) else result
    groups: list[InterfaceGroup] = []

    for wf in raw_workflows:
        if not isinstance(wf, dict):
            continue
        name = wf.get("name", "integration")
        tools = wf.get("tools", [])
        desc = wf.get("description", "")
        workflow_steps = wf.get("workflow_steps", "")

        # 匹配工具名到实际接口
        ifaces = [by_name[t] for t in tools if t in by_name]
        if len(ifaces) < 2:
            logger.debug(f"[Grouper] 跳过集成组 {name}: 匹配到的接口不足 2 个")
            continue

        groups.append(InterfaceGroup(
            name=f"integration_{name}",
            interfaces=ifaces,
            group_type=GROUP_TYPE_INTEGRATION,
            description=desc,
            lifecycle=workflow_steps,
        ))

    if groups:
        logger.info(
            f"[Grouper] 跨工具集成: {len(groups)} 个工作流 — "
            + ", ".join(f"{g.name}({len(g.interfaces)})" for g in groups)
        )
    return groups


# ============================================================
# 统一入口
# ============================================================

def group_interfaces(
    catalog: InterfaceCatalog,
    llm,
    prompts_dir: str,
) -> list[InterfaceGroup]:
    """对整个项目的接口进行分组

    CLI 接口用 LLM 按选项分组；
    API 接口用确定性规则按命名模式分组；
    最后用 LLM 识别跨工具/跨 API 的集成测试场景。
    """
    cli_ifaces = [i for i in catalog.interfaces if i.type == INTERFACE_TYPE_CLI]
    api_ifaces = [i for i in catalog.interfaces if i.type != INTERFACE_TYPE_CLI]

    groups: list[InterfaceGroup] = []

    # CLI 分组（每个 CLI 工具独立分组）
    for cli in cli_ifaces:
        groups.extend(group_cli_interfaces(cli, llm, prompts_dir))

    # API 分组
    if api_ifaces:
        groups.extend(group_api_interfaces(api_ifaces))

    # 跨工具集成分组
    integration_groups = group_cross_tool_workflows(catalog, llm, prompts_dir)
    groups.extend(integration_groups)

    logger.info(f"[Grouper] 总计 {len(groups)} 个分组")
    return groups

