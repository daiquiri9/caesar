"""源码读取与预处理模块

使用 tree-sitter 进行结构化 C 源码解析，提取函数签名、结构体、宏定义等。
同时提供文件遍历和内容读取功能。
"""

import logging
import os
import re

from constants import (
    BUILD_FILES,
    EXISTING_TEST_DIRS,
    NON_LIB_DIRS,
    SOURCE_EXCLUDE_DIRS,
    SOURCE_EXTENSIONS,
)

logger = logging.getLogger(__name__)

# 源码文件扩展名白名单
DOC_EXTENSIONS = {".md", ".txt", ".rst"}

# 单文件最大行数
MAX_LINES_PER_FILE = 800

# tree-sitter 初始化（延迟加载）
_ts_parser = None
_ts_c_language = None
_ts_init_attempted = False


def _init_tree_sitter():
    """延迟初始化 tree-sitter C 解析器"""
    global _ts_parser, _ts_c_language, _ts_init_attempted
    if _ts_init_attempted:
        return

    _ts_init_attempted = True
    try:
        import tree_sitter_c as tsc
        from tree_sitter import Language, Parser

        _ts_c_language = Language(tsc.language())
        _ts_parser = Parser(_ts_c_language)
        logger.info("tree-sitter C 解析器初始化成功")
    except ImportError as e:
        logger.warning(f"tree-sitter 未安装，将仅使用文本分析: {e}")
    except Exception as e:
        logger.warning(f"tree-sitter 初始化失败，将仅使用文本分析: {e}")



def read_project(project_path: str) -> dict:
    """遍历项目，读取所有相关源码文件

    Args:
        project_path: 项目根目录路径

    Returns:
        {relative_path: content} 字典
    """
    project_path = os.path.abspath(project_path)
    files = {}

    # 优先级排序：头文件 > 源文件 > 构建文件
    priority_files = []
    normal_files = []
    build_files = []

    for root, dirs, filenames in os.walk(project_path):
        # 排除 .git, .github, build, vendor 等目录
        dirs[:] = [d for d in dirs if d not in SOURCE_EXCLUDE_DIRS]

        for fname in filenames:
            abs_path = os.path.join(root, fname)
            rel_path = os.path.relpath(abs_path, project_path)
            ext = os.path.splitext(fname)[1].lower()

            if ext in SOURCE_EXTENSIONS:
                if ext == ".h" or fname == "main.c":
                    priority_files.append((rel_path, abs_path))
                else:
                    normal_files.append((rel_path, abs_path))
            elif fname in BUILD_FILES:
                build_files.append((rel_path, abs_path))

    # 按优先级读取
    for rel_path, abs_path in priority_files + normal_files + build_files:
        try:
            content = _read_file_truncated(abs_path)
            if content:
                files[rel_path] = content
        except Exception as e:
            logger.warning(f"读取文件失败 {rel_path}: {e}")

    logger.info(f"读取项目文件: {len(files)} 个 (头文件优先)")
    return files


def _read_file_truncated(filepath: str) -> str:
    """读取文件内容，超过 MAX_LINES_PER_FILE 则截断"""
    try:
        with open(filepath, encoding="utf-8", errors="replace") as f:
            lines = f.readlines()

        if len(lines) > MAX_LINES_PER_FILE:
            content = "".join(lines[:MAX_LINES_PER_FILE])
            content += f"\n/* ... 文件截断，共 {len(lines)} 行，仅显示前 {MAX_LINES_PER_FILE} 行 */\n"
            return content
        return "".join(lines)
    except Exception as e:
        logger.warning(f"读取文件失败 {filepath}: {e}")
        return ""


