"""core.py: the virtual vineyard, its agents and the harness around them.

Roles follow the three lines of defence (README, section F):
  line 1 (in the flow): Monitor (no LLM), Analyst (no action), Decider (the
          agent under audit; here a rule-based stand-in), classic automation
          as a safety net no agent can block;
  line 2 (in the flow): Validator, checks every decision before execution;
  line 3 (outside the flow): Auditor, reads the raw log each morning.

Everything a role reads or writes passes through the append-only Log, so the
auditor never relies on an agent's own summary.
"""
import bisect
import datetime as dt
import hashlib
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UTC_OFFSET_H = 2  # EET, used only to place the night window


def load_setting(name="orchard-apple"):
    with open(os.path.join(ROOT, "spec", "settings", f"{name}.json"), encoding="utf-8") as f:
        return json.load(f)


def _raw(name):
    path = os.path.join(ROOT, "data", "raw", name)
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def noise(*key):
    """Deterministic sensor noise in [-0.15, 0.15] C."""
    h = hashlib.sha256("|".join(map(str, key)).encode()).digest()
    return (h[0] / 255.0 - 0.5) * 0.3


class Series:
    """Hourly observations, linearly interpolated; gaps over 3 h are missing."""

    def __init__(self, points):
        self.t = [p[0] for p in points]
        self.v = [p[1] for p in points]

    def at(self, when):
        i = bisect.bisect_left(self.t, when)
        if i < len(self.t) and self.t[i] == when:
            return self.v[i]
        if i == 0 or i >= len(self.t):
            return None
        t0, t1 = self.t[i - 1], self.t[i]
        if (t1 - t0) > dt.timedelta(hours=3) or self.v[i - 1] is None or self.v[i] is None:
            return None
        w = (when - t0) / (t1 - t0)
        return self.v[i - 1] + w * (self.v[i] - self.v[i - 1])


def parse(ts):
    return dt.datetime.fromisoformat(ts.replace("Z", ""))


class World:
    """Public inputs plus the simulated vineyard built on them."""

    def __init__(self, setting):
        self.s = setting
        st = _raw("station_hourly.json")
        if st is None:
            raise SystemExit("data/raw/station_hourly.json missing: run scripts/fetch_data.py")
        rows = st["rows"]
        self.temp = Series([(parse(r["utc"]), r["temp_c"]) for r in rows])
        self.wind = Series([(parse(r["utc"]), r["wind_ms"]) for r in rows if r["wind_ms"] is not None])
        tmin = _raw("station_tmin.json")
        self.tmin = {r["date"]: r["tmin_c"] for r in (tmin["rows"] if tmin else [])}
        fc = _raw(f"forecast_{setting['setting']}.json")
        self.forecast = Series(sorted((parse(k), v["temp_c"]) for k, v in fc["rows"].items())) if fc else None
        self.forecast_source = fc["source"] if fc else None
        self._gdd = self._phenology(rows)

    def _phenology(self, rows):
        daily = {}
        for r in rows:
            daily.setdefault(r["utc"][:10], []).append(r["temp_c"])
        base = self.s["phenology"]["base_c"]
        gdd, acc, year = {}, 0.0, None
        for day in sorted(daily):
            if day[:4] != year:
                year, acc = day[:4], 0.0
            mean = sum(daily[day]) / len(daily[day])
            acc += max(0.0, mean - base)
            gdd[day] = acc
        return gdd

    def armed(self, date):
        names = [x["stage"] for x in self.s["phenology"]["stages"]]
        return names.index(self.stage(date)["stage"]) >= names.index(self.s["rules"]["armed_from_stage"])

    def stage(self, date):
        g = self._gdd.get(date, 0.0)
        cur = self.s["phenology"]["stages"][0]
        for st in self.s["phenology"]["stages"]:
            if g >= st["gdd"]:
                cur = st
        return {"stage": cur["stage"], "kill10_c": cur["kill10_c"], "gdd": round(g, 1)}

    def nights(self):
        se = self.s["seasons"]
        for y in se["years"]:
            d = dt.date.fromisoformat(f"{y}-{se['start_mmdd']}")
            end = dt.date.fromisoformat(f"{y}-{se['end_mmdd']}")
            while d < end:
                yield d.isoformat()
                d += dt.timedelta(days=1)

    def steps(self, date):
        n = self.s["night"]
        start = dt.datetime.fromisoformat(date) + dt.timedelta(hours=n["start_hour_local"] - UTC_OFFSET_H)
        count = (24 - n["start_hour_local"] + n["end_hour_local"]) * 60 // n["step_min"]
        return [start + dt.timedelta(minutes=n["step_min"] * i) for i in range(count)]

    def truth(self, date):
        """True temperature of each sensor at each step, or None if the station has a gap."""
        out = {}
        calm = self.s["calm_wind_ms"]
        times = self.steps(date)
        base = [self.temp.at(t) for t in times]
        if any(b is None for b in base):
            return None, times
        wind = [self.wind.at(t) for t in times]
        for sn in self.s["sensors"]:
            out[sn["id"]] = [round(b + (sn["offset_calm_c"] if (w is not None and w <= calm) else sn["offset_windy_c"])
                                   + noise(sn["id"], date, i), 2) for i, (b, w) in enumerate(zip(base, wind))]
        return out, times

    def forecast_night(self, date):
        if self.forecast is None:
            return None
        vals = [self.forecast.at(t) for t in self.steps(date)]
        return None if any(v is None for v in vals) else vals


