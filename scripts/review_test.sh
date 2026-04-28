#!/usr/bin/env bash
# ──────────────────────────────────────────────────
# review_test.sh — 代码改动审查 + 测试覆盖闸门
#
# 用法: bash scripts/review_test.sh [BASE_REF]
#   BASE_REF: 对比基准 (默认 HEAD)
#
# 输出: PASS / FAIL + 详细 gap 列表
# 退出码: 0=通过, 1=有 gap, 2=测试失败
# ──────────────────────────────────────────────────
set -euo pipefail

BASE_REF="${1:-HEAD}"
PROJECT_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$PROJECT_ROOT"

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[0;33m'
CYAN='\033[0;36m'
NC='\033[0m'

echo -e "${CYAN}═══════════════════════════════════════════${NC}"
echo -e "${CYAN}  review_test.sh — 代码审查 + 测试覆盖闸门${NC}"
echo -e "${CYAN}  基准: ${BASE_REF}${NC}"
echo -e "${CYAN}═══════════════════════════════════════════${NC}"
echo ""

GAPS=()
WARNINGS=()

# ── 1. 识别改动的 Python 模块 ──
echo -e "${YELLOW}[1/5] 识别改动文件...${NC}"

# 获取已暂存 + 未暂存修改的 .py 文件（排除 tests/ 和 tmp/）
CHANGED_PY=$(git diff --name-only "$BASE_REF" -- '*.py' \
    | grep -v '^tests/' \
    | grep -v '^tmp/' \
    | grep -v '^setup\.py$' \
    | grep -v '__pycache__' \
    || true)

# 也加入暂存区的变更
STAGED_PY=$(git diff --cached --name-only -- '*.py' \
    | grep -v '^tests/' \
    | grep -v '^tmp/' \
    | grep -v '^setup\.py$' \
    | grep -v '__pycache__' \
    || true)

CHANGED_PY=$(echo -e "${CHANGED_PY}\n${STAGED_PY}" | sort -u | grep -v '^$' || true)

if [ -z "$CHANGED_PY" ]; then
    echo -e "  ${GREEN}无 Python 源码改动，跳过${NC}"
    echo ""
    echo -e "${GREEN}══ PASS ══${NC}"
    exit 0
fi

echo "$CHANGED_PY" | while read -r f; do
    echo "  • $f"
done
echo ""

# ── 2. 检查测试文件存在性 ──
echo -e "${YELLOW}[2/5] 检查测试覆盖映射...${NC}"

while IFS= read -r src_file; do
    [ -z "$src_file" ] && continue

    # 提取模块名: agents/designer.py → designer
    #             orchestrator.py → orchestrator
    #             utils/docker_manager.py → docker_manager (仅取 basename)
    module_base=$(basename "$src_file" .py)

    # 跳过 __init__, conftest 等
    case "$module_base" in
        __init__|conftest|__main__|main) continue ;;
    esac

    test_file="tests/test_${module_base}.py"

    if [ ! -f "$test_file" ]; then
        GAPS+=("MISSING_TEST_FILE: $src_file → 缺少 $test_file")
        echo -e "  ${RED}✗${NC} $src_file → $test_file ${RED}不存在${NC}"
    else
        echo -e "  ${GREEN}✓${NC} $src_file → $test_file"
    fi
done <<< "$CHANGED_PY"
echo ""

# ── 3. 检查改动函数的测试引用 ──
echo -e "${YELLOW}[3/5] 检查改动函数的测试引用...${NC}"