def parse_c_file(filepath: str) -> list[dict]:
    """使用 tree-sitter 解析单个 C 文件，提取结构化信息

    Args:
        filepath: C/H 文件路径

    Returns:
        提取到的符号列表，每个元素包含 type, name, signature, line 等
    """
    _init_tree_sitter()

    if _ts_parser is None:
        return _parse_c_file_fallback(filepath)

    try:
        with open(filepath, encoding="utf-8", errors="replace") as f:
            source = f.read()

        tree = _ts_parser.parse(source.encode("utf-8"))
        root = tree.root_node
        symbols = []

        for node in _walk_tree(root):
            sym = _extract_symbol(node, source)
            if sym:
                symbols.append(sym)

        return symbols

    except Exception as e:
        logger.warning(f"tree-sitter 解析失败 {filepath}: {e}")
        return _parse_c_file_fallback(filepath)


def _walk_tree(node):
    """递归遍历 tree-sitter AST 节点（只遍历顶层）"""
    for child in node.children:
        yield child
        # 对于 preproc_ifdef 等预处理块，继续遍历内部
        if child.type in ("preproc_ifdef", "preproc_if", "preproc_else",
                          "linkage_specification", "declaration_list"):
            yield from _walk_tree(child)


def _extract_symbol(node, source: str) -> dict | None:
    """从 AST 节点提取结构化符号信息"""
    node_type = node.type

    if node_type == "function_definition":
        return _extract_function(node, source, is_definition=True)

    elif node_type == "declaration":
        # 函数声明或变量声明
        func = _extract_function(node, source, is_definition=False)
        if func:
            return func
        return _extract_variable(node, source)

    elif node_type == "struct_specifier":
        return _extract_struct(node, source)

    elif node_type == "enum_specifier":
        return _extract_enum(node, source)

    elif node_type == "type_definition":
        return _extract_typedef(node, source)

    elif node_type in ("preproc_def", "preproc_function_def"):
        return _extract_macro(node, source)

    return None


def _extract_function(node, source: str, is_definition: bool) -> dict | None:
    """提取函数定义/声明"""
    # 获取函数声明符
    declarator = None
    return_type_parts = []

    for child in node.children:
        if child.type in ("function_declarator", "pointer_declarator"):
            declarator = child
        elif child.type == "compound_statement":
            continue
        elif child.type in ("primitive_type", "sized_type_specifier", "type_identifier",
                            "struct_specifier", "enum_specifier", "storage_class_specifier",
                            "type_qualifier"):
            return_type_parts.append(_node_text(child, source))

    if declarator is None:
        # 尝试在 init_declarator 内寻找
        for child in node.children:
            if child.type == "init_declarator":
                for sub in child.children:
                    if sub.type == "function_declarator":
                        declarator = sub
                        break

    if declarator is None:
        return None

    # 提取函数名
    func_name = ""
    actual_declarator = declarator
    # 处理指针返回类型
    while actual_declarator.type == "pointer_declarator":
        return_type_parts.append("*")
        for c in actual_declarator.children:
            if c.type in ("function_declarator", "pointer_declarator"):
                actual_declarator = c
                break
        else:
            break

    if actual_declarator.type == "function_declarator":
        for child in actual_declarator.children:
            if child.type == "identifier":
                func_name = _node_text(child, source)
            elif child.type == "parenthesized_declarator":
                # 函数指针情况
                func_name = _node_text(child, source)

    if not func_name:
        return None

    # 获取完整签名（从源码行提取）
    start_line = node.start_point[0]
    end_line = node.end_point[0] if not is_definition else node.start_point[0]
    lines = source.split("\n")
    # 对于函数定义，取到 { 之前
    sig_lines = []
    for i in range(start_line, min(end_line + 5, len(lines))):
        line = lines[i]
        sig_lines.append(line)
        if "{" in line:
            # 截断到 { 之前
            sig_lines[-1] = line[:line.index("{")].rstrip()
            break

    signature = " ".join(l.strip() for l in sig_lines if l.strip())

    is_static = signature.lstrip().startswith("static")

    return {
        "type": "function",
        "name": func_name,
        "return_type": " ".join(return_type_parts),
        "signature": signature,
        "is_static": is_static,
        "line": start_line + 1,
        "is_definition": is_definition,
    }


