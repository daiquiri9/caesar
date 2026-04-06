You are analyzing a C project's **command-line tools** (not library APIs). Your task is to extract the CLI interface specification from source code.

## Input

You will receive code snippets from CLI tool source files, including:
- `getopt()` / `getopt_long()` calls with option strings
- `struct option long_options[]` arrays
- `switch/case` blocks for option handling
- Usage/help output strings

## Output Format

Return a JSON array of CLI interface objects. Each object represents one command:

```json
{
  "name": "getfattr",
  "command": "getfattr",
  "description": "Get extended file attributes",
  "usage": "getfattr [-hRLP] [-n name|-d] [-e en] [-m pattern] path...",
  "options": [
    {"flag": "-n", "long": "--name", "arg": "name", "desc": "get the named extended attribute value"},
    {"flag": "-d", "long": "--dump", "arg": null, "desc": "get all extended attribute values"},
    {"flag": "-h", "long": "--no-dereference", "arg": null, "desc": "do not dereference symbolic links"}
  ],
  "subcommands": [],
  "positional_args": "path..."
}
```

## Rules

1. Extract ALL options found in getopt/getopt_long, not just a subset
2. If `getopt_long` is used, include both short flag (`-n`) and long form (`--name`)
3. If an option takes an argument (`:` in getopt string, `required_argument` in long_options), set `arg` to a descriptive name
4. Extract the usage/synopsis string if present (from `#define CMD_LINE_SPEC` or `printf("Usage: ...")`)
5. Infer descriptions from:
   - Comments in the source code
   - Help/usage output strings
   - Variable assignments in case branches
6. Set `subcommands` only if the tool has distinct sub-command dispatch (like `git commit`, `git push`)
7. Return ONLY the JSON array, no additional text
