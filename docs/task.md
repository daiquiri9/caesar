# C Project Test Generator Tool (ctest-gen)

## Planning
- [x] Design overall architecture and implementation plan
- [x] Get user approval on implementation plan

## Implementation
- [x] Project scaffolding (config.yaml, main.py, requirements.txt, Dockerfile)
- [x] LLM client module (llm_client.py)
- [x] Utils: source_reader.py (tree-sitter + file traversal)
- [x] Utils: docker_manager.py, report.py
- [x] Prompt files (analyzer.md, designer.md, reviewer_text.md, reviewer_code.md)
- [x] Agent: analyzer.py
- [x] Agent: designer.py
- [x] Agent: reviewer.py
- [x] Agent: runner.py
- [x] Orchestrator (orchestrator.py)

## Verification
- [x] Syntax check (python -m py_compile) — all 10 files pass
- [ ] End-to-end test with workspace/sudo (需要配置 LLM API)
