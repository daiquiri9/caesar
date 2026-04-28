"""知识存储模块

跨轮次积累的结构化知识，供 Designer 在生成代码时参考。
Reviewer 和 Runner 发现的高价值问题会被提取为知识条目，
避免同类错误在后续轮次中重复出现。
"""

import json
import logging
import os
import re

logger = logging.getLogger(__name__)

# 文件名
KNOWLEDGE_FILE = "knowledge.json"

# 知识库最大条目数（防止无限膨胀导致 prompt 过长）
MAX_KNOWLEDGE_ENTRIES = 200

# 已知问题模式分类
PATTERN_NULL_CRASH = "null_crash"
PATTERN_RESOURCE_LEAK = "resource_leak"
PATTERN_API_MISUSE = "api_misuse"
PATTERN_ASSERTION_LOGIC = "assertion_logic"
PATTERN_COMPILE_ERROR = "compile_error"
PATTERN_RUNTIME_ENV = "runtime_env"
PATTERN_FLAG_HALLUCINATION = "flag_hallucination"
PATTERN_SYMLINK_ENV = "symlink_env"
PATTERN_OUTPUT_MISMATCH = "output_mismatch"


# 从 runner/reviewer 输出中提取模式的确定性规则
# lesson_template: str → 固定模板, None → 使用原始错误首行, "_extract_flag_lesson" → 调用专用提取器

# ── flag 幻觉专用 lesson 提取器 ──
_RE_INVALID_FLAG = re.compile(
    r"(?:invalid|illegal|unrecognized) option"
    r"\s*(?:"
    r"--\s*'?([^\s'\"]+)"       # format: option -- 'X' / option -- X
    r"|:\s*-{1,2}([^\s'\"]+)"   # format: option: -X / option: --foo
    r"|'(-{1,2}[^\s'\"]+)'"     # format: option '--raw' / option '-B'
    r")",
    re.I,
)


def _extract_flag_lesson(text: str, cmd: str = "") -> str:
    """从 'invalid option -- X' 类错误中提取结构化教训。

    Returns:
        e.g. "setfattr does NOT have -B option. NEVER use -B in test scripts."
    """
    flags = set()
    for m in _RE_INVALID_FLAG.finditer(text):
        # 3 alternation groups — pick the first non-empty one
        raw = next((g for g in m.groups() if g), "")
        flag = raw.strip("'-")
        if flag:
            flags.add(flag)
    if not flags:
        # fallback: 返回原始错误首行
        return text.strip().split('\n')[0].strip()
    flag_list = ", ".join(f"-{f}" for f in sorted(flags))
    if cmd:
        return f"{cmd} does NOT have {flag_list} option. NEVER use {flag_list} in test scripts."
    return f"Command does NOT have {flag_list} option. NEVER use {flag_list} in test scripts."


# ── 输出格式不匹配专用提取器 ──
_RE_OUTPUT_MISMATCH = re.compile(
    r"expected\s+'([^']{0,80})'.*?got\s+'([^']{0,200})'",
    re.I | re.DOTALL,
)


def _extract_output_mismatch_lesson(text: str) -> str:
    """从 assertion 'expected X, got Y' 中提取输出格式教训。"""
    m = _RE_OUTPUT_MISMATCH.search(text)
    if m:
        expected = m.group(1).strip()
        got = m.group(2).strip()
        got_first_line = got.split('\n')[0][:120]
        return (
            f"Command output is NOT '{expected}'. "
            f"Actual format: '{got_first_line}'. "
            f"Parse or grep the output to extract the value, do NOT compare raw output directly."
        )
    return text.strip().split('\n')[0].strip()