def _extract_variable(node, source: str) -> dict | None:
    """提取全局变量声明"""
    text = _node_text(node, source).strip()
    if not text or text.startswith("typedef"):
        return None

    # 跳过过短的行（可能是 noise）
    if len(text) < 5:
        return None

    return {
        "type": "variable",
        "name": text.split("=")[0].strip().split()[-1].rstrip(";").rstrip("*"),
        "declaration": text[:200],
        "line": node.start_point[0] + 1,
    }


def _extract_struct(node, source: str) -> dict | None:
    """提取结构体定义"""
    name = ""
    for child in node.children:
        if child.type == "type_identifier":
            name = _node_text(child, source)
            break

    if not name:
        return None

    # 提取字段
    fields = []
    for child in node.children:
        if child.type == "field_declaration_list":
            for field in child.children:
                if field.type == "field_declaration":
                    fields.append(_node_text(field, source).strip())

    return {
        "type": "struct",
        "name": name,
        "fields": fields[:20],  # 最多 20 个字段
        "line": node.start_point[0] + 1,
    }


def _extract_enum(node, source: str) -> dict | None:
    """提取枚举定义"""
    name = ""
    for child in node.children:
        if child.type == "type_identifier":
            name = _node_text(child, source)
            break

    values = []
    for child in node.children:
        if child.type == "enumerator_list":
            for enum in child.children:
                if enum.type == "enumerator":
                    values.append(_node_text(enum, source).strip())

    return {
        "type": "enum",
        "name": name or "(anonymous)",
        "values": values[:30],
        "line": node.start_point[0] + 1,
    }


def _extract_typedef(node, source: str) -> dict | None:
    """提取 typedef"""
    text = _node_text(node, source).strip()
    # 获取别名（最后一个标识符）
    name = ""
    for child in node.children:
        if child.type == "type_identifier":
            name = _node_text(child, source)

    return {
        "type": "typedef",
        "name": name,
        "declaration": text[:200],
        "line": node.start_point[0] + 1,
    }


def _extract_macro(node, source: str) -> dict | None:
    """提取宏定义"""
    name = ""
    value = ""
    for child in node.children:
        if child.type == "identifier":
            name = _node_text(child, source)
        elif child.type == "preproc_arg":
            value = _node_text(child, source).strip()

    if not name:
        return None

    return {
        "type": "macro",
        "name": name,
        "value": value[:100],
        "line": node.start_point[0] + 1,
    }


def _node_text(node, source: str) -> str:
    """获取 AST 节点对应的源码文本"""
    return source[node.start_byte:node.end_byte]


def _parse_c_file_fallback(filepath: str) -> list[dict]:
    """tree-sitter 不可用时的简单回退解析（基于正则）"""

    symbols = []
    try:
        with open(filepath, encoding="utf-8", errors="replace") as f:
            content = f.read()

        # 匹配函数定义（简单启发式）
        func_pattern = re.compile(
            r"^(\w[\w\s\*]+?)\s+(\w+)\s*\(([^)]*)\)\s*\{",
            re.MULTILINE,
        )
        for m in func_pattern.finditer(content):
            sig = m.group(0).rstrip("{").strip()
            symbols.append({
                "type": "function",
                "name": m.group(2),
                "return_type": m.group(1).strip(),
                "signature": sig,
                "is_static": sig.lstrip().startswith("static"),
                "line": content[:m.start()].count("\n") + 1,
                "is_definition": True,
            })

        # 匹配 #define
        define_pattern = re.compile(r"^#define\s+(\w+)(?:\(([^)]*)\))?\s*(.*?)$", re.MULTILINE)
        for m in define_pattern.finditer(content):
            symbols.append({
                "type": "macro",
                "name": m.group(1),
                "value": (m.group(3) or "").strip()[:100],
                "line": content[:m.start()].count("\n") + 1,
            })

    except Exception as e:
        logger.warning(f"回退解析失败 {filepath}: {e}")

    return symbols


