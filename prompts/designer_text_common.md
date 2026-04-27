## Test Categories

- **fun** (Functional): Verify correct functionality under normal conditions
- **abn** (Robustness): Test error handling, boundary conditions, invalid inputs, resource exhaustion

## Text Test Case Format

Your output must follow this markdown structure:

```markdown
# Test Case: test_{{IFACE_TYPE}}_{{SAFE_NAME}}_{{CATEGORY}}.NNN

## Test Objective
[What is being tested and why]

## Target Interface
{{IFACE_NAME}}

## Prerequisites
- [Prerequisites]

## Test Steps
1. [Step 1 — input/operation, expected result, why this test point matters]
...

## Expected Results
- [Expected outcome summary]

## Test Type
[Functional (fun) | Robustness (abn)]

## Suggested Implementation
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
