## Shared Shell Test Framework

Do NOT use any third-party test frameworks.
Do NOT define your own test functions — use the shared library provided below.

### Shell test files: `source "$(dirname "$0")/../lib/lib_test.sh"`

Available functions (DO NOT redefine these):
- `test_start "name"` — start test suite
- `assert_eq actual expected "msg"` — assert equal
- `assert_ne actual expected "msg"` — assert not equal
- `assert_contains "string" "substring" "msg"` — assert string contains substring
- `assert_succ "msg"` — assert **previous command** succeeded ($? == 0)
- `assert_fail "msg"` — assert **previous command** failed ($? != 0)
- `test_end` — print results and exit

**Usage pattern** — run command first, then assert on the next line:
```bash
# ✅ Check command succeeds
{{COMMAND}} -s myattr -V myvalue "$tmpfile"
assert_succ "set attr"

# ✅ Check command fails
{{COMMAND}} -g nonexistent "$tmpfile" 2>/dev/null
assert_fail "get missing attr should fail"

# ✅ Check output contains a pattern (use grep -q + assert_succ)
output=$({{COMMAND}} -d "$tmpfile" 2>&1)
echo "$output" | grep -q "myattr"
assert_succ "output should contain myattr"
```

## CLI Test Conventions

1. **必须使用 Shell 脚本 (.sh)**，不要用 C 代码
2. 用临时目录 `$(mktemp -d)` 隔离测试数据
3. 测试结束前 `rm -rf "$tmpdir"` 清理
4. 每个测试文件最多 **10 个测试点**
5. 每个测试点用注释 `# @test_point N: description` 标记

## Shell Script Quoting (CRITICAL)

- **NEVER nest double quotes unescaped**: `grep -q "key="value""` will trigger `shellcheck SC2140` and fail.
- **ALWAYS use single quotes for grep patterns containing double quotes**: `grep -q 'key="value"'`
- **ALWAYS quote variables**: use `"$output"` instead of `$output` to prevent word splitting bugs.

## Common error patterns (FORBIDDEN)

{{FIX_RULES}}
