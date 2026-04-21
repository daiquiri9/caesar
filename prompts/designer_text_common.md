## Test Categories

- **fun** (功能测试): Verify correct functionality under normal conditions
- **abn** (可靠性测试): Test error handling, boundary conditions, invalid inputs, resource exhaustion

## Text Test Case Format

Your output must follow this markdown structure:

```markdown
# 测试用例: test_{{SAFE_NAME}}_{{CATEGORY}}.NNN

## 测试目标
[What is being tested and why]

## 所属接口
{{IFACE_NAME}}

## 前置条件
- [Prerequisites]

## 测试步骤
1. [Step 1 — input/operation, expected result, why this test point matters]
...

## 预期结果
- [Expected outcome summary]

## 用例类型
[功能测试 (fun) | 可靠性测试 (abn)]

## 建议实现方式
[C (.c) or Shell (.sh), with reasoning]
```

## Common Text Rules

1. Each test point must have clear input, expected output, and rationale
2. For fun tests: focus on core functionality, return value correctness, state transitions
3. For abn tests: focus on NULL inputs, invalid parameters, resource exhaustion, boundary values
4. Be specific about what API functions to call and what parameters to pass
5. Do NOT include any code — only describe the test design in natural language
6. Consider resource lifecycle: mention which init/cleanup APIs should be paired
7. Only reference APIs that are explicitly listed in the interface specification
