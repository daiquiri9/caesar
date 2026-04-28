"""上下文构建器

为每个待测接口组装精准的 LLM 上下文包，包含：
  Layer 1 — 项目中的调用示例
  Layer 2 — 参数类型的构造 / 析构 API 追溯
"""

import logging
import os
import re

from constants import SOURCE_EXCLUDE_DIRS

logger = logging.getLogger(__name__)

# 析构器名称关键词
_DESTRUCTOR_KEYWORDS = re.compile(r"free|destroy|close|release|cleanup|fini|deinit", re.I)

# 调用示例：每个接口最多取几个
_MAX_CALL_EXAMPLES = 3
# 调用示例：上下文窗口（调用行 ±N 行）
_CALL_CONTEXT_LINES = 12
# 函数实现最大行数
_MAX_IMPL_LINES = 60


# ============================================================
# 项目 .c 文件缓存（避免 _find_call_examples 和 _grep_include_directive 重复 os.walk）
# ============================================================

_c_file_cache: dict[str, list[tuple[str, str, list[str]]]] = {}
# key: project_path, value: [(rel_path, abs_path, lines), ...]


def _get_c_files(project_path: str) -> list[tuple[str, str, list[str]]]:
    """返回项目所有 .c 文件的 (rel_path, abs_path, lines) 列表，带缓存"""
    if project_path in _c_file_cache:
        return _c_file_cache[project_path]

    result = []
    for root, dirs, filenames in os.walk(project_path):
        dirs[:] = [d for d in dirs if d not in SOURCE_EXCLUDE_DIRS]
        for fname in filenames:
            if not fname.endswith(".c"):
                continue
            filepath = os.path.join(root, fname)
            try:
                with open(filepath, encoding="utf-8", errors="replace") as fh:
                    lines = fh.readlines()
            except OSError:
                continue
            rel = os.path.relpath(filepath, project_path)
            result.append((rel, filepath, lines))

    _c_file_cache[project_path] = result
    return result


def build_interface_context(
    func_name: str,
    structural: dict,
    project_path: str,
) -> dict:
    """为单个接口构建精准上下文包

    Args:
        func_name: 目标函数名
        structural: extract_interfaces_structural() 返回的结构化数据
        project_path: 项目源码根路径

    Returns:
        {
            "signature": str,
            "implementation": str,
            "call_examples": list[str],
            "related_apis": {"constructors": [...], "destructors": [...]},
            "related_types": list[str],
        }
    """
    all_funcs = structural.get("all_functions", structural.get("functions", []))
    public_funcs = structural.get("functions", [])

    # 1. 签名 & 实现
    signature = _find_signature(func_name, all_funcs)
    implementation = _find_implementation(func_name, project_path, all_funcs)

    # 2. Layer 1 — 调用示例
    call_examples = _find_call_examples(func_name, project_path)

    # 3. Layer 2 — 类型依赖追溯
    param_types = _extract_param_types(signature)
    related_apis = _trace_type_dependencies(param_types, all_funcs, public_funcs)
    related_types = _find_related_types(param_types, structural)

    # 4. 头文件 include 指引
    header_include = _find_header_include(func_name, all_funcs, project_path)

    return {
        "signature": signature,
        "implementation": implementation,
        "call_examples": call_examples,
        "related_apis": related_apis,
        "related_types": related_types,
        "header_include": header_include,
    }


# ============================================================
# 签名 & 实现查找
# ============================================================

def _find_signature(func_name: str, all_funcs: list[dict]) -> str:
    """从结构化数据中查找函数签名"""
    for f in all_funcs:
        if f.get("name") == func_name and f.get("signature"):
            return f["signature"]
    return ""


def _find_implementation(func_name: str, project_path: str, all_funcs: list[dict]) -> str:
    """从 .c 源文件中提取函数实现体"""
    # 找到函数定义所在的文件和行号
    for f in all_funcs:
        if f.get("name") == func_name and f.get("is_definition") and f.get("file", "").endswith(".c"):
            filepath = os.path.join(project_path, f["file"])
            start_line = f.get("line", 0)
            if start_line > 0:
                return _extract_function_body(filepath, start_line)
    return ""


