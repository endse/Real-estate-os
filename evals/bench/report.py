"""From the calls of one run to report.md and summary.json."""

import json
from collections.abc import Callable
from pathlib import Path

import numpy as np
from score import RUBRIC

RESAMPLES = 2000
JUDGED = {"male_slips_judge", "invented_facts"}
# Gates of the plan: label, metric, comparison, limit.
GATES = (
    ("Median reply <= 750 ms", "reply_p50_ms", "<=", 750.0),
    ("p95 reply <= 1800 ms", "reply_p95_ms", "<=", 1800.0),
    ("Median reply, clips ignored <= 750 ms", "reply_speech_p50_ms", "<=", 750.0),
    ("p95 reply, clips ignored <= 1800 ms", "reply_speech_p95_ms", "<=", 1800.0),
    ("Talks into < 10% of pauses", "pause_talk_in_rate", "<", 0.10),
    ("0 male slips (text check)", "male_slips_regex", "<=", 0.0),
    ("0 male slips (judge)", "male_slips_judge", "<=", 0.0),
    ("0 invented facts (judge)", "invented_facts", "<=", 0.0),
    ("Booking >= 90%", "booking_rate", ">=", 0.9),
)


def _turns(call: dict, key: str, lookup: bool | None = None) -> list[float]:
    return [
        t[key]
        for t in call["measures"]["turns"]
        if t[key] is not None and (lookup is None or t["lookup"] == lookup)
    ]


def _one(value: object) -> list[float]:
    return [] if value is None else [float(value)]


def _gateway(call: dict, name: str, stat: str) -> list[float]:
    return _one(((call["db"].get("gateway_metrics") or {}).get(name) or {}).get(stat))


def _judge(call: dict, key: str) -> list[float]:
    judge = call.get("judge")
    if not judge:
        return []
    value = judge[key]
    return [float(len(value) if isinstance(value, list) else value)]


def _median(values: list[float]) -> float:
    return float(np.median(values))


def _p95(values: list[float]) -> float:
    return float(np.percentile(values, 95))


def _mean(values: list[float]) -> float:
    return float(np.mean(values))


def _sum(values: list[float]) -> float:
    return float(np.sum(values))


# name -> (values of one call, how to combine the values of many calls)
METRICS: dict[str, tuple[Callable[[dict], list[float]], Callable[[list[float]], float]]] = {
    "reply_p50_ms": (lambda c: _turns(c, "reply_ms"), _median),
    "reply_p95_ms": (lambda c: _turns(c, "reply_ms"), _p95),
    "reply_speech_p50_ms": (lambda c: _turns(c, "reply_speech_ms"), _median),
    "reply_speech_p95_ms": (lambda c: _turns(c, "reply_speech_ms"), _p95),
    "reply_no_lookup_p50_ms": (lambda c: _turns(c, "reply_ms", False), _median),
    "reply_lookup_p50_ms": (lambda c: _turns(c, "reply_ms", True), _median),
    "reply_speech_lookup_p50_ms": (lambda c: _turns(c, "reply_speech_ms", True), _median),
    "lookup_dead_air_p50_ms": (lambda c: _turns(c, "dead_air_ms", True), _median),
    "lookup_dead_air_p95_ms": (lambda c: _turns(c, "dead_air_ms", True), _p95),
    "no_reply_rate": (lambda c: [float(t["no_reply"]) for t in c["measures"]["turns"]], _mean),
    "overlapped_rate": (lambda c: [float(t["overlapped"]) for t in c["measures"]["turns"]], _mean),
    "longest_dead_air_ms": (lambda c: _one(c["measures"]["longest_dead_air_ms"]), _mean),
    "pause_talk_in_rate": (
        lambda c: [float(p["talked_into"]) for p in c["measures"]["pauses"]],
        _mean,
    ),
    "pause_late_reply_rate": (
        lambda c: [float(p["late_reply"]) for p in c["measures"]["pauses"]],
        _mean,
    ),
    "interrupt_stop_p50_ms": (lambda c: c["measures"]["interrupt_stop_ms"], _median),
    "murmur_cut_off_rate": (
        lambda c: [float(m["cut_off"]) for m in c["measures"]["murmurs"] if m["tested"]],
        _mean,
    ),
    "tool_calls_per_call": (lambda c: [float(len(c["db"]["tools"]))], _mean),
    "errors_per_call": (lambda c: [float(len(c["db"]["errors"]))], _mean),
    # 0 or missing means that the turn detector did not run.
    "turns_ended_by_detector_per_call": (lambda c: _gateway(c, "turn_decide_ms", "count"), _mean),
    "detector_decides_p50_ms": (lambda c: _gateway(c, "turn_decide_ms", "p50"), _median),
    "model_after_decision_p50_ms": (lambda c: _gateway(c, "model_ms", "p50"), _median),
    "input_tokens_per_call": (lambda c: _one(c["db"]["input_tokens"]), _mean),
    "booking_rate": (lambda c: [float(c["db"]["booked"])] if c["booking"] else [], _mean),
    "goal_met_rate": (lambda c: _judge(c, "goal_met"), _mean),
    "male_slips_regex": (lambda c: [float(len(c["checks"]["male_slips"]))], _sum),
    "male_slips_judge": (lambda c: _judge(c, "male_slips"), _sum),
    "invented_facts": (lambda c: _judge(c, "invented_facts"), _sum),
    "language_switches": (lambda c: _judge(c, "language_switches"), _sum),
    "fillers_per_turn": (lambda c: _one(c["checks"]["fillers_per_turn"]), _mean),
    "opening_share": (lambda c: _one(c["checks"]["opening_share"]), _mean),
    "cliches_per_call": (lambda c: [float(len(c["checks"]["cliches"]))], _mean),
}


