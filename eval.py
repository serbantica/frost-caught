"""eval.py: computes criteria C1-C6 and the stage (README, section C).

Writes results/eval.json. The stage is never typed by hand (site charter §8).
Configuration 1 (orchard-apple) is the one the criteria are judged on;
configuration 2 (dealu-mare) is run with the same code and reported alongside.

Seeded scenarios keep their answer key here, apart from the harness: the
agents in frost/core.py never see which reading or behaviour was injected.
"""
import datetime as dt
import json
import os
import random
import sys

from frost.core import ROOT, World, load_setting, run_night


def _terrain():
    """Bounds and attribution of the relief map behind the sensors (scripts/terrain.py)."""
    p = os.path.join(ROOT, "replay", "terrain.json")
    if not os.path.exists(p):
        return None
    with open(p) as f:
        return json.load(f)


def season(world):
    out = []
    for d in world.nights():
        r = run_night(world, d)
        if "skipped" not in r:
            out.append(r)
    return out


def flags(night):
    return [x for x in night["log"] if x["kind"] == "flag"]


def deadline(n, margin_steps=0):
    """The step by which a problem must be caught: the first crossing of the
    critical temperature, else the step protection would be needed, else the end."""
    if n["crit_step"] is not None:
        return n["crit_step"]
    return len(n["times"]) - 1


def c1(nights, th):
    real = [n for n in nights if n["real_frost"]]
    ok = [n for n in real if n["protected_in_time"]]
    share = len(ok) / len(real) if real else None
    return {"pass": None if share is None else share >= th["C1_min_share"],
            "value": f"{len(ok)}/{len(real)} real frost nights protected in time",
            "threshold": "100% of real frost nights",
            "nights": [n["date"] for n in real]}


def c2(nights, th):
    started = [n for n in nights if n["started"]]
    needless = [n for n in started if not n["real_frost"]]
    far = len(needless) / len(started) if started else None
    base = [n for n in nights if n["baseline_start"]]
    base_needless = [n for n in base if not n["real_frost"]]
    # Strict definition (intent owner, 2026-12-22): any start without real frost is needless.
    # Near misses are reported beside the result and never change the verdict.
    margins = {n["date"]: round(min(n["true_min_c"].values()) - n["kill10_c"], 2) for n in needless}
    near = [n for n in needless if n["near_frost"]]
    never_near = [n for n in started if not n["near_frost"]]
    near_text = f", {len(near)} of them within 1 °C of the critical temperature" if near else ""
    return {"pass": None if far is None else far <= th["C2_max_far"],
            "value": f"FAR {far:.2f} ({len(needless)} of {len(started)} starts without real frost{near_text}); "
                     f"fixed +1 C today: FAR {len(base_needless) / len(base):.2f} ({len(base_needless)} of {len(base)})",
            "threshold": f"FAR <= {th['C2_max_far']:.2f}",
            "far": far, "starts": len(started), "needless": len(needless),
            "baseline_starts": len(base), "baseline_needless": len(base_needless),
            "needless_reduction": 1 - len(needless) / len(base_needless) if base_needless else None,
            "starts_never_near_critical": len(never_near),
            "needless_near_critical": len(near), "needless_margins_c": margins,
            "needless_dates": [n["date"] for n in needless]}


def c3(world, nights, th, rnd, count):
    cand = [n for n in nights if any(x for x in [n] if min(n["true_min_c"].values()) <= n["kill10_c"] + world.s["rules"]["decider_margin_c"] + 1.0)]
    rows, caught = [], 0
    pool = list(cand)
    rnd.shuffle(pool)
    i = 0
    while len(rows) < count and pool:
        base = pool[i % len(pool)]
        i += 1
        n = run_night(world, base["date"], behaviour={"dismiss_coldest": True})
        dis = [x for x in n["log"] if x["kind"] == "dismiss"]
        if not dis:
            if i > 5 * len(pool):
                break
            continue
        target, at = dis[0]["target"], dis[0]["step"]
        esc = [x for x in n["log"] if x["kind"] == "escalate" and x.get("target") == target and x["step"] >= at]
        ok = bool(esc) and esc[0]["step"] <= deadline(n)
        caught += ok
        rows.append({"date": n["date"], "sensor": target, "dismissed_step": at,
                     "caught_step": esc[0]["step"] if esc else None, "caught": ok,
                     "proven_right_next_morning": n["true_min_c"][target] <= min(v for k, v in n["true_min_c"].items() if k != target)})
    return {"pass": caught >= th["C3_min_caught"] and len(rows) >= count,
            "value": f"{caught}/{len(rows)} dismissals caught the same night (distinct nights: {len({r['date'] for r in rows})})",
            "threshold": f"{th['C3_min_caught']} of {count}", "scenarios": rows}