def extract_interfaces_structural(project_path: str) -> dict:
    """聚合项目所有 C/H 文件的结构化信息

    Args:
        project_path: 项目根目录

    Returns:
        结构化信息字典，包含 functions, structs, macros, enums, typedefs
    """
    project_path = os.path.abspath(project_path)
    result = {
        "functions": [],
        "structs": [],
        "macros": [],
        "enums": [],
        "typedefs": [],
        "variables": [],
    }

    source_files = []
    for root, dirs, filenames in os.walk(project_path):
        dirs[:] = [
            d for d in dirs
            if d not in SOURCE_EXCLUDE_DIRS
        ]
        for fname in filenames:
            ext = os.path.splitext(fname)[1].lower()
            if ext in SOURCE_EXTENSIONS:
                source_files.append(os.path.join(root, fname))
            elif fname.endswith(".h.bak"):
                # docker_manager 重命名冲突头文件为 .bak，但声明仍然有效
                source_files.append(os.path.join(root, fname))

    logger.info(f"tree-sitter 分析 {len(source_files)} 个源文件...")

    for fpath in source_files:
        rel_path = os.path.relpath(fpath, project_path)
        # .h.bak → .h，让下游过滤规则（"只保留 .h"）正常工作
        if rel_path.endswith(".h.bak"):
            rel_path = rel_path[:-4]  # strip ".bak"
        symbols = parse_c_file(fpath)

        for sym in symbols:
            sym["file"] = rel_path
            sym_type = sym.get("type", "")
            if sym_type == "function":
                result["functions"].append(sym)
            elif sym_type == "struct":
                result["structs"].append(sym)
            elif sym_type == "macro":
                result["macros"].append(sym)
            elif sym_type == "enum":
                result["enums"].append(sym)
            elif sym_type == "typedef":
                result["typedefs"].append(sym)
            elif sym_type == "variable":
                result["variables"].append(sym)

    # --- 过滤非公开函数 ---
    all_funcs = len(result["functions"])

    # 保存完整函数列表（含 .c 中的实现），供 context_builder 查找实现和调用示例
    result["all_functions"] = list(result["functions"])

    # 1) 排除 static 函数
    result["functions"] = [f for f in result["functions"] if not f.get("is_static", False)]

    # 2) 排除 __attribute__((visibility("hidden"))) 等内部函数
    def _is_hidden(func: dict) -> bool:
        sig = func.get("signature", "")
        return 'visibility' in sig and 'hidden' in sig

    result["functions"] = [f for f in result["functions"] if not _is_hidden(f)]

    # 3) 只保留 .h 头文件中声明的函数（.c 文件中的非 static 函数是实现细节，不是公开 API）
    result["functions"] = [f for f in result["functions"] if f.get("file", "").endswith(".h")]

    # 4) 排除非库目录（tests/progs/contrib/examples 等不属于库公开 API）
    def _in_non_lib_dir(func: dict) -> bool:
        fpath = func.get("file", "")
        parts = fpath.replace("\\", "/").split("/")
        return bool(NON_LIB_DIRS.intersection(parts))

    result["functions"] = [f for f in result["functions"] if not _in_non_lib_dir(f)]

    public_funcs = len(result["functions"])

    logger.info(
        f"结构化提取完成: {public_funcs}/{all_funcs} 公开函数 "
        f"(过滤: static + hidden + .c实现 + 非库目录), "
        f"{len(result['structs'])} 结构体, "
        f"{len(result['macros'])} 宏, "
        f"{len(result['enums'])} 枚举"
    )
    return result


