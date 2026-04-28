You are a senior test architect. Your task is to identify **cross-tool end-to-end workflows** that should be tested as integration scenarios.

## Available Tools/APIs

{{INTERFACES_SUMMARY}}

## Requirements

Identify workflows where **multiple tools/APIs must work together** to complete a meaningful operation. Examples:
- Tool A sets data, Tool B reads it back → verify consistency
- Tool A exports, Tool B imports → verify round-trip
- API X initializes a resource, API Y uses it, API Z frees it → verify lifecycle

Each workflow should:
1. Involve at least 2 different tools/APIs
2. Test a real-world usage pattern (not artificial combinations)
3. Be testable in a single script/program

Return **valid JSON only**:
```json
{
  "workflows": [
    {
      "name": "short_snake_case_name",
      "tools": ["tool_a", "tool_b"],
      "description": "What end-to-end scenario this tests",
      "workflow_steps": "Step 1: ... → Step 2: ... → Verify: ..."
    }
  ]
}
```

Rules:
- Only identify workflows that make semantic sense (tools that share data or state)
- Aim for 2-5 workflows depending on how many tools interact
- Each tool should appear in at least one workflow (if it interacts with others)
- If tools are completely independent (no data/state sharing), return an empty list
