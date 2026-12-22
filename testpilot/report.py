"""Turn a RunResult (or an audit) into a Markdown QA report."""
from __future__ import annotations

from .agent import RunResult

# USD per million tokens, only for the cost estimate. Override with --price-in / --price-out.
DEFAULT_PRICE_IN = 2.0     # Claude Sonnet 5.6, December 2026
DEFAULT_PRICE_OUT = 10.0
CACHE_READ_MULT = 0.05   # Sonnet 5.6 bills cached input at 5% of the base input price
CACHE_WRITE_MULT = 1.25  # writing to the cache costs ~25% more than base input


def estimate_cost(r: RunResult, price_in: float = DEFAULT_PRICE_IN, price_out: float = DEFAULT_PRICE_OUT) -> float:
    if r.cost_usd is not None:
        return r.cost_usd
    return (r.input_tokens * price_in
            + r.cache_read_tokens * price_in * CACHE_READ_MULT
            + r.cache_write_tokens * price_in * CACHE_WRITE_MULT
            + r.output_tokens * price_out) / 1e6


def _trend(values: list[float]) -> str:
    return " -> ".join(f"{v:.0f}%" for v in values) or "n/a"


def render_markdown(r: RunResult, source: str, model: str,
                    price_in: float = DEFAULT_PRICE_IN, price_out: float = DEFAULT_PRICE_OUT) -> str:
    cov, mut = r.coverage_history, r.mutation_history
    lines = [
        f"# TestPilot QA report: `{source}`",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Model | `{model}` |",
        f"| Outcome | {r.stop_reason}{f' ({r.error})' if r.error else ''} |",
        f"| Line + branch coverage | {cov[0]:.1f}% -> **{cov[-1]:.1f}%** |" if cov else "| Coverage | not measured |",
        f"| Mutation score | {mut[0]:.1f}% -> **{mut[-1]:.1f}%** |" if mut else "| Mutation score | not measured |",
        f"| Bugs found | **{len(r.bugs)}** |",
        f"| Turns / tool calls | {r.turns} / {r.tool_calls} |",
        f"| Tokens in / out / cache-read | {r.input_tokens:,} / {r.output_tokens:,} / {r.cache_read_tokens:,} |",
        f"| Est. cost | ${estimate_cost(r, price_in, price_out):.3f} |",
        f"| Wall time | {r.elapsed_s}s |",
        "",
        f"**Coverage trajectory:** {_trend(cov)}  ",
        f"**Mutation-score trajectory:** {_trend(mut)}",
        "",
        "## Bugs",
    ]
    if not r.bugs:
        lines.append("_No defects reported._")
    for b in r.bugs:
        lines += [
            f"### {b['id']} [{b['severity']}] {b['title']}",
            f"- **Where:** `{b['file']}` -> `{b['function']}`",
            f"- **Expected (spec):** {b['expected']}",
            f"- **Actual:** {b['actual']}",
            f"- **Proof:** `{b['evidence_test']}`",
            "",
        ]
    lines += ["## Agent summary", r.summary or "_Agent did not call finish._", ""]
    return "\n".join(lines)