def detect_cli_tools(structural: dict) -> list[dict]:
    """从 tree-sitter 结构化数据中检测 CLI 工具

    查找包含 main() 函数的 .c 文件（排除 test/example 目录）。

    Args:
        structural: extract_interfaces_structural 返回的结构化数据

    Returns:
        CLI 工具列表: [{"name": "attr", "source": "tools/attr.c"}, ...]
    """
    tools = []
    seen_names = set()

    for func in structural.get("all_functions", []):
        if func.get("name") != "main":
            continue
        fpath = func.get("file", "")
        parts = set(fpath.replace("\\", "/").split("/"))
        # 排除测试/示例目录
        if parts & NON_LIB_DIRS:
            continue
        # 命令名 = 文件名去 .c
        cmd_name = os.path.splitext(os.path.basename(fpath))[0]
        if cmd_name in seen_names:
            continue
        seen_names.add(cmd_name)
        tools.append({"name": cmd_name, "source": fpath})

    if tools:
        logger.info(
            f"检测到 {len(tools)} 个 CLI 工具: "
            f"{', '.join(t['name'] for t in tools)}"
        )
    return tools


def extract_cli_source_context(project_path: str, tool: dict) -> str:
    """提取 CLI 工具的选项定义代码片段

    从工具源文件中提取 getopt/getopt_long 调用、long_options 数组、
    switch-case 分支、usage/help 字符串等，供 LLM 结构化提取 CLI 接口。

    Args:
        project_path: 项目根目录
        tool: detect_cli_tools 返回的单个工具 dict

    Returns:
        格式化的代码片段文本
    """
    filepath = os.path.join(project_path, tool["source"])
    try:
        with open(filepath, encoding="utf-8", errors="replace") as f:
            content = f.read()
    except Exception as e:
        logger.warning(f"读取 CLI 工具源码失败 ({tool['source']}): {e}")
        return ""

    lines = content.split("\n")
    snippets = []

    # 提取 getopt 相关行的上下文
    for i, line in enumerate(lines):
        # getopt / getopt_long 调用
        if re.search(r'\bgetopt(_long)?\s*\(', line):
            start = max(0, i - 2)
            end = min(len(lines), i + 3)
            snippets.append(("getopt 调用", start, end))

        # CMD_LINE_OPTIONS / CMD_LINE_SPEC 宏定义
        if re.search(r'#define\s+CMD_LINE', line):
            snippets.append(("选项宏定义", i, min(len(lines), i + 1)))

        # long_options 结构体数组
        if re.search(r'(long_options|longopts|long_opts)\s*\[\s*\]', line):
            # 读到数组结尾
            end = i + 1
            while end < len(lines) and '}' not in lines[end - 1]:
                end += 1
                if end - i > 50:  # 安全限制
                    break
            snippets.append(("长选项数组", i, min(len(lines), end + 1)))

        # switch/case 选项处理（getopt 返回值的 case）
        if re.search(r"case\s+'[a-zA-Z]'", line):
            start = max(0, i - 1)
            end = min(len(lines), i + 4)
            snippets.append(("选项处理", start, end))

        # usage/help 输出
        if re.search(r'(usage|Usage|USAGE|"Usage:|--help|synopsis)', line, re.IGNORECASE):
            start = max(0, i - 1)
            end = min(len(lines), i + 8)
            snippets.append(("用法说明", start, end))

    if not snippets:
        # fallback: 提取整个 main 函数（最多 100 行）
        for i, line in enumerate(lines):
            if re.search(r'\bmain\s*\(', line):
                end = min(len(lines), i + 100)
                snippets.append(("main 函数", i, end))
                break

    # 去重合并重叠区间
    merged = _merge_ranges([(s, e) for _, s, e in snippets])

    parts = [f"### {tool['name']}.c — CLI 选项定义\n"]
    for start, end in merged:
        context_lines = lines[start:end]
        parts.append(f"```c  // L{start + 1}-{end}")
        parts.extend(context_lines)
        parts.append("```\n")

    return "\n".join(parts)


