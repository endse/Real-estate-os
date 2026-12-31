import pytest
from report import _mean, _median, bootstrap, passes, summarise


def test_bootstrap_of_a_constant_shift_is_exact():
    before = {f"s#{i}": [1000.0 + 10 * i, 1100.0 + 10 * i] for i in range(10)}
    after = {key: [v - 300 for v in values] for key, values in before.items()}
    assert bootstrap(before, after, _median) == pytest.approx((-300, -300))


def test_bootstrap_resamples_calls_not_turns():
    """One call with many turns is one observation: it is drawn whole or not at all."""
    before = {"a": [0.0] * 100, "b": [0.0]}
    after = {"a": [1.0] * 100, "b": [0.0]}
    low, high = bootstrap(before, after, _mean)
    assert low == 0.0 and high == 1.0


def test_bootstrap_without_data():
    assert bootstrap({}, {}, _mean) is None
    assert bootstrap({"a": []}, {"a": []}, _mean) is None


def test_gates():
    assert passes(None, "<=", 1) == "n/a"
    assert passes(0.1, "<", 0.1) == "FAIL"
    assert passes(0.9, ">=", 0.9) == "pass"


def call(arm: str, reply: float, failure=None) -> dict:
    turn = {
        "reply_ms": reply,
        "reply_speech_ms": reply,
        "lookup": False,
        "dead_air_ms": reply,
        "no_reply": False,
        "overlapped": False,
    }
    return {
        "arm": arm,
        "scenario": "s",
        "repeat": 1,
        "booking": False,
        "failure": failure,
        "measures": {
            "turns": [turn],
            "pauses": [],
            "interrupt_stop_ms": [],
            "murmurs": [],
            "longest_dead_air_ms": reply,
        },
        "db": {"tools": [], "errors": [], "input_tokens": None, "booked": False},
        "checks": {
            "male_slips": [],
            "fillers_per_turn": None,
            "opening_share": None,
            "cliches": [],
        },
    }


def test_summary_leaves_failed_calls_out_of_the_metrics():
    calls = [call("before", 1200), call("after", 600), call("after", 9999, failure="x")]
    calls[2]["repeat"] = 2
    summary = summarise(calls, [], ["before", "after"])
    row = summary["metrics"]["reply_p50_ms"]
    assert (row["before"]["value"], row["after"]["value"], row["difference"]) == (1200, 600, -600)
    assert row["after"]["n"] == 1
    assert summary["calls"] == {"before": 1, "after": 2}
    gate = summary["gates"][0]
    assert (gate["before"], gate["after"]) == ("FAIL", "pass")


def test_a_judge_gate_needs_every_call_judged():
    judged = call("before", 500)
    judged["judge"] = {
        "male_slips": [],
        "invented_facts": [],
        "language_switches": [],
        "goal_met": True,
    }
    unjudged = call("after", 500)
    summary = summarise([judged, unjudged], [], ["before", "after"])
    gate = next(g for g in summary["gates"] if g["gate"].startswith("0 invented"))
    assert (gate["before"], gate["after"]) == ("pass", "incomplete")


def test_lookup_turns_report_the_dead_air():
    searched = call("before", 300)
    searched["measures"]["turns"][0].update(lookup=True, dead_air_ms=2400.0)
    summary = summarise([searched, call("after", 300)], [], ["before", "after"])
    assert summary["metrics"]["lookup_dead_air_p50_ms"]["before"]["value"] == 2400
    assert summary["metrics"]["lookup_dead_air_p95_ms"]["after"]["value"] is None