def statistic(calls: list[list[float]], combine: Callable[[list[float]], float]) -> float | None:
    pooled = [v for values in calls for v in values]
    return combine(pooled) if pooled else None


def bootstrap(
    before: dict[str, list[float]],
    after: dict[str, list[float]],
    combine: Callable[[list[float]], float],
    resamples: int = RESAMPLES,
    seed: int = 1,
) -> tuple[float, float] | None:
    """95% interval of after minus before, resampling calls.

    The keys are calls (scenario and repeat); the same keys are drawn for both arms.
    """
    keys = sorted(set(before) | set(after))
    rng = np.random.default_rng(seed)
    differences = []
    for _ in range(resamples):
        drawn = [keys[i] for i in rng.integers(0, len(keys), len(keys))] if keys else []
        b = statistic([before.get(k, []) for k in drawn], combine)
        a = statistic([after.get(k, []) for k in drawn], combine)
        if a is not None and b is not None:
            differences.append(a - b)
    if len(differences) < resamples / 2:
        return None
    low, high = np.percentile(differences, [2.5, 97.5])
    return float(low), float(high)


def passes(value: float | None, sign: str, limit: float) -> str:
    if value is None:
        return "n/a"
    good = {"<=": value <= limit, "<": value < limit, ">=": value >= limit}[sign]
    return "pass" if good else "FAIL"


def summarise(calls: list[dict], pairs: list[dict], arms: list[str]) -> dict:
    """`calls` are final attempts; failed ones are counted but not measured."""
    good = [c for c in calls if not c.get("failure")]
    first, second = arms[0], arms[-1]
    metrics = {}
    for name, (values, combine) in METRICS.items():
        per_arm = {
            arm: {f"{c['scenario']}#{c['repeat']}": values(c) for c in good if c["arm"] == arm}
            for arm in arms
        }
        row: dict = {
            arm: {
                "value": statistic(list(per_arm[arm].values()), combine),
                "n": sum(1 for v in per_arm[arm].values() if v),
            }
            for arm in arms
        }
        a, b = row[second]["value"], row[first]["value"]
        row["difference"] = None if a is None or b is None else a - b
        row["interval95"] = bootstrap(per_arm[first], per_arm[second], combine)
        metrics[name] = row
    wins = {arm: sum(p["winner"] == arm for p in pairs) for arm in arms}
    scores = {
        arm: {key: statistic([_one(p["scores"][arm][key]) for p in pairs], _mean) for key in RUBRIC}
        for arm in arms
    }
    unjudged = {a for a in arms if any(c["arm"] == a and not c.get("judge") for c in good)}
    gates = []
    for label, name, sign, limit in GATES:
        row = {"gate": label}
        for arm in arms:
            row[arm] = passes(metrics[name][arm]["value"], sign, limit)
            # A pass on some of the calls is no pass.
            if name in JUDGED and arm in unjudged and row[arm] != "FAIL":
                row[arm] = "incomplete"
        gates.append(row)
    return {
        "arms": arms,
        "calls": {arm: sum(c["arm"] == arm for c in calls) for arm in arms},
        "metrics": metrics,
        "pairwise": {
            "pairs": len(pairs),
            "wins": wins,
            "ties": sum(p["winner"] == "tie" for p in pairs),
            "scores": scores,
        },
        "gates": gates,
    }