while IFS= read -r src_file; do
    [ -z "$src_file" ] && continue

    module_base=$(basename "$src_file" .py)
    case "$module_base" in
        __init__|conftest|__main__) continue ;;
    esac

    test_file="tests/test_${module_base}.py"
    [ ! -f "$test_file" ] && continue

    # 提取改动涉及的函数名 (def xxx 行)
    changed_funcs=$(git diff "$BASE_REF" -- "$src_file" \
        | grep -E '^\+.*def ' 2>/dev/null \
        | grep -vF '+++' \
        | sed 's/^+.*def \([a-zA-Z_][a-zA-Z0-9_]*\).*/\1/' \
        || true)

    # 也检查暂存区
    staged_funcs=$(git diff --cached -- "$src_file" \
        | grep -E '^\+.*def ' 2>/dev/null \
        | grep -vF '+++' \
        | sed 's/^+.*def \([a-zA-Z_][a-zA-Z0-9_]*\).*/\1/' \
        || true)

    changed_funcs=$(echo -e "${changed_funcs}\n${staged_funcs}" | sort -u | grep -v '^$' || true)

    [ -z "$changed_funcs" ] && continue

    while IFS= read -r func; do
        [ -z "$func" ] && continue
        # 跳过私有方法（__xx__）和过于通用的名字
        case "$func" in
            __*) continue ;;
        esac

        # 在测试文件中搜索函数名（import 或直接调用）
        if grep -qF "$func" "$test_file" 2>/dev/null; then
            echo -e "  ${GREEN}✓${NC} ${module_base}.${func}() → 已在测试中引用"
        else
            # 也检查 test_integration.py
            if grep -qF "$func" tests/test_integration.py 2>/dev/null; then
                echo -e "  ${GREEN}✓${NC} ${module_base}.${func}() → 已在集成测试中引用"
            else
                GAPS+=("UNTESTED_FUNC: ${module_base}.${func}() 改动但无测试引用")
                echo -e "  ${RED}✗${NC} ${module_base}.${func}() ${RED}改动但无测试引用${NC}"
            fi
        fi
    done <<< "$changed_funcs"
done <<< "$CHANGED_PY"
echo ""

# ── 4. §11 截断检测 ──
echo -e "${YELLOW}[4/5] §11 截断检测 (禁止对 LLM 内容做截断)...${NC}"

# 在改动的 diff 中扫描截断模式
# 匹配 [:数字] 但排除日志行 (logger./print(/echo)
TRUNC_HITS=$(git diff "$BASE_REF" -- '*.py' \
    | grep -n '^+' \
    | grep -v '^+++ ' \
    | grep -E '\[:([0-9]+)\]|截断|_MAX_.*LINES' \
    | grep -viE 'logger\.|logging\.|print\(|# 日志|# log|format_report|__repr__|__str__' \
    || true)

if [ -n "$TRUNC_HITS" ]; then
    echo -e "  ${RED}⚠ 发现疑似 §11 截断:${NC}"
    echo "$TRUNC_HITS" | head -20 | while IFS= read -r line; do
        echo -e "    ${RED}${line}${NC}"
    done
    WARNINGS+=("§11_TRUNCATION: diff 中存在疑似截断模式，请确认是否为日志输出")
else
    echo -e "  ${GREEN}✓ 未发现 §11 截断${NC}"
fi
echo ""

# ── 5. 运行测试 ──
echo -e "${YELLOW}[5/5] 运行测试套件...${NC}"

if .venv/bin/python -m pytest tests/ -q --tb=short 2>&1; then
    echo -e "  ${GREEN}✓ 全部通过${NC}"
    TEST_OK=true
else
    echo -e "  ${RED}✗ 测试失败${NC}"
    TEST_OK=false
fi
echo ""

# ── 汇总 ──
echo -e "${CYAN}═══════════════════════════════════════════${NC}"

EXIT_CODE=0

if [ ${#GAPS[@]} -gt 0 ]; then
    echo -e "${RED}发现 ${#GAPS[@]} 个覆盖 GAP:${NC}"
    for gap in "${GAPS[@]}"; do
        echo -e "  ${RED}•${NC} $gap"
    done
    EXIT_CODE=1
fi

if [ ${#WARNINGS[@]} -gt 0 ]; then
    echo -e "${YELLOW}⚠ ${#WARNINGS[@]} 个警告:${NC}"
    for w in "${WARNINGS[@]}"; do
        echo -e "  ${YELLOW}•${NC} $w"
    done
fi

if [ "$TEST_OK" = false ]; then
    echo -e "${RED}测试套件未通过${NC}"
    EXIT_CODE=2
fi

if [ $EXIT_CODE -eq 0 ]; then
    echo -e "${GREEN}══ PASS ══${NC}"
    echo -e "${GREEN}代码审查通过，测试覆盖完整，可以 commit${NC}"
else
    echo -e "${RED}══ FAIL ══${NC}"
    echo -e "${RED}请先补充缺失的测试用例，再 commit${NC}"
fi

exit $EXIT_CODE