_EXTRACTION_RULES: list[tuple[re.Pattern, str, str | None]] = [
    # (正则, 模式分类, 教训模板)  lesson_template=None → 使用原始错误消息
    (re.compile(r"SIGSEGV|Segmentation fault|signal 11", re.I),
     PATTERN_NULL_CRASH,
     "传入非法指针导致 SIGSEGV，必须用 fork() 隔离崩溃测试"),
    (re.compile(r"SIGABRT|signal 6|abort", re.I),
     PATTERN_NULL_CRASH,
     "触发 SIGABRT，需用 fork() 隔离异常终止测试"),
    (re.compile(r"undefined reference|ld returned", re.I),
     PATTERN_COMPILE_ERROR,
     None),  # 保留原始链接错误（含具体符号名）
    (re.compile(r"implicit declaration|undeclared identifier", re.I),
     PATTERN_COMPILE_ERROR,
     None),  # 保留原始编译错误
    (re.compile(r"TEST_ASSERT\s*\(\s*1\s*,", re.I),
     PATTERN_ASSERTION_LOGIC,
     "TEST_ASSERT(1, ...) 永远通过，是无效断言"),
    # symlink xattr 环境限制（比通用 PATTERN_RUNTIME_ENV 优先，生成精准 lesson）
    (re.compile(
        r"(?:symlink|link|lnk).*(?:Operation not (?:permitted|supported)|not permitted)"
        r"|(?:Operation not (?:permitted|supported)|not permitted).*(?:symlink|link|lnk)",
        re.I,
    ),
     PATTERN_SYMLINK_ENV,
     "Linux 内核不允许对 symlink 设置 user.* xattr (Operation not permitted)。"
     " 不要生成对 symlink 执行 setfattr/setxattr 的测试用例。"
     " 若需测试 symlink 场景，仅测试通过 symlink 读取/跟随目标文件的 xattr。"),
    # 通用环境限制（symlink 规则未命中时的兜底）
    (re.compile(
        r"ATTR_DONTFOLLOW|XATTR_NOFOLLOW|Operation not supported|"
        r"Permission denied|not permitted|not supported on",
        re.I,
    ),
     PATTERN_RUNTIME_ENV,
     None),  # 保留原始环境错误消息
    # CLI 幻觉（非法参数）— 提取具体 flag 名，生成结构化教训
    (re.compile(r"invalid option --|unrecognized option|illegal option --", re.I),
     PATTERN_FLAG_HALLUCINATION,
     "_extract_flag_lesson"),  # 特殊标记：由 extract_knowledge 中的 helper 处理
    # C函数调用约束错误（由于 LLM 幻想参数数量或类型不对导致的编译报错）
    (re.compile(r"too few arguments to function|too many arguments to function|incompatible pointer types|incompatible type", re.I),
     PATTERN_API_MISUSE,
     None),
    # 资源泄漏与内存越界（AddressSanitizer 等检测）
    (re.compile(r"AddressSanitizer:|LeakSanitizer:|memory leak|use-after-free|heap-buffer-overflow", re.I),
     PATTERN_RESOURCE_LEAK,
     None),
    # 输出格式不匹配（expected 'X', got 'Y'）— 比通用 FAIL 规则优先
    (re.compile(r"expected\s+'[^']*'.*?got\s+'[^']*'", re.I | re.DOTALL),
     PATTERN_OUTPUT_MISMATCH,
     "_extract_output_mismatch_lesson"),
    # Caesar 测试框架的通用断言失败（提取出那句 FAIL，告诉 LLM 是哪个逻辑断言不过）
    (re.compile(r"FAIL:\s+(.*)", re.I),
     PATTERN_ASSERTION_LOGIC,
     None),
]


# 知识库→源码确定性匹配器（Reviewer._check_known_issues 消费）
# pattern_name → callable(content: str) -> bool
KNOWLEDGE_CODE_MATCHERS: dict[str, callable] = {
    PATTERN_NULL_CRASH: lambda c: "longjmp" in c,
    "framework_misuse": lambda c: any(
        m in c for m in ("TEST_ASSERT_EQ", "TEST_ASSERT_NEQ", "TEST_ASSERT_NOT_NULL")
    ),
    PATTERN_ASSERTION_LOGIC: lambda c: bool(
        re.search(r'TEST_ASSERT\s*\(\s*1\s*,', c)
    ),
    PATTERN_COMPILE_ERROR: lambda c: "implicit declaration" in c,
}


def load_knowledge(output_dir: str) -> list[dict]:
    """加载已有知识库"""
    path = os.path.join(output_dir, KNOWLEDGE_FILE)
    if not os.path.isfile(path):
        return []
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        logger.warning(f"加载知识库失败: {e}")
        return []


def save_knowledge(output_dir: str, entries: list[dict]):
    """保存知识库（原子写入：先写临时文件再 rename）"""
    path = os.path.join(output_dir, KNOWLEDGE_FILE)
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(entries, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)
    logger.info(f"[Knowledge] 知识库已更新: {len(entries)} 条 → {path}")


def query_knowledge(entries: list[dict], api: str | None = None) -> list[dict]:
    """按 API 名查询相关知识

    返回: 与指定 API 相关的条目 + 所有通用条目（api 为空的）
    """
    if not entries:
        return []
    results = []
    for entry in entries:
        entry_api = entry.get("api", "")
        if not entry_api or (api and api in entry_api):
            results.append(entry)
    return results


