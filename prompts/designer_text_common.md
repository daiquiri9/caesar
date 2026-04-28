## Test Categories

- **fun** (Functional): Verify correct functionality under normal conditions
- **abn** (Robustness): Test error handling, boundary conditions, invalid inputs, resource exhaustion

## Text Test Case Format

Return exactly **ONE** comprehensive test case that covers ALL interfaces/options in its group. Do NOT split into multiple separate test cases.

Your output must follow this markdown structure:

```markdown
# Test Case: test_{{IFACE_TYPE}}_{{SAFE_NAME}}_{{CATEGORY}}.001

## Test Objective
[What is being tested and why — summarize the scope of ALL options/interfaces covered]

## Target Interface
{{IFACE_NAME}}

## Prerequisites
- [Prerequisites]

## Test Steps
1. [Step 1 — input/operation, expected result, why this test point matters]
...
(Include test steps for EVERY option/interface in the group within this single test case)

## Expected Results
- [Expected outcome summary]

## Test Type
[Functional (fun) | Robustness (abn)]

## Suggested Implementation
[C (.c) or Shell (.sh), with reasoning]
```

## Common Text Rules

1. **Return exactly ONE test case** — combine all test points into a single comprehensive case with shared setup/teardown
2. Each test point must have clear input, expected output, and rationale
3. For fun tests: focus on core functionality, return value correctness, state transitions
4. For abn tests: focus on NULL inputs, invalid parameters, resource exhaustion, boundary values
5. Be specific about what API functions to call and what parameters to pass
6. Do NOT include any code — only describe the test design in natural language
7. Consider resource lifecycle: mention which init/cleanup APIs should be paired
8. Only reference APIs that are explicitly listed in the interface specification
