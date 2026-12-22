# TestPilot 🧪🤖

**An autonomous Claude agent that writes tests that actually catch bugs, and proves it with mutation testing.**

Most "AI test generators" stop at coverage. Coverage only tells you a line *ran*, not that a test would *notice* if it were wrong. TestPilot is a tool-using agent built on Claude that:

1. reads your code and treats the docstrings as the spec,
2. writes pytest tests, runs them, and iterates on failures and uncovered branches,
3. **mutation-tests its own suite**: it deliberately breaks the code (`<` to `<=`, `+` to `-`, negated `if`s, changed constants) and writes new tests for every change the suite failed to notice,
4. sorts every failing test into *"my test is wrong"* (fix the test) or *"the code violates its spec"* (keep the test as `xfail(strict=True)` and file a structured bug report),
5. **never touches your source code.** Its tools physically can't.

```bash
pip install -e .
export ANTHROPIC_API_KEY=...
testpilot run examples/shopping_cart --source cart.py --target 90     # the agent
testpilot audit examples/shopping_cart --tests-dir tests_baseline     # grade any suite, no API key
```

---

## Why coverage lies: a real run of `testpilot audit`

`examples/shopping_cart/tests_baseline/` is a typical "we have tests" suite. Graded by TestPilot's built-in mutation engine:

```
tests:    9 passed, 0 failed, 0 errors, 0 xfailed
coverage: 100.0% (line + branch)
mutation score: 54.5%  (18/33 mutants killed, 0 by timeout, 8.8s)
surviving mutants (the suite did NOT notice these changes):
  cart.py:15 [constant] 0.18 -> 0.36        | GST_RATE = 0.18
  cart.py:14 [constant] 500.0 -> 1000.0     | DISCOUNT_CAP = 500.0
  cart.py:73 [arith] - -> +                 | taxable = self.subtotal() - self.discount()
  cart.py:35 [compare] < -> <=              | if price < 0:
  ...
```

The suite has **100% coverage, yet doubling GST, removing the discount cap or adding the discount instead of subtracting it all go unnoticed.** That gap is what the agent is built to close. The surviving-mutant list is fed straight back to Claude as its next task.

`audit` works on any pytest project and has a CI gate: `testpilot audit . --fail-under 80`.

## Why it's an *agent* and not a prompt

| | Single LLM call | **TestPilot** |
|---|---|---|
| Sees real test results | ❌ | ✅ runs pytest and reads the output |
| Fixes its own mistakes | ❌ | ✅ iterates on import errors and wrong expectations |
| Knows what's untested | ❌ | ✅ gets uncovered line and branch numbers every run |
| Knows whether tests are *strong* | ❌ | ✅ mutation score + surviving mutants |
| Tells test bugs from code bugs | ❌ | ✅ checks each failure against the spec |
| Safe to run unattended | ❌ | ✅ sandboxed tools, turn and token budgets |

## Architecture

```mermaid
flowchart LR
    U[CLI / CI / MCP client] -->|goal + targets| A[Agent loop<br/>agent.py]
    A -->|cached system + tools,<br/>compacted history| C[(Claude<br/>tool use)]
    C -->|tool_use blocks| A
    A -->|dispatch| T[Sandboxed Toolbox<br/>tools.py]
    T --> L[list_files / read_file<br/>read-only, root-confined]
    T --> W[write_test_file<br/>tests dir only, syntax-checked]
    T --> R[run_tests<br/>pytest + line/branch coverage]
    T --> M[run_mutation_tests<br/>AST mutants on a throwaway copy]
    T --> B[report_bug / finish]
    R -->|pass/fail, coverage,<br/>missing lines| A
    M -->|score + surviving mutants| A
    A --> TR[(JSONL trace)]
    A --> REP[Markdown QA report]
```

**Loop:** `explore → read spec → write tests → run → triage failures → close coverage gaps → mutation test → kill survivors → finish`

## Engineering decisions

**Safety (least privilege)**
- The agent reads only inside the project root and writes only `test_*.py` files inside `tests_generated/`. It can run only pytest. Path traversal (`../../etc/passwd`) comes back to the model as a tool error, so it recovers instead of crashing.
- It **cannot edit source code**, so it can't "fix" a bug by hiding it. Mutation testing runs on a temporary copy of the project; the real files are never modified (there's a test for this).
- Each pytest run has a timeout. A mutant that hangs the suite (an infinite loop) counts as caught.

**Claude API usage**
- **Prompt caching:** the system prompt, tool schemas and earlier turns are cached, so each turn mostly pays the cache-read price (5% of normal input on Sonnet 5.6). The report counts cache-read tokens separately and folds them into the cost estimate.
- **Thinking blocks** go back to the API exactly as received, as tool use requires.
- **Context compaction:** once a prompt passes 100k tokens, tool output older than the last 6 turns and old test-file bodies are elided. Editing history invalidates the signed thinking blocks after it, so those are dropped at the same moment. Claude can `read_file` the tests back from disk.
- **Parallel tool calls:** the model is encouraged to batch independent calls in one turn, and the loop answers each `tool_use` with a matching `tool_result` in order (tested).
- **Failure handling:** the SDK retries 429/5xx errors with backoff (`max_retries=5`). A hard API failure ends the run cleanly with everything produced so far kept. A cut-off (`max_tokens`) reply is continued; a model that stops early is nudged once.
- **Cost limits:** a turn limit, a total-token budget, and tool outputs truncated to about 6k characters.