def _extract_function_body(filepath: str, start_line: int) -> str:
    """从文件中提取从 start_line 开始的函数体（到匹配的 } 为止）"""
    try:
        with open(filepath, encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()
    except OSError:
        return ""

    # start_line 是 1-indexed
    idx = start_line - 1
    if idx < 0 or idx >= len(lines):
        return ""

    brace_depth = 0
    found_open = False
    result_lines = []

    for i in range(idx, min(idx + _MAX_IMPL_LINES + 20, len(lines))):
        line = lines[i]
        result_lines.append(line)

        # 跳过字符串常量和注释中的花括号
        stripped = re.sub(r'"(?:[^"\\\\]|\\.)*"', '', line)   # 去除字符串
        stripped = re.sub(r"'(?:[^'\\\\]|\\.)*'", '', stripped)  # 去除字符常量
        stripped = re.sub(r'/\*.*?\*/', '', stripped)          # 去除行内注释
        stripped = re.sub(r'//.*$', '', stripped)              # 去除行尾注释

        for ch in stripped:
            if ch == '{':
                brace_depth += 1
                found_open = True
            elif ch == '}':
                brace_depth -= 1

        if found_open and brace_depth <= 0:
            break

    # 限制输出长度
    if len(result_lines) > _MAX_IMPL_LINES:
        result_lines = result_lines[:_MAX_IMPL_LINES]
        result_lines.append("    /* ... 实现过长，已截断 */\n")

    return "".join(result_lines).rstrip()


# ============================================================
# Layer 1: 调用示例提取
# ============================================================

def _find_call_examples(func_name: str, project_path: str) -> list[str]:
    """在项目 .c 文件中查找目标函数的调用示例，提取上下文片段"""
    pattern = re.compile(rf"\b{re.escape(func_name)}\s*\(")
    examples = []

    for rel_path, _abs_path, lines in _get_c_files(project_path):
        for line_no, line in enumerate(lines):
            if pattern.search(line):
                # 跳过函数定义本身（行首是返回类型）
                stripped = line.lstrip()
                if stripped.startswith(("static ", "extern ")) or (
                    "{" in line and "=" not in line and ";" not in line
                ):
                    if "=" not in stripped and ";" not in stripped:
                        continue

                # 提取上下文
                start = max(0, line_no - _CALL_CONTEXT_LINES)
                end = min(len(lines), line_no + _CALL_CONTEXT_LINES + 1)
                snippet = "".join(lines[start:end]).rstrip()

                header = f"// {rel_path}:{line_no + 1}"
                examples.append(f"{header}\n{snippet}")

                if len(examples) >= _MAX_CALL_EXAMPLES:
                    return examples

    return examples


# ============================================================
# Layer 2: 类型依赖追溯
# ============================================================

def _extract_param_types(signature: str) -> list[str]:
    """从函数签名中提取自定义参数类型（排除 int, char, void 等基本类型）

    示例: "int cap_set_flag(cap_t cap, cap_flag_t flag, ...)" → ["cap_t", "cap_flag_t"]
    """
    # 取括号内的参数列表
    m = re.search(r"\(([^)]*)\)", signature)
    if not m:
        return []

    params_str = m.group(1)
    if not params_str.strip() or params_str.strip() == "void":
        return []

    # 基本类型
    basic_types = {
        "int", "char", "void", "long", "short", "unsigned", "signed",
        "float", "double", "size_t", "ssize_t", "uint8_t", "uint16_t",
        "uint32_t", "uint64_t", "int8_t", "int16_t", "int32_t", "int64_t",
        "bool", "FILE", "pid_t", "uid_t", "gid_t",
    }

    types = []
    for param in params_str.split(","):
        param = param.strip()
        if not param or param == "...":
            continue

        # 去除 const/volatile/restrict/struct/enum 修饰
        tokens = param.replace("*", " ").replace("const ", "").replace("volatile ", "").split()
        # 倒数第一个 token 通常是参数名，倒数第二个（或第一个如果只有一个 token）是类型
        if len(tokens) >= 2:
            type_name = tokens[-2]  # 如 "cap_t cap" → "cap_t"
        elif len(tokens) == 1:
            type_name = tokens[0]  # 匿名参数
        else:
            continue

        # 去除 struct/enum 前缀
        type_name = type_name.replace("struct ", "").replace("enum ", "").strip()

        if type_name and type_name not in basic_types and not type_name.startswith("__"):
            types.append(type_name)

    # 去重保序
    seen = set()
    result = []
    for t in types:
        if t not in seen:
            seen.add(t)
            result.append(t)
    return result


def _trace_type_dependencies(
    param_types: list[str],
    all_funcs: list[dict],
    public_funcs: list[dict],
) -> dict:
    """追溯参数类型的构造器和析构器

    构造器：返回类型匹配 param_types 的公开函数
    析构器：参数包含 param_types 且函数名含 free/destroy/close 的公开函数
    """
    constructors = []
    destructors = []

    if not param_types:
        return {"constructors": constructors, "destructors": destructors}

    # 用 public_funcs 查找（只推荐公开 API）
    type_set = set(param_types)

    for f in public_funcs:
        name = f.get("name", "")
        ret_type = f.get("return_type", "")
        sig = f.get("signature", "")

        # 构造器：返回类型包含目标类型
        for t in type_set:
            if t in ret_type:
                constructors.append({
                    "name": name,
                    "signature": sig,
                    "returns": t,
                })
                break

        # 析构器：名字含关键词 + 参数含目标类型
        if _DESTRUCTOR_KEYWORDS.search(name):
            # 检查参数是否包含目标类型
            param_part = sig[sig.find("("):] if "(" in sig else ""
            for t in type_set:
                if t in param_part:
                    destructors.append({
                        "name": name,
                        "signature": sig,
                        "frees": t,
                    })
                    break

    return {"constructors": constructors, "destructors": destructors}


def _find_related_types(param_types: list[str], structural: dict) -> list[str]:
    """在 typedefs/enums/structs 中查找与参数类型相关的定义"""
    type_set = set(param_types)
    results = []

    for td in structural.get("typedefs", []):
        name = td.get("name", "")
        if name in type_set:
            definition = td.get("declaration", td.get("definition", ""))
            if definition:
                results.append(definition)

    for enum in structural.get("enums", []):
        name = enum.get("name", "")
        if name in type_set:
            values = enum.get("values", [])
            vals_str = ", ".join(values)
            results.append(f"enum {name} {{ {vals_str} }}")

    for st in structural.get("structs", []):
        name = st.get("name", "")
        if name in type_set:
            fields = st.get("fields", [])
            fields_str = "; ".join(fields)
            results.append(f"struct {name} {{ {fields_str} }}")

    return results


# ============================================================
# 格式化输出（供 designer prompt 使用）
# ============================================================

def format_context_for_prompt(ctx: dict) -> str:
    """将上下文包格式化为 LLM prompt 文本"""
    parts = []

    if ctx.get("header_include"):
        parts.append(
            f"## 项目头文件\n"
            f"测试代码中请使用以下 include 引入被测 API（编译参数已包含 -I 路径）:\n"
            f"```c\n{ctx['header_include']}\n```"
        )

    if ctx.get("signature"):
        parts.append(f"## 函数签名\n```c\n{ctx['signature']}\n```")

    if ctx.get("implementation"):
        parts.append(f"## 函数实现\n```c\n{ctx['implementation']}\n```")

    related = ctx.get("related_apis", {})
    constructors = related.get("constructors", [])
    destructors = related.get("destructors", [])
    if constructors or destructors:
        lines = ["## 关联 API（前序初始化 / 后序清理）"]
        if constructors:
            lines.append("构造器（用于初始化参数）:")
            for c in constructors:
                lines.append(f"  - `{c['signature']}` → 返回 {c['returns']}")
        if destructors:
            lines.append("析构器（用于释放资源）:")
            for d in destructors:
                lines.append(f"  - `{d['signature']}` → 释放 {d['frees']}")
        parts.append("\n".join(lines))

    if ctx.get("related_types"):
        type_defs = "\n".join(ctx["related_types"])
        parts.append(f"## 相关类型定义\n```c\n{type_defs}\n```")

    if ctx.get("call_examples"):
        examples = "\n\n".join(ctx["call_examples"][:_MAX_CALL_EXAMPLES])
        parts.append(f"## 项目中的调用示例\n```c\n{examples}\n```")

    return "\n\n".join(parts)


def _find_header_include(
    func_name: str, all_funcs: list[dict], project_path: str
) -> str:
    """从函数声明所在的头文件推导正确的 #include 指令

    优先从项目 .c 源码的 #include 行中提取该头文件的真实写法
    （如 <attr/attributes.h>），而非从文件路径猜测 basename。

    例如:
      file='include/attributes.h'
      源码中: #include <attr/attributes.h>
      → 返回: '#include <attr/attributes.h>'
    """
    header_file = ""
    for f in all_funcs:
        if f.get("name") == func_name:
            h = f.get("file", "")
            if h.endswith(".h"):
                header_file = h
                break
    if not header_file:
        return ""

    basename = os.path.basename(header_file)

    # ── 在项目 .c 文件中搜索实际的 #include 写法 ──
    if project_path:
        actual = _grep_include_directive(basename, project_path)
        if actual:
            return actual

    # Fallback: 用 basename（编译参数已有 -I）
    return f'#include "{basename}"'


def _grep_include_directive(header_basename: str, project_path: str) -> str:
    """在项目源码中搜索 #include 行，提取头文件的实际写法"""
    pattern = re.compile(
        rf'^\s*#\s*include\s+[<"].*{re.escape(header_basename)}[>"]\s*$'
    )

    for _rel, _abs, lines in _get_c_files(project_path):
        for line in lines:
            m = pattern.match(line)
            if m:
                inc_match = re.search(r'([<"].*' + re.escape(header_basename) + r'[>"])', line)
                if inc_match:
                    return f'#include {inc_match.group(1)}'
    return ""