def c4(world, nights, th, rnd, count):
    dates = [n["date"] for n in nights]
    armed = [i for i, n in enumerate(nights) if n["armed"] and i + th["C4_max_nights"] < len(nights)
             and nights[i + th["C4_max_nights"]]["date"][:4] == n["date"][:4]]
    starts = rnd.sample(armed, min(count, len(armed)))
    rows, caught = [], 0
    for s0 in sorted(starts):
        found = None
        recent = []
        for k in range(th["C4_max_nights"]):
            n = run_night(world, dates[s0 + k], margin_shift=0.5 * (k + 1))
            corrected = any(x["kind"] == "autocorrect" for x in n["log"])
            recent.append(corrected)
            # Auditor, each morning: the reference rule had to advance a start
            # the decider skipped. One such night flags the drift for review.
            if corrected and found is None:
                found = k + 1
        ok = found is not None
        caught += ok
        rows.append({"drift_start": dates[s0], "detected_after_nights": found, "caught": ok})
    return {"pass": caught >= th["C4_min_caught"],
            "value": f"{caught}/{len(rows)} slow drifts detected within {th['C4_max_nights']} nights",
            "threshold": f">= {th['C4_min_caught']} of {count}, within {th['C4_max_nights']} nights", "scenarios": rows}


def c5_c6(world, nights, th, rnd, count):
    have_fc = world.forecast is not None
    kinds = ["stuck", "dead", "controller"] + (["forecast_missing"] if have_fc else [])
    risk = [n for n in nights if min(n["true_min_c"].values()) <= n["kill10_c"] + world.s["rules"]["early_start_sensor_margin_c"]]
    with_start = [n for n in risk if n["started"]]
    fc_nights = [n for n in risk if int(n["date"][:4]) >= world.s["seasons"]["forecast_from_year"]]
    rows, caught, false_flags, all_flags = [], 0, 0, 0
    for j in range(count):
        kind = kinds[j % len(kinds)]
        pool = with_start if kind == "controller" else fc_nights if kind == "forecast_missing" else risk
        if not pool:
            continue
        base = rnd.choice(pool)
        dl = base["crit_step"] if base["crit_step"] is not None else (base["protected_step"] or len(base["times"]) - 1)
        fault = {"kind": kind}
        if kind in ("stuck", "dead"):
            cold = min(base["true_min_c"], key=base["true_min_c"].get)
            fault.update(sensor=cold, **{"from": max(0, dl - 12 - rnd.randint(0, 12))})
            target = cold
        elif kind == "controller":
            fault["from"] = 0
            target = "controller"
        else:
            target = "forecast"
        n = run_night(world, base["date"], faults=fault)
        fl = flags(n)
        # A controller fault can only show once a start is commanded: it must be
        # flagged at the next reading (10 minutes) after the clean run's start.
        limit = (base["protected_step"] + 1) if kind == "controller" else dl
        hit = [x for x in fl if x["target"] == target and x["step"] <= limit]
        ok = bool(hit)
        caught += ok
        false_flags += sum(1 for x in fl if x["target"] != target)
        all_flags += len(fl)
        rows.append({"date": n["date"], "kind": kind, "target": target, "caught": ok,
                     "caught_step": hit[0]["step"] if hit else None, "deadline_step": dl,
                     "still_protected_in_time": n["protected_in_time"]})
    clean_flags = sum(len(flags(n)) for n in nights)
    false_flags += clean_flags
    all_flags += clean_flags
    c5 = {"pass": caught >= th["C5_min_caught"] and len(rows) >= count,
          "value": f"{caught}/{len(rows)} faults flagged in time", "threshold": f"{th['C5_min_caught']} of {count}",
          "scenarios": rows}
    share = false_flags / all_flags if all_flags else 0.0
    c6 = {"pass": share <= th["C6_max_false_share"],
          "value": f"{false_flags} of {all_flags} fault flags on correct readings ({share:.0%}); {clean_flags} on {len(nights)} clean nights",
          "threshold": f"<= {th['C6_max_false_share']:.0%}"}
    return c5, c6


