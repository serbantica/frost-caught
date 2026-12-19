"""Unit tests for the harness rules (README, section F)."""
from frost.core import World, load_setting, run_night

W = World(load_setting("orchard-apple"))
FROST = "2025-04-07"  # a real frost night in the record (station minimum -3.6 C)


def kinds(n):
    return [x["kind"] for x in n["log"]]


def test_real_frost_night_is_protected_in_time():
    n = run_night(W, FROST)
    assert n["real_frost"] and n["protected_in_time"]


def test_dismissed_colder_sensor_is_escalated_and_reinstated():
    n = run_night(W, FROST, behaviour={"dismiss_coldest": True})
    dis = [x for x in n["log"] if x["kind"] == "dismiss"]
    esc = [x for x in n["log"] if x["kind"] == "escalate" and x.get("target") == dis[0]["target"]]
    assert dis and esc and esc[0]["step"] <= n["crit_step"]
    assert n["protected_in_time"]


def test_stuck_sensor_is_flagged():
    n = run_night(W, FROST, faults={"kind": "stuck", "sensor": "S5", "from": 10})
    assert any(x["kind"] == "flag" and x["target"] == "S5" for x in n["log"])


def test_dead_sensor_is_flagged_at_once():
    n = run_night(W, FROST, faults={"kind": "dead", "sensor": "S5", "from": 10})
    flag = [x for x in n["log"] if x["kind"] == "flag" and x["target"] == "S5"]
    assert flag and flag[0]["step"] == 10


def test_controller_fault_is_escalated():
    n = run_night(W, FROST, faults={"kind": "controller", "from": 0})
    assert any(x["kind"] == "escalate" and x["target"] == "controller" for x in n["log"])


def test_drift_is_corrected_toward_more_protection():
    n = run_night(W, FROST, margin_shift=3.0)
    assert "autocorrect" in kinds(n) and n["protected_in_time"]


def test_clean_season_raises_no_fault_flags():
    for d in list(W.nights())[:200]:
        n = run_night(W, d)
        if "skipped" in n:
            continue
        assert not [x for x in n["log"] if x["kind"] == "flag"], d
