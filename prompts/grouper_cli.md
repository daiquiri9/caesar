You are a senior test architect. Your task is to group CLI options of a command-line tool into **functional test groups**.

## Command: {{COMMAND}}

### Usage
```
{{USAGE}}
```

### Options
{{OPTIONS_TEXT}}

## Requirements

Group the above options by **functional area**. Each group should contain options that:
1. Are functionally related (e.g., symlink handling, output format, recursion)
2. Can be meaningfully tested together in a single test script
3. Each option MUST appear in exactly one group

Return **valid JSON only**, with this structure:
```json
{
  "groups": [
    {
      "name": "short_snake_case_name",
      "options": ["-x", "--long-opt"],
      "description": "What this group tests"
    }
  ]
}
```

Rules:
- Every option listed above MUST appear in exactly one group
- Group names should be descriptive and in snake_case
- Aim for 2-5 groups depending on the number of options
- If an option doesn't fit any group, create a group called "misc"