def extract_knowledge(
    issues: list[dict],
    source: str,
    round_num: int,
) -> list[dict]:
    """从 reviewer/runner 的 issues 中提取知识条目

    使用确定性规则匹配，不依赖 LLM。

    Args:
        issues: reviewer 的 issues 或 runner 的 failures
        source: 来源标识，如 "reviewer" 或 "runner"
        round_num: 当前轮次

    Returns:
        提取到的知识条目列表
    """
    new_entries: list[dict] = []
    seen: set[tuple[str, str]] = set()  # (api, pattern) 去重

    for issue in issues:
        if not isinstance(issue, dict):
            continue

        # 拼接所有文本字段用于匹配
        text_parts = [
            str(issue.get("detail", "")),
            str(issue.get("error", "")),
            str(issue.get("stderr", "")),
            str(issue.get("stdout", "")),
            str(issue.get("output", "")),
        ]
        text = " ".join(text_parts)
        if not text.strip():
            continue

        # 提取关联的 API 名
        api = issue.get("interface", issue.get("api", ""))
        # 从文件名推断 API
        if not api:
            filename = issue.get("file", issue.get("filename", "")) or ""
            if filename.startswith("test_"):
                # test_cap_init_fun.001.c → cap_init
                parts = filename.replace("test_", "", 1).split("_")
                # 去掉最后的 category 和编号
                if len(parts) >= 2:
                    api = "_".join(parts[:-1]).split(".")[0]

        for pattern_re, pattern_name, lesson_template in _EXTRACTION_RULES:
            if pattern_re.search(text):
                key = (api, pattern_name)
                if key not in seen:
                    seen.add(key)
                    # 使用专用提取器或原始错误消息的第一行
                    if lesson_template == "_extract_flag_lesson":
                        # 从文件名推断命令名（如 test_cli_setfattr_xxx → setfattr）
                        fname = issue.get("file", issue.get("filename", "")) or ""
                        cmd = ""
                        if "_cli_" in fname:
                            # test_cli_setfattr_xxx → setfattr
                            after_cli = fname.split("_cli_", 1)[-1]
                            cmd = after_cli.split("_")[0]
                        lesson = _extract_flag_lesson(text, cmd)
                    elif lesson_template == "_extract_output_mismatch_lesson":
                        lesson = _extract_output_mismatch_lesson(text)
                    elif lesson_template is None:
                        first_line = text.strip().split('\n')[0].strip()
                        lesson = first_line if first_line else f"{pattern_name} 错误"
                    else:
                        lesson = lesson_template
                    new_entries.append({
                        "api": api,
                        "pattern": pattern_name,
                        "lesson": lesson,
                        "source": f"{source}:round_{round_num}",
                        "round": round_num,
                    })

    return new_entries


def merge_knowledge(
    existing: list[dict], new_entries: list[dict]
) -> list[dict]:
    """合并新知识到已有知识库（去重）

    去重规则:
    1. 同一 (api, pattern) 只保留最新的条目
    2. 同一 lesson 出现 ≥3 个不同 API 时，合并为通用条目（api=''），节省 prompt 上下文
    """
    # 以 (api, pattern) 为 key，后出现的覆盖先出现的
    index: dict[tuple[str, str], dict] = {}
    for entry in existing:
        key = (entry.get("api", ""), entry.get("pattern", ""))
        index[key] = entry
    for entry in new_entries:
        key = (entry.get("api", ""), entry.get("pattern", ""))
        index[key] = entry

    # 同一 lesson 跨 ≥3 个 API 时，升级为通用条目
    from collections import defaultdict
    lesson_apis: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for key, entry in index.items():
        lesson = entry.get("lesson", "")
        if lesson and key[0]:  # 只统计有 API 的条目
            lesson_apis[lesson].append(key)

    for _lesson, keys in lesson_apis.items():
        if len(keys) >= 3:
            # 取最新的一条作为通用条目
            latest = max((index[k] for k in keys), key=lambda e: e.get("round", 0))
            generic = {**latest, "api": ""}
            # 删除所有 API 专属条目，保留通用条目
            for k in keys:
                del index[k]
            generic_key = ("", generic.get("pattern", ""))
            index[generic_key] = generic

    result = list(index.values())

    # 条目上限: 防止知识库无限膨胀导致 prompt 过长
    if len(result) > MAX_KNOWLEDGE_ENTRIES:
        logger.warning(
            f"[Knowledge] 条目数 {len(result)} 超过上限 {MAX_KNOWLEDGE_ENTRIES}，"
            f"淘汰最旧的条目"
        )
        # 按 round 降序排列，保留最新的
        result.sort(key=lambda e: e.get("round", 0), reverse=True)
        result = result[:MAX_KNOWLEDGE_ENTRIES]

    return result
