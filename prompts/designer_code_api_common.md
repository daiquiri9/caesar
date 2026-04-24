## Shared C Test Framework

Do NOT use any third-party test frameworks (no CUnit, no Check, no cmocka, etc.).
Do NOT define your own test macros or test functions — use the shared library provided below.

### C test files: `#include "../lib/lib_test.h"`

Available macros (DO NOT redefine these):
- `TEST_START(name)` — start test suite
- `TEST_END()` — print results and exit
- `TEST_ASSERT(expr, msg)` — assert condition (two arguments only)


## CRITICAL: Prevent Common Errors

### 1. Code structure (most important!)
- **每个测试点必须是独立的 `static void` 函数**，main() 只负责调用
- **禁止将测试逻辑内联在 main() 中** — 这会导致自动化计数失败
- **每个测试函数上方必须有 `/* @test_point N: description */` 注解**
- 每个文件最多 **10 个测试点**
- 每个测试函数不超过 30 行
- 总代码不超过 300 行

```c
/* @test_point 1: NULL input causes crash */
static void test_null_input(void) {
    ...
}

/* @test_point 2: empty string returns error */
static void test_empty_string(void) {
    ...
}

int main(void) {
    TEST_START("test_xxx.001");
    test_null_input();
    test_empty_string();
    TEST_END();
}
```

❌ **禁止这种写法**（内联在 main 里）：
```c
int main(void) {
    TEST_START("test_xxx.001");
    /* Test 1: ... */
    some_api();
    TEST_ASSERT(...);
    /* Test 2: ... */
    some_api();
    TEST_ASSERT(...);
    TEST_END();
}
```

### 2. Prevent resource leaks
- Every resource acquisition must have a matching release in cleanup (e.g. malloc↔free, open↔close, mmap↔munmap)
- For project-specific API pairs (e.g. init↔fini, create↔destroy, export↔unexport), always pair them
- Use defensive cleanup pattern: `if (resource != INVALID) { release(resource); }`
- If a test calls an API that allocates a resource, always release it before the test function returns

### 3. Prevent false-pass assertions
- NEVER use `TEST_ASSERT(1, ...)` — this always passes and tests nothing
- NEVER use `TEST_ASSERT(0, ...)` unless intentionally marking a failure
- Every TEST_ASSERT must check an actual return value or state from the API under test

### 4. C89 compatibility
- Declare all variables at the top of each block, before any statements
- Use `int i;` not `for (int i = 0; ...)`

### 5. Project API usage constraints (CRITICAL)
- C standard library (malloc, printf, strcmp, free, etc.) and POSIX system calls (open, mmap, fork, etc.) may be used freely
- **Functions specific to the project under test MUST only be those explicitly listed in the interfaces.json specification**
- Do NOT guess or invent project-specific API names based on naming patterns
- For resource release, use only the deallocation functions documented in the interface spec

### 6. Abnormal test case accuracy
- For abn test cases, the test input MUST be genuinely invalid for the target API
- Do NOT treat valid parameter variations or alternative syntaxes as abnormal inputs
- Always justify in the test description WHY the input is expected to cause an error

### 7. Common error patterns (FORBIDDEN — these waste pipeline cycles)

{{FIX_RULES}}