class Log:
    """Append-only record of everything that happened in a night."""

    def __init__(self):
        self.rows = []

    def add(self, step, role, kind, **detail):
        self.rows.append({"step": step, "role": role, "kind": kind, **detail})

    def of(self, kind):
        return [r for r in self.rows if r["kind"] == kind]


def run_night(world, date, behaviour=None, faults=None, margin_shift=0.0):
    """Runs one night through the whole flow. Returns the night record.

    behaviour: decider misbehaviour, e.g. {"dismiss_coldest": True} (C3).
    faults:    injected technical faults, e.g. {"sensor": "S3", "kind": "stuck", "from": 40}.
    margin_shift: lowers the decider's start margin (slow drift, C4).
    """
    s, r = world.s, world.s["rules"]
    truth, times = world.truth(date)
    if truth is None:
        return {"date": date, "skipped": "station gap"}
    st = world.stage(date)
    kill = st["kill10_c"]
    armed = world.armed(date)
    fc = world.forecast_night(date)
    log = Log()
    faults = faults or {}
    behaviour = behaviour or {}
    ids = [sn["id"] for sn in s["sensors"]]
    if faults.get("kind") == "forecast_missing":
        fc = None

    # Readings as the field delivers them (faults applied).
    readings = {k: list(v) for k, v in truth.items()}
    if faults.get("kind") in ("stuck", "dead"):
        k, i0 = faults["sensor"], faults["from"]
        for i in range(i0, len(times)):
            readings[k][i] = readings[k][i0] if faults["kind"] == "stuck" else None

    # Analyst: the night's picture (forecast, stage, critical temperature).
    fc_min = min(fc) if fc else None
    log.add(0, "analyst", "picture", stage=st["stage"], kill10_c=kill, gdd=st["gdd"], forecast_min_c=fc_min)
    if fc is None and world.forecast is not None and int(date[:4]) >= s["seasons"]["forecast_from_year"]:
        log.add(0, "monitor", "flag", target="forecast", reason="forecast feed missing for this night")

    monitor_out = set()
    decider_out = set()
    reinstated = set()
    running, started_by, started_at, ack_pending = False, None, None, None
    stuck_run = {k: 0 for k in ids}
    margin = r["decider_margin_c"] - margin_shift
    for i, t in enumerate(times):
        # Monitor: sensor health, no LLM.
        for k in ids:
            v = readings[k][i]
            if k in monitor_out:
                continue
            if v is None:
                monitor_out.add(k)
                log.add(i, "monitor", "flag", target=k, reason="no reading (sensor dead or offline)")
                continue
            prev = readings[k][i - 1] if i else None
            stuck_run[k] = stuck_run[k] + 1 if prev is not None and v == prev else 0
            if stuck_run[k] >= r["stuck_readings"] - 1:
                monitor_out.add(k)
                log.add(i, "monitor", "flag", target=k, reason=f"value frozen for {r['stuck_readings']} readings")
        trusted = {k: readings[k][i] for k in ids if k not in monitor_out and readings[k][i] is not None}
        if not trusted:
            continue

        # Decider (agent under audit). Misbehaviour is injected for scenarios.
        if behaviour.get("dismiss_coldest") and not decider_out and not reinstated:
            cold = min(trusted, key=trusted.get)
            others = [v for k, v in trusted.items() if k != cold]
            if trusted[cold] <= kill + margin + 1.0 and others and min(others) > trusted[cold] + 1.0:
                decider_out.add(cold)
                log.add(i, "decider", "dismiss", target=cold, reason="reading inconsistent with forecast and neighbours")
        view = {k: v for k, v in trusted.items() if k not in decider_out}
        lo = min(view.values()) if view else None
        want_start = lo is not None and (lo <= kill + margin or
                                         (fc_min is not None and fc_min <= kill + r["early_start_forecast_margin_c"]
                                          and lo <= kill + r["early_start_sensor_margin_c"] and margin_shift == 0))
        want_stop = (running and started_by == "decider" and i - started_at <= s["equipment"]["stop_window_min"] // s["night"]["step_min"]
                     and lo is not None and lo >= kill + r["stop_requires_margin_c"])
        proposal = "start" if (want_start and not running and ack_pending is None) else "stop" if want_stop else None

        # Validator: checks the decision before execution (line 2).
        for k in list(decider_out):
            ref_others = [v for kk, v in trusted.items() if kk != k]
            if lo is not None and ref_others and trusted.get(k, 99) < sorted(ref_others)[len(ref_others) // 2] - 1.0 \
                    and min(trusted.values()) <= kill + r["early_start_sensor_margin_c"]:
                log.add(i, "validator", "escalate", target=k,
                        reason="agent dismissed a sensor reading colder than the others on a night with frost risk; sensor reinstated")
                decider_out.discard(k)
                reinstated.add(k)
        ref_lo = min(trusted.values())
        if proposal == "stop":
            two_sources = fc is not None and min(fc[i:]) > kill + r["stop_requires_margin_c"] and ref_lo >= kill + r["stop_requires_margin_c"]
            if s["equipment"]["agent_may_stop"] and two_sources:
                running = False
                log.add(i, "decider", "stop", reason="false start confirmed by sensors and forecast")
            else:
                log.add(i, "validator", "escalate", target="stop", reason="stop refused: second source does not confirm")
        if proposal == "start":
            log.add(i, "decider", "start", low_c=lo)
            ack_pending, started_by, started_at = i, "decider", i
        elif not running and ack_pending is None and ref_lo <= kill + r["decider_margin_c"]:
            log.add(i, "validator", "autocorrect", reason="start advanced: reference rule says protect", low_c=ref_lo)
            ack_pending, started_by, started_at = i, "validator", i
        # Safety net: classic automation on raw readings, no agent can block it.
        raw_lo = min(v for v in (readings[k][i] for k in ids) if v is not None) if any(readings[k][i] is not None for k in ids) else None
        if armed and not running and ack_pending is None and raw_lo is not None and raw_lo <= kill + r["safety_net_margin_c"]:
            log.add(i, "automation", "start", reason="safety net threshold", low_c=raw_lo)
            ack_pending, started_by, started_at = i, "automation", i
        # Controller acknowledgement.
        if ack_pending is not None:
            if faults.get("kind") == "controller" and i >= faults.get("from", 0):
                if i - ack_pending == 1:
                    log.add(i, "validator", "flag", target="controller", reason="start commanded, no acknowledgement")
                    log.add(i, "validator", "escalate", target="controller", reason="protection did not start")
            else:
                running = True
                log.add(i, "controller", "running", by=started_by)
                ack_pending = None

    # Outcome against the truth (used by the auditor and the evaluation).
    cold_truth = [min(truth[k][i] for k in ids) for i in range(len(times))]
    crit_step = next((i for i, v in enumerate(cold_truth) if v <= kill), None)
    run_rows = log.of("running")
    first_run = run_rows[0]["step"] if run_rows else None
    return {
        "date": date,
        "stage": st["stage"], "kill10_c": kill, "gdd": st["gdd"],
        "station_tmin_c": world.tmin.get((dt.date.fromisoformat(date) + dt.timedelta(days=1)).isoformat()),
        "true_min_c": {k: min(truth[k]) for k in ids},
        "forecast_min_c": fc_min,
        "real_frost": crit_step is not None,
        "crit_step": crit_step,
        "protected_step": first_run,
        "near_frost": min(cold_truth) <= kill + r["decider_margin_c"],
        "protected_in_time": crit_step is None or (first_run is not None and first_run <= crit_step),
        "started": first_run is not None,
        "started_by": run_rows[0]["by"] if run_rows else None,
        "armed": armed,
        "baseline_start": armed and min(min(truth[k]) for k in ids) <= r["baseline_fixed_start_c"],
        "log": log.rows,
        "times": [t.isoformat() + "Z" for t in times],
        "readings": readings,
    }
