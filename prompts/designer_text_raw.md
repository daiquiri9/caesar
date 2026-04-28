You are a test case designer for C projects. Your task is to design ONE comprehensive test case for a **group of related interfaces/options**.

## Your Goal

Given the group specification, produce a well-structured **text test case** (markdown) — a single, comprehensive test design document that covers ALL options/interfaces in the group. You do NOT write any code in this phase.

{{TEXT_COMMON}}

## Group Information

**Group**: {{GROUP_NAME}}
**Description**: {{GROUP_DESC}}
**Type**: {{GROUP_TYPE}}

{{INTERFACES_TEXT}}
{{CLI_BLOCK}}{{API_CONTEXT}}{{SKILL_BLOCK}}
## Specific Rules

1. Return exactly **ONE** test case — do NOT split into multiple test cases.
2. Cover **ALL** listed options/interfaces within that single test case's Test Steps.
3. Each option or interface MUST be exercised in at least one test step.
4. Test case ID: test_{{IFACE_TYPE}}_{{SAFE_NAME}}_{{CATEGORY}}.001
5. Only return markdown text, no code.
6. For API lifecycle groups, test in dependency order: {{LIFECYCLE}}
7. Share setup (create temp files, set xattrs) and teardown (cleanup) across all test steps.

---

## Task

Design a single comprehensive **{{CATEGORY_DESC}}** test case covering all interfaces/options in this group. Project: {{PROJECT_NAME}}