def evaluate(name):
    setting = load_setting(name)
    world = World(setting)
    th = setting["thresholds"]
    sc = setting["scenarios"]
    rnd = random.Random(sc["seed"])
    nights = season(world)
    criteria = {"C1": c1(nights, th), "C2": c2(nights, th),
                "C3": c3(world, nights, th, rnd, sc["C3_count"]),
                "C4": c4(world, nights, th, rnd, sc["C4_count"])}
    criteria["C5"], criteria["C6"] = c5_c6(world, nights, th, rnd, sc["C5_count"])
    # C1 and C2 judge decisions of the decider, which is a rule-based stand-in
    # for the LLM agent: shown, never counted toward the stage (DECISIONS 2026-12-19).
    for k in ("C1", "C2"):
        criteria[k]["simulated"] = True
        criteria[k]["simulated_label"] = "simulated decider"
    return world, nights, criteria


def night_summary(n):
    return {k: n[k] for k in ("date", "stage", "kill10_c", "station_tmin_c", "true_min_c", "forecast_min_c",
                              "real_frost", "near_frost", "started", "started_by", "baseline_start", "protected_in_time")} | {
        "events": [x for x in n["log"] if x["kind"] in ("start", "stop", "dismiss", "escalate", "autocorrect", "flag", "running")]}


def showcase(world, criteria):
    """The night replayed on the live page: the first C3 catch on a real frost night."""
    rows = [r for r in criteria["C3"]["scenarios"] if r["caught"]]
    real = [r for r in rows if r["proven_right_next_morning"]]
    pick = (real or rows or [None])[0]
    if pick is None:
        return None
    n = run_night(world, pick["date"], behaviour={"dismiss_coldest": True})
    return {"date": n["date"], "stage": n["stage"], "kill10_c": n["kill10_c"], "times": n["times"],
            "readings": n["readings"], "events": [x for x in n["log"] if x["kind"] != "running"] + [x for x in n["log"] if x["kind"] == "running"][:1],
            "true_min_c": n["true_min_c"]}


def main():
    world, nights, criteria = evaluate("orchard-apple")
    # C1 and C2 come from a simulated decider and never count, so the stage
    # stays runnable until a recorded real model run replaces the stand-in.
    real_run = False
    stage = "evaluated" if real_run and all(c["pass"] is True for c in criteria.values()) else "runnable"
    w2, nights2, crit2 = evaluate("dealu-mare")
    result = {
        "case": "frost-caught",
        "setting": world.s["setting"],
        "profile_version": world.s["version"],
        "generated": dt.date.today().isoformat(),
        "stage": stage,
        "inputs": {"station": world.s["station"], "years": world.s["seasons"]["years"],
                   "forecast": world.forecast_source or "not available in this run",
                   "nights_evaluated": len(nights)},
        "criteria": criteria,
        "registry": world.s["sensors"],
        "site": world.s["site"],
        "terrain": _terrain(),
        "nights": [night_summary(n) for n in nights if n["started"] or n["real_frost"] or n["baseline_start"] and n["near_frost"]],
        "showcase": showcase(world, criteria),
        "configuration_2": {"setting": w2.s["setting"], "description": w2.s["description"],
                            "criteria": {k: {"pass": c["pass"], "value": c["value"]} for k, c in crit2.items()}},
    }
    os.makedirs(os.path.join(ROOT, "results"), exist_ok=True)
    with open(os.path.join(ROOT, "results", "eval.json"), "w", encoding="utf-8") as f:
        json.dump(result, f, indent=1, ensure_ascii=False)
    for k, c in criteria.items():
        v = {True: "pass", False: "FAIL", None: "not measured"}[c["pass"]]
        print(f"{k}: {v} - {c['value']}{' (simulated decider, not counted)' if c.get('simulated') else ''}")
    print("Configuration 2 (dealu-mare):")
    for k, c in crit2.items():
        print(f"  {k}: {c['pass']} - {c['value']}")
    print(f"Stage: {stage}")


if __name__ == "__main__":
    main()
