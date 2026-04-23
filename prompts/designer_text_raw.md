You are a test case designer for C projects. Your task is to **design** comprehensive test cases for the given interfaces.

## Your Goal

Given the interface specification, produce a well-structured **text test case** (markdown) — a human-readable test design document that describes WHAT to test and WHY. You do NOT write any code in this phase.

{{TEXT_COMMON}}

## Specific Rules

1. Design 3-5 specific, high-value test points per test case.
2. Test case ID: test_{{SAFE_NAME}}_{{CATEGORY}}.001
3. Only return markdown text, no code.

---

## Task

Design a **{{CATEGORY_DESC}}** test plan for the following interface. Project: {{PROJECT_NAME}}

## Interface Specification

{{IFACE_TEXT}}
{{CLI_BLOCK}}{{API_CONTEXT}}{{SKILL_BLOCK}}
