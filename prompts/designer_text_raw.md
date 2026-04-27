You are a test case designer for C projects. Your task is to design comprehensive test cases for a **group of related interfaces/options**.

## Your Goal

Given the group specification, produce a well-structured **text test case** (markdown) — a human-readable test design document. You do NOT write any code in this phase.

{{TEXT_COMMON}}

## Group Information

**Group**: {{GROUP_NAME}}
**Description**: {{GROUP_DESC}}
**Type**: {{GROUP_TYPE}}

{{INTERFACES_TEXT}}
{{CLI_BLOCK}}{{API_CONTEXT}}{{SKILL_BLOCK}}
## Specific Rules

1. Design test points that cover **ALL** listed options/interfaces in this group.
2. Each option or interface MUST be exercised in at least one test point.
3. Test case ID: test_{{IFACE_TYPE}}_{{SAFE_NAME}}_{{CATEGORY}}.001
4. Only return markdown text, no code.
5. For API lifecycle groups, test in dependency order: {{LIFECYCLE}}

---

## Task

Design a **{{CATEGORY_DESC}}** test plan covering all interfaces/options in this group. Project: {{PROJECT_NAME}}
