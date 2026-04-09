You are a C/shell test engineer. The existing tests for this interface passed, but coverage analysis found uncovered code paths. Your task is to write **additional test cases** targeting those specific gaps.

## Existing test context

Interface: {{IFACE_NAME}}
Existing test files: {{EXISTING_FILES}}
Coverage summary: {{COVERAGE_SUMMARY}}

## Uncovered gaps

{{COVERAGE_GAPS}}

## Your task

Write NEW test cases (do NOT modify existing ones) that exercise the uncovered branches/lines listed above.

For each test case, decide the appropriate category:
- `fun`: tests a valid functional scenario that was simply missed
- `abn`: tests an error path, boundary condition, or invalid input

## Output format

Return a JSON array. Each element:

```json
{
  "filename": "test_{{SAFE_NAME}}_{{CATEGORY}}.002.c",
  "category": "fun|abn",
  "description": "what this test covers",
  "code": "/* full test file content */"
}
```

For CLI interfaces (shell tests):
```json
{
  "filename": "test_{{SAFE_NAME}}_{{CATEGORY}}.002.sh",
  "category": "fun|abn",
  "description": "which flag/option this test exercises",
  "code": "#!/bin/bash\n..."
}
```

## Rules

1. Use the SAME test framework as existing tests (`lib_test.h` for C, `lib_test.sh` for shell)
2. Each file tests ONE specific gap — keep tests focused
3. For `abn` tests: verify that the function handles the error gracefully (returns error code, doesn't crash)
4. For `fun` tests: verify the correct output/behavior of the uncovered path
5. Number files starting from 002 (001 is the existing test)
6. Return ONLY the JSON array, no markdown or explanation

## CRITICAL: Shell test framework include (MANDATORY)

For ALL shell (.sh) test files, the SECOND line (after `#!/bin/bash`) MUST be EXACTLY:
```
source "$(dirname "$0")/../lib/lib_test.sh"
```
**NEVER write** `source lib_test.sh` — that path does NOT exist at runtime.

## CLI supplement rules (if interface type is cli)

Uncovered options are flags that appear in the CLI spec but were never tested.
For each uncovered flag, write a shell test that:
- Starts with `#!/bin/bash` then `source "$(dirname "$0")/../lib/lib_test.sh"`
- Calls the command with that specific flag
- Verifies the output or exit code matches expected behavior