**Mutation engine (`mutate.py`, ~200 lines, stdlib `ast` only)**
- Mutation operators: arithmetic, augmented assignment, comparison, boolean `and`/`or`, negated `if`/ternary, `return x` to `return None`, numeric and boolean constants. It skips docstrings and `if __name__ == "__main__"`.
- Mutants are indexed deterministically, sampled evenly when there are too many (`--max-mutants`), run with `-x` for early exit, and with bytecode writing disabled so no stale `.pyc` gets reused.
- It refuses to run on a red suite, because a mutation score from a failing suite means nothing.

**Observability:** every thought and tool call (input, output, duration, errors) goes to `testpilot_trace.jsonl`. Each run ends with a Markdown QA report covering the coverage trajectory, the mutation-score trajectory, bugs, tokens and estimated cost.

**Tested without an API key:** 34 tests, including a full agent session driven by a scripted fake Claude client. The sandbox, pytest subprocesses, coverage parsing, mutation engine and compaction are all real code. CI runs them on every push.

## Benchmark: does the agent actually find bugs?

`benchmarks/cases/` holds 6 small modules with **20 planted bugs** (off-by-one limits, broken rollbacks, wrong
tax order, bad eviction). `testpilot bench` plants the bugs, runs the agent, then grades its tests by running
them. No model judges the result.

| Measure | How it is decided |
|---|---|
| Bug caught | A generated test passes on the correct code and fails on the code with that one bug |
| Wrong test | A generated test fails on the correct code, so it contradicts the spec |
| False alarm | A bug report with no valid evidence test, or any bug reported on correct code |
| Cost | Token usage priced per run, including cache reads and writes |

**Result (22 December 2026, one run per case):** the agent and a one-shot prompt both caught 20 of 20 bugs, so these cases
are too easy to show a difference, and the agent cost about 2.4 times as much. All 23 of the agent's bug reports were real.
Three of them pointed to mistakes in the benchmark's own "correct" code. See [benchmarks/RESULTS.md](benchmarks/RESULTS.md).

Two controls make the numbers mean something: the agent also runs on the **correct** version of every module,
and a **one-shot baseline** gives the same model one prompt with no tools, to show what the agent loop adds.

```bash
testpilot bench --validate                       # check the cases themselves, no API key
testpilot bench --only wallet --max-cost 1       # one case first
testpilot bench --max-cost 10                    # everything; writes benchmarks/results/RESULTS.md
```

No API key? Add `--claude-code` to run on your Claude plan through [Claude Code](https://code.claude.com/docs). It gets
the same prompt and tools, and its built-in tools are switched off. Costs shown are then estimates of the API price, not
a charge. If you reach a plan limit, run the same command with `--resume` later. Keep the two ways of running separate
when comparing numbers, because Claude Code runs the model loop itself.

The agent works in a temporary folder that holds only the buggy module, so the answer key is out of reach.
Limits: the cases are small, the bugs were planted by hand, and each row is a single run.

## Use it from Claude Code (MCP)

TestPilot also runs as an MCP server, so Claude Code or Claude Desktop can call it as a tool:

```bash
pip install -e ".[mcp]"
claude mcp add testpilot -- testpilot-mcp
```

| MCP tool | What it does |
|---|---|
| `audit_tests(project_path, tests_dir)` | coverage + mutation score + surviving mutants for any suite (no LLM cost) |
| `generate_tests(project_path, source, target_coverage)` | runs the full agent and returns the QA report |

A project-scoped `.mcp.json` is included too.

## Demo target

`examples/shopping_cart/cart.py` is a small cart with a written spec (GST charged after the discount, a discount cap, positive quantities, re-adding a SKU increases its quantity) and **deliberately planted bugs**. The answer key sits in [`docs/planted_bugs.md`](docs/planted_bugs.md), outside the agent's sandbox, so you can score how many it finds.

## Project layout

```
testpilot/
  agent.py       # Claude tool-use loop: caching, compaction, budgets, stop conditions
  tools.py       # sandboxed toolbox + JSON tool schemas
  mutate.py      # AST mutation-testing engine
  report.py      # Markdown QA report + cache-aware cost estimate
  trace.py       # JSONL tracing
  claude_code.py # run through Claude Code on a Claude plan, no API key
  bench.py       # benchmark: planted bugs, clean controls, one-shot baseline
  cli.py         # `testpilot run` / `testpilot audit` / `testpilot bench`
  mcp_server.py  # MCP server for Claude Code / Claude Desktop
tests/           # 34 tests: sandbox, coverage, mutation engine, agent loop, CLI, MCP
examples/shopping_cart/   # demo target with planted bugs + a weak baseline suite
.github/workflows/ci.yml  # tests + audit smoke test on push; optional live agent run
```

## Roadmap

- **PR mode:** test only the functions changed in a diff and post the report as a PR comment
- Run mutants in parallel across CPU cores
- JS/TS support through a Jest adapter, and Stryker for mutation testing
- Benchmark on larger, real-world bugs, with several runs per case
