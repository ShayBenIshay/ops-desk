"""Plain-text report for an eval run: a table, the reason for each failure, and a summary line."""

from __future__ import annotations

from decimal import Decimal

from opsdesk.evals.runner import CaseResult

_LABEL = {"pass": "PASS", "fail": "FAIL", "skipped": "skip", "aborted": "ABORT"}


def _cost(value: Decimal | None) -> str:
    return f"${value:.4f}" if value is not None else "-"


def _secs(ms: float | None) -> str:
    return f"{ms / 1000:.1f}s" if ms is not None else "-"


def render_report(
    results: list[CaseResult], modes: dict[str, str], show_answers: bool = False
) -> str:
    """``modes`` maps case id to "scripted" or "live" (shown in the table)."""

    # A scripted model's token counts are made up, so its cost is not shown or added up.
    def real_cost(r: CaseResult) -> Decimal | None:
        return r.cost_usd if modes.get(r.case_id) == "live" else None

    rows = [("case", "mode", "result", "cost", "time", "trace")]
    for r in results:
        rows.append(
            (
                r.case_id,
                modes.get(r.case_id, ""),
                _LABEL[r.outcome],
                _cost(real_cost(r)),
                _secs(r.latency_ms),
                r.trace_id or "",
            )
        )
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    lines = [
        "  ".join(cell.ljust(w) for cell, w in zip(row, widths, strict=True)).rstrip()
        for row in rows
    ]
    lines.insert(1, "  ".join("-" * w for w in widths))

    problems = []
    for r in results:
        for failure in r.failures:
            problems.append(f"  {r.case_id}: {failure}")
        if show_answers and r.outcome == "fail" and r.answer:
            problems.append(f"  {r.case_id} answered: {r.answer}")
        if r.outcome == "aborted" and r.note:
            problems.append(f"  {r.case_id}: {r.note}")
    if problems:
        lines += ["", "Details:", *problems]

    count = {o: sum(1 for r in results if r.outcome == o) for o in _LABEL}
    spent = sum((c for r in results if (c := real_cost(r)) is not None), Decimal(0))
    skipped = f"{count['skipped']} skipped" + (" (live: pass --live)" if count["skipped"] else "")
    lines += [
        "",
        f"{count['pass']} passed, {count['fail']} failed, {skipped}, "
        f"{count['aborted']} aborted | live cost {_cost(spent)}",
    ]
    return "\n".join(lines)


def succeeded(results: list[CaseResult]) -> bool:
    """No failures and nothing aborted (skipped live cases are fine: they were not asked for)."""
    return all(r.outcome in ("pass", "skipped") for r in results)