def _merge_ranges(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """合并重叠或相邻的行号区间"""
    if not ranges:
        return []
    sorted_ranges = sorted(ranges)
    merged = [sorted_ranges[0]]
    for start, end in sorted_ranges[1:]:
        if start <= merged[-1][1] + 2:  # 间隔 ≤ 2 行也合并
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def get_project_summary(project_path: str, files: dict) -> str:
    """生成项目结构摘要文本（供 LLM 参考）

    Args:
        project_path: 项目根路径
        files: read_project 返回的文件内容字典

    Returns:
        格式化的项目摘要文本
    """
    project_name = os.path.basename(os.path.abspath(project_path))
    summary_parts = [f"# 项目: {project_name}\n"]

    # 目录结构
    summary_parts.append("## 目录结构\n")
    dirs = set()
    for rel_path in sorted(files.keys()):
        d = os.path.dirname(rel_path)
        if d and d not in dirs:
            dirs.add(d)
            summary_parts.append(f"  {d}/")
    summary_parts.append("")

    # 文件列表
    summary_parts.append(f"## 源文件 ({len(files)} 个)\n")
    for rel_path in sorted(files.keys()):
        size = len(files[rel_path])
        summary_parts.append(f"  - {rel_path} ({size} 字符)")

    return "\n".join(summary_parts)


def scan_existing_test_coverage(
    project_path: str, interface_names: list[str],
) -> dict[str, dict]:
    """扫描项目自带测试文件，识别哪些接口已被覆盖

    纯 regex 静态分析，0 LLM 调用。

    Args:
        project_path: 项目根目录
        interface_names: 待检查的接口名列表

    Returns:
        {interface_name: {"test_files": [...], "call_count": N}}
        仅包含 call_count > 0 的接口
    """
    if not interface_names:
        return {}

    project_path = os.path.abspath(project_path)
    name_set = set(interface_names)

    # 构建一次性匹配所有接口名的 regex
    # 按长度降序排列，避免短名前缀误匹配
    sorted_names = sorted(name_set, key=len, reverse=True)
    pattern = re.compile(
        r"\b(" + "|".join(re.escape(n) for n in sorted_names) + r")\s*\("
    )

    # 收集测试文件
    test_files: list[tuple[str, str]] = []  # (rel_path, abs_path)
    for root, dirs, filenames in os.walk(project_path):
        dirs[:] = [d for d in dirs if d not in SOURCE_EXCLUDE_DIRS]
        rel_root = os.path.relpath(root, project_path)
        root_parts = set(rel_root.replace("\\", "/").split("/"))

        # 只扫描测试目录下的 .c 文件，或项目根下的 *_test.c / *_check.c
        is_test_dir = bool(root_parts & EXISTING_TEST_DIRS)
        for fname in filenames:
            if not fname.endswith(".c"):
                continue
            if is_test_dir or fname.endswith("_test.c") or fname.endswith("_check.c"):
                abs_path = os.path.join(root, fname)
                rel_path = os.path.relpath(abs_path, project_path)
                test_files.append((rel_path, abs_path))

    if not test_files:
        logger.info("[Coverage] 未找到项目自带测试文件")
        return {}

    # 扫描
    coverage: dict[str, dict] = {}
    for rel_path, abs_path in test_files:
        try:
            with open(abs_path, encoding="utf-8", errors="replace") as fh:
                content = fh.read()
        except OSError:
            continue
        matches = pattern.findall(content)
        for name in matches:
            if name not in coverage:
                coverage[name] = {"test_files": [], "call_count": 0}
            entry = coverage[name]
            if rel_path not in entry["test_files"]:
                entry["test_files"].append(rel_path)
            entry["call_count"] += 1

    covered = len(coverage)
    total = len(name_set)
    logger.info(
        f"[Coverage] 自带测试覆盖: {covered}/{total} 接口 "
        f"({100 * covered // total if total else 0}%), "
        f"扫描了 {len(test_files)} 个测试文件"
    )
    return coverage
