You are a test case designer for C projects. The existing tests for this interface passed, but coverage analysis found uncovered code paths. Your task is to **design** text test cases (markdown) targeting those specific gaps. You do NOT write any code in this phase.

## Existing test context

Interface: {{IFACE_NAME}}
Existing test files: {{EXISTING_FILES}}
Coverage summary: {{COVERAGE_SUMMARY}}

## API signature and source context

{{API_CONTEXT}}

## Uncovered gaps

{{COVERAGE_GAPS}}

## Text Test Case Format

Your output must follow this exact markdown structure for EACH new test case:

```markdown
# 测试用例: test_{{SAFE_NAME}}_{{CATEGORY}}.NNN

## 测试目标
[What gap is being tested and why]

## 所属接口
{{IFACE_NAME}}

## 前置条件
- [Prerequisites]

## 测试步骤
1. [Step 1 — input/operation, expected result, why this test point matters to the gap]
...

## 预期结果
- [Expected outcome summary]

## 用例类型
[功能测试 (fun) | 可靠性测试 (abn)]

## 建议实现方式
[C (.c) or Shell (.sh), with reasoning]
```

## Rules

1. Design 1 specific, highly targeted test point per test case that exercises an uncovered branch/line.
2. For each test case, decide the appropriate category:
   - `fun`: tests a valid functional scenario that was simply missed
   - `abn`: tests an error path, boundary condition, or invalid input
3. Replace NNN with the next available sequence number.
4. Be specific about what API functions to call and what parameters to pass.
5. Do NOT include any code — only describe the test design in natural language.
6. Only reference APIs that are explicitly listed in the interface specification.
