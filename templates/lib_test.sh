#!/bin/bash
# lib_test.sh - Shell 测试框架公共库
#
# 用法: source "$(dirname "$0")/lib_test.sh"
#
# 提供函数:
#   test_start "测试名"    - 初始化测试
#   assert_eq val1 val2 msg - 断言相等
#   assert_ok cmd msg       - 断言命令成功
#   assert_fail cmd msg     - 断言命令失败
#   assert_contains str sub msg - 断言包含子串
#   test_end               - 打印汇总，失败则 exit 1

_TEST_TOTAL=0
_TEST_FAIL=0
_TEST_NAME=""

test_start() {
    _TEST_NAME="$1"
    _TEST_TOTAL=0
    _TEST_FAIL=0
    echo "=== $_TEST_NAME ==="
}

_pass() {
    _TEST_TOTAL=$((_TEST_TOTAL + 1))
    echo "PASS: $1"
}

_fail() {
    _TEST_TOTAL=$((_TEST_TOTAL + 1))
    _TEST_FAIL=$((_TEST_FAIL + 1))
    echo "FAIL: $1" >&2
}

assert_eq() {
    if [ "$1" = "$2" ]; then
        _pass "$3"
    else
        _fail "$3 (expected '$2', got '$1')"
    fi
}

assert_ok() {
    local msg="$2"
    if eval "$1" >/dev/null 2>&1; then
        _pass "$msg"
    else
        _fail "$msg (command failed: $1)"
    fi
}

assert_fail() {
    local msg="$2"
    if eval "$1" >/dev/null 2>&1; then
        _fail "$msg (command should have failed: $1)"
    else
        _pass "$msg"
    fi
}

assert_contains() {
    if echo "$1" | grep -qF "$2"; then
        _pass "$3"
    else
        _fail "$3 (string does not contain '$2')"
    fi
}

test_end() {
    echo ""
    echo "--- 结果: $((_TEST_TOTAL - _TEST_FAIL))/$_TEST_TOTAL 通过 ---"
    if [ "$_TEST_FAIL" -gt 0 ]; then
        exit 1
    fi
}

# 自动清理临时文件
_CLEANUP_FILES=()
cleanup_register() {
    _CLEANUP_FILES+=("$1")
}

_cleanup() {
    for f in "${_CLEANUP_FILES[@]}"; do
        rm -rf "$f" 2>/dev/null
    done
}
trap _cleanup EXIT