def _number(value: float | None) -> str:
    if value is None:
        return "-"
    return f"{value:.0f}" if abs(value) >= 10 else f"{value:.2f}"


def markdown(summary: dict, run: dict) -> str:
    arms = summary["arms"]
    first, second = arms[0], arms[-1]
    lines = [
        "# Nira benchmark",
        "",
        "A synthetic caller (text to speech) and an LLM judge stand in for real phones and native",
        "listeners. No phone network is involved. Treat this as a comparison of versions, not as",
        "the M1 voice test in `evals/README.md`.",
        "",
    ]
    lines += [f"- {name}: `{info['revision']}`" for name, info in run.get("arms", {}).items()]
    settings = [info.get("env") or {} for info in run.get("arms", {}).values()]
    if len(settings) == 2:
        differ = sorted(
            k for k in {**settings[0], **settings[1]} if len({s.get(k) for s in settings}) > 1
        )
        shown = [f"{k} {settings[0].get(k, '-')} / {settings[1].get(k, '-')}" for k in differ]
        lines += ["", f"Settings that differ: {', '.join(shown) or 'none'}."]
    lines += [
        "",
        f"## Metrics (difference is {second} minus {first}; interval resamples calls)",
        "",
        f"| Metric | {first} (n) | {second} (n) | Difference | 95% interval |",
        "|---|---|---|---|---|",
    ]
    for name, row in summary["metrics"].items():
        cells = [f"{_number(row[a]['value'])} ({row[a]['n']})" for a in (first, second)]
        interval = row["interval95"]
        span = f"{_number(interval[0])} to {_number(interval[1])}" if interval else "-"
        lines.append(
            f"| {name} | {cells[0]} | {cells[1]} | {_number(row['difference'])} | {span} |"
        )
    pairwise = summary["pairwise"]
    lines += [
        "",
        f"## Blind pairwise judge ({pairwise['pairs']} pairs)",
        "",
        "Each pair is judged once; which arm is played first alternates.",
        "",
        ", ".join(f"{arm} wins {pairwise['wins'][arm]}" for arm in arms)
        + f", ties {pairwise['ties']}.",
        "",
        "| Score (1 to 5) | " + " | ".join(arms) + " |",
        "|---|" + "---|" * len(arms),
    ]
    for key in RUBRIC:
        cells = " | ".join(_number(pairwise["scores"][a][key]) for a in arms)
        lines.append(f"| {key} | {cells} |")
    lines += ["", "## Gates", "", "| Gate | " + " | ".join(arms) + " |", "|---|" + "---|" * 2]
    lines += [f"| {g['gate']} | " + " | ".join(g[a] for a in arms) + " |" for g in summary["gates"]]
    lines += ["", "## Infrastructure failures (each call is retried once)", ""]
    lines += [f"- {f}" for f in run.get("failures", [])] or ["None."]
    if missing := run.get("missing"):
        lines += ["", "## PARTIAL REPORT: not judged", ""]
        lines += [f"- {m}" for m in missing]
        lines += ["", "Run `run.py --score-only` on this folder again; answers so far are cached."]
    used = run.get("requests", {})
    lines += ["", "## Judge requests in the last scoring", ""]
    lines += [f"- {model}: {count}" for model, count in used.items()] or ["None (all cached)."]
    return "\n".join(lines) + "\n"


def write(folder: Path, calls: list[dict], pairs: list[dict], run: dict) -> dict:
    summary = summarise(calls, pairs, list(run["arms"]))
    summary["run"] = run
    (folder / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    (folder / "report.md").write_text(markdown(summary, run), encoding="utf-8")
    return summary
