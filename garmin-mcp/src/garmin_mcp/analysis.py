"""Pure training analysis: no network, no Garmin client, easy to test.

Thresholds are common coaching heuristics, not medical criteria. Every finding
carries its evidence so the reader can judge it.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from statistics import mean, median, pstdev, stdev
from typing import Any

Row = dict[str, Any]


def _num(value: Any, digits: int = 1) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return round(value, digits)


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def clock(seconds: float | None) -> str | None:
    if not seconds or seconds < 0:
        return None
    s = round(seconds)
    h, m, s = s // 3600, s % 3600 // 60, s % 60
    return f"{h}:{m:02}:{s:02}" if h else f"{m}:{s:02}"


def pace(speed_mps: float | None, sport: str) -> str | None:
    if not speed_mps or speed_mps <= 0:
        return None
    if sport == "swimming":
        return f"{clock(100 / speed_mps)} /100m"
    if sport in ("running", "walking"):
        return f"{clock(1000 / speed_mps)} /km"
    return f"{speed_mps * 3.6:.1f} km/h"


def sport_of(type_key: str) -> str:
    key = type_key.lower()
    if "strength" in key:
        return "strength"
    if "swim" in key:
        return "swimming"
    if "running" in key or key.endswith("_run"):
        return "running"
    if "cycling" in key or "biking" in key or "ride" in key or key == "bmx":
        return "cycling"
    if "walking" in key or "hiking" in key:
        return "walking"
    return key or "other"


# --- normalizing Garmin payloads -------------------------------------------


def norm_activity(a: Row) -> Row:
    type_key = _dict(a.get("activityType")).get("typeKey") or ""
    sport = sport_of(type_key)
    speed = a.get("averageSpeed")
    zones = [a.get(f"hrTimeInZone_{n}") for n in range(1, 6)]
    return {
        "id": a.get("activityId"),
        "date": (a.get("startTimeLocal") or "")[:10],
        "name": a.get("activityName"),
        "type": type_key,
        "sport": sport,
        "duration_min": _num((a.get("duration") or 0) / 60),
        "distance_km": _num((a.get("distance") or 0) / 1000, 2),
        "pace_or_speed": pace(speed, sport),
        "speed_mps": speed,
        "avg_hr": _num(a.get("averageHR"), 0),
        "max_hr": _num(a.get("maxHR"), 0),
        "load": _num(a.get("activityTrainingLoad"), 0),
        "aerobic_te": _num(a.get("aerobicTrainingEffect")),
        "anaerobic_te": _num(a.get("anaerobicTrainingEffect")),
        "benefit": a.get("trainingEffectLabel"),
        "elevation_gain_m": _num(a.get("elevationGain"), 0),
        "avg_power_w": _num(a.get("avgPower"), 0),
        "norm_power_w": _num(a.get("normPower"), 0),
        "cadence_spm": _num(a.get("averageRunningCadenceInStepsPerMinute"), 0),
        "zone_s": [z or 0 for z in zones] if any(z is not None for z in zones) else None,
    }


def public(activity: Row) -> Row:
    """Drop empty and internal fields before showing an activity to the model."""
    hidden = {"speed_mps", "zone_s"}
    return {k: v for k, v in activity.items() if k not in hidden and v not in (None, "", 0)}


def norm_day(day: str, summary: Row, sleep: Row) -> Row:
    dto = _dict(sleep.get("dailySleepDTO"))
    score = _dict(_dict(dto.get("sleepScores")).get("overall")).get("value")
    start = dto.get("sleepStartTimestampLocal")
    bedtime = datetime.fromtimestamp(start / 1000, timezone.utc) if start else None
    slept = dto.get("sleepTimeSeconds")

    def share(key: str) -> float | None:
        return round(100 * (dto.get(key) or 0) / slept) if slept else None

    return {
        "date": day,
        "sleep_h": _num(slept / 3600, 2) if slept else None,
        "sleep_score": score,
        "deep_pct": share("deepSleepSeconds"),
        "rem_pct": share("remSleepSeconds"),
        "bedtime": bedtime.strftime("%H:%M") if bedtime else None,
        "hrv_ms": _num(sleep.get("avgOvernightHrv") or dto.get("avgSleepHRV"), 0),
        "resting_hr": summary.get("restingHeartRate") or sleep.get("restingHeartRate"),
        "stress": summary.get("averageStressLevel")
        if (summary.get("averageStressLevel") or -1) >= 0
        else None,
        "body_battery_high": summary.get("bodyBatteryHighestValue"),
        "body_battery_low": summary.get("bodyBatteryLowestValue"),
        "steps": summary.get("totalSteps"),
    }


def norm_readiness(raw: Any) -> Row | None:
    snaps = raw if isinstance(raw, list) else [raw]
    snaps = [s for s in snaps if isinstance(s, dict) and s.get("score") is not None]
    if not snaps:
        return None
    s = max(snaps, key=lambda x: x.get("timestamp") or "")
    done = s.get("recoveryTimeChangePhrase") == "REACHED_ZERO"
    minutes = 0 if done else s.get("recoveryTime")
    factors = ("sleepScore", "recoveryTime", "acwr", "hrv", "stressHistory", "sleepHistory")
    return {
        "score": s["score"],
        "level": s.get("level"),
        "feedback": s.get("feedbackShort"),
        "as_of": s.get("timestampLocal"),
        "recovery_time_h": _num(minutes / 60) if minutes is not None else None,
        "factors": {
            f: s[f"{f}FactorFeedback"] for f in factors if s.get(f"{f}FactorFeedback")
        },
    }


def norm_status(raw: Any) -> Row:
    raw = _dict(raw)

    def per_device(section: str, mapping: str) -> Row:
        entries = [
            v for v in _dict(_dict(raw.get(section)).get(mapping)).values() if isinstance(v, dict)
        ]
        # Watches and bike computers report separately; trust the primary one.
        return max(
            entries,
            key=lambda v: (v.get("primaryTrainingDevice") is True, v.get("calendarDate") or ""),
            default={},
        )

    status = per_device("mostRecentTrainingStatus", "latestTrainingStatusData")
    focus = per_device("mostRecentTrainingLoadBalance", "metricsTrainingLoadBalanceDTOMap")
    acute = _dict(status.get("acuteTrainingLoadDTO"))
    vo2 = _dict(raw.get("mostRecentVO2Max"))

    def vo2max(kind: str) -> float | None:
        d = _dict(vo2.get(kind))
        return d.get("vo2MaxPreciseValue") or d.get("vo2MaxValue")

    return {
        "training_status": status.get("trainingStatusFeedbackPhrase"),
        "as_of": status.get("calendarDate"),
        "acute_load": acute.get("dailyTrainingLoadAcute"),
        "chronic_load": acute.get("dailyTrainingLoadChronic"),
        "load_ratio": acute.get("dailyAcuteChronicWorkloadRatio"),
        "load_ratio_status": acute.get("acwrStatus"),
        "load_focus": focus.get("trainingBalanceFeedbackPhrase"),
        "vo2max_running": vo2max("generic"),
        "vo2max_cycling": vo2max("cycling"),
    }


# --- trends -----------------------------------------------------------------


def versus_baseline(days: list[Row], key: str) -> Row | None:
    """Last 7 days against the days before them. None when data is too thin."""
    recent = [d[key] for d in days[-7:] if d.get(key) is not None]
    base = [d[key] for d in days[:-7] if d.get(key) is not None]
    if len(recent) < 4 or len(base) < 10:
        return None
    return {
        "last_7d_avg": round(mean(recent), 1),
        "baseline_avg": round(mean(base), 1),
        "baseline_sd": round(stdev(base), 1),
        "change": round(mean(recent) - mean(base), 1),
        "nights_or_days": [len(recent), len(base)],
    }


def bedtime_spread_min(days: list[Row]) -> float | None:
    """Standard deviation of bedtime, measured from noon so midnight is not a jump."""
    mins = []
    for d in days:
        if d.get("bedtime"):
            h, m = map(int, d["bedtime"].split(":"))
            mins.append((h * 60 + m - 720) % 1440)
    return round(pstdev(mins)) if len(mins) >= 7 else None


def training_load(activities: list[Row], today: date, weeks: int) -> Row:
    """Rolling 7-day windows ending today, so the latest one is never partial."""
    total = sum(a["duration_min"] or 0 for a in activities)
    covered = sum(a["duration_min"] or 0 for a in activities if a["load"] is not None)
    basis = "load" if total and covered / total >= 0.8 else "duration_min"

    def ago(a: Row) -> int:
        return (today - date.fromisoformat(a["date"])).days

    dated = [(ago(a), a) for a in activities if a["date"]]
    windows = []
    for w in range(weeks):
        acts = [a for n, a in dated if w * 7 <= n < (w + 1) * 7]
        sports: dict[str, Row] = {}
        for a in acts:
            s = sports.setdefault(a["sport"], {"sessions": 0, "hours": 0.0, "km": 0.0})
            s["sessions"] += 1
            s["hours"] = round(s["hours"] + (a["duration_min"] or 0) / 60, 2)
            s["km"] = round(s["km"] + (a["distance_km"] or 0), 1)
        windows.append(
            {
                "from": (today - timedelta(days=w * 7 + 6)).isoformat(),
                "to": (today - timedelta(days=w * 7)).isoformat(),
                "sessions": len(acts),
                "hours": round(sum(a["duration_min"] or 0 for a in acts) / 60, 1),
                "garmin_load": round(sum(a["load"] or 0 for a in acts)),
                "by_sport": sports,
            }
        )

    daily = [0.0] * 28
    for n, a in dated:
        if 0 <= n < 28:
            daily[n] += a[basis] or 0
    acute, chronic = sum(daily[:7]), sum(daily) / 4
    # Without training in the oldest week, "chronic" is just missing history.
    has_history = any(21 <= n < 28 for n, _ in dated)
    spread = pstdev(daily[:7])

    zones = [0.0] * 5
    for n, a in dated:
        if 0 <= n < 28 and a["zone_s"]:
            zones = [z + s for z, s in zip(zones, a["zone_s"])]
    in_zones = sum(zones)
    return {
        "basis": basis,
        "acute_7d": round(acute),
        "chronic_weekly_avg_28d": round(chronic),
        "acute_chronic_ratio": round(acute / chronic, 2) if chronic and has_history else None,
        "monotony_7d": round(mean(daily[:7]) / spread, 2) if spread else None,
        "rest_days_7d": sum(1 for x in daily[:7] if x == 0),
        "hr_zone_pct_28d": {f"z{i + 1}": round(100 * z / in_zones) for i, z in enumerate(zones)}
        if in_zones
        else None,
        "hr_zone_hours_28d": round(in_zones / 3600, 1),
        "weeks": windows,
    }


def efficiency(activities: list[Row], today: date, sport: str, window: int = 28) -> Row | None:
    """Output per heartbeat, this window versus the previous one.

    Compares only similar sessions (20+ min, fairly flat runs, near the usual
    heart rate); otherwise a change in training mix looks like fitness.
    """
    usable = []
    for a in activities:
        if a["sport"] != sport or not a["avg_hr"] or (a["duration_min"] or 0) < 20:
            continue
        if sport == "running":
            km = a["distance_km"] or 0
            if not a["speed_mps"] or not km or (a["elevation_gain_m"] or 0) / km > 15:
                continue
            value = a["speed_mps"] * 60 / a["avg_hr"]
        else:
            power = a["norm_power_w"] or a["avg_power_w"]
            if not power:
                continue
            value = power / a["avg_hr"]
        usable.append(((today - date.fromisoformat(a["date"])).days, a["avg_hr"], value))
    if not usable:
        return None
    usual_hr = median(hr for _, hr, _ in usable)
    usable = [(n, v) for n, hr, v in usable if abs(hr - usual_hr) <= 8]
    now = [v for n, v in usable if 0 <= n < window]
    before = [v for n, v in usable if window <= n < 2 * window]
    if len(now) < 3 or len(before) < 3:
        return None
    return {
        "metric": "metres per heartbeat" if sport == "running" else "watts per bpm",
        "at_avg_hr": f"{usual_hr - 8:.0f}-{usual_hr + 8:.0f}",
        "current": round(median(now), 3),
        "previous": round(median(before), 3),
        "change_pct": round(100 * (median(now) / median(before) - 1), 1),
        "sessions": [len(now), len(before)],
        "window_days": window,
    }


# --- one activity -----------------------------------------------------------


def decoupling(details: Any, min_minutes: int = 30) -> Row | None:
    """How far output per heartbeat drops from the first half to the second."""
    details = _dict(details)
    idx = {
        d.get("key"): d.get("metricsIndex")
        for d in details.get("metricDescriptors") or []
        if isinstance(d, dict)
    }
    if "directHeartRate" not in idx or "sumDuration" not in idx:
        return None
    rows = [_dict(r).get("metrics") or [] for r in details.get("activityDetailMetrics") or []]

    for output in ("directPower", "directSpeed"):
        if output not in idx:
            continue
        cols = (idx["sumDuration"], idx["directHeartRate"], idx[output])
        pts = [tuple(r[c] for c in cols) for r in rows if len(r) > max(cols)]
        # Speed under 0.5 m/s is standing still, not running slowly.
        floor = 0.5 if output == "directSpeed" else 0
        pts = [p for p in pts if None not in p and p[1] > 0 and p[2] > floor]
        if len(pts) < 40 or pts[-1][0] - pts[0][0] < min_minutes * 60:
            continue
        middle = (pts[0][0] + pts[-1][0]) / 2
        halves = [p for p in pts if p[0] <= middle], [p for p in pts if p[0] > middle]
        if min(map(len, halves)) < 10:
            continue
        out = [mean(p[2] for p in h) for h in halves]
        hr = [mean(p[1] for p in h) for h in halves]
        first, second = out[0] / hr[0], out[1] / hr[1]
        return {
            "decoupling_pct": round(100 * (first - second) / first, 1),
            "based_on": "power" if output == "directPower" else "speed",
            "hr_halves": [round(x) for x in hr],
            "output_change_pct": round(100 * (out[1] / out[0] - 1), 1),
            "how_to_read": "Under about 5% suggests good aerobic durability. Only "
            "meaningful for steady efforts; intervals, hills and heat distort it.",
        }
    return None


def laps(splits: Any, sport: str) -> list[Row]:
    out = []
    for i, lap in enumerate(_dict(splits).get("lapDTOs") or [], 1):
        row = {
            "lap": i,
            "km": _num((lap.get("distance") or 0) / 1000, 2),
            "time": clock(lap.get("duration")),
            "pace_or_speed": pace(lap.get("averageSpeed"), sport),
            "avg_hr": _num(lap.get("averageHR"), 0),
            "avg_power_w": _num(lap.get("averagePower"), 0),
            "elevation_gain_m": _num(lap.get("elevationGain"), 0),
        }
        out.append({k: v for k, v in row.items() if v is not None})
    return out


# --- findings ---------------------------------------------------------------

_ORDER = {"high": 0, "medium": 1, "low": 2, "positive": 3}


def insights(
    days: list[Row], activities: list[Row], today: date, readiness: Row | None = None
) -> Row:
    found: list[Row] = []
    unknown: list[str] = []

    def add(priority: str, area: str, finding: str, evidence: str, action: str) -> None:
        found.append(
            {
                "priority": priority,
                "area": area,
                "finding": finding,
                "evidence": evidence,
                "action": action,
            }
        )

    # Recovery
    hrv, rhr = versus_baseline(days, "hrv_ms"), versus_baseline(days, "resting_hr")
    hrv_low = bool(hrv and hrv["change"] < -max(0.5 * hrv["baseline_sd"], 2))
    rhr_high = bool(rhr and rhr["change"] >= 3)
    hrv_txt = f"HRV {hrv['last_7d_avg']} vs {hrv['baseline_avg']} ms" if hrv else ""
    rhr_txt = f"resting HR {rhr['last_7d_avg']} vs {rhr['baseline_avg']} bpm" if rhr else ""
    tired_today = bool(readiness and readiness["score"] < 40)
    if hrv_low and rhr_high:
        add("high", "recovery", "Two independent signals say you are under-recovered",
            f"{hrv_txt}; {rhr_txt} (7 days vs baseline)",
            "Keep training easy for 2-4 days, skip intervals, and resume intensity once both "
            "return to baseline. If you feel ill, rest.")
    elif hrv_low:
        add("medium", "recovery", "HRV is below your normal range", hrv_txt,
            "Swap the next hard session for an easy one and check sleep, alcohol and stress.")
    elif rhr_high:
        add("medium", "recovery", "Resting heart rate is elevated", rhr_txt,
            "Hold intensity for a couple of days; heat, dehydration or illness also cause this.")
    elif hrv and rhr:
        add("positive", "recovery", "Recovery markers are at baseline", f"{hrv_txt}; {rhr_txt}",
            "Go easy today, then return to the planned hard sessions." if tired_today
            else "You can absorb the planned hard sessions.")
    if not hrv:
        unknown.append("HRV trend (needs 4 of the last 7 nights and 10 earlier ones)")
    if not rhr:
        unknown.append("Resting HR trend (not enough days)")
    if tired_today:
        add("medium", "today", "Training readiness is low today",
            f"Score {readiness['score']}, recovery time {readiness['recovery_time_h']} h",
            "Make today easy or a rest day.")

    # Sleep
    nights = [d["sleep_h"] for d in days[-14:] if d["sleep_h"]]
    if len(nights) >= 7:
        avg = mean(nights)
        if avg < 7:
            add("high" if avg < 6 else "medium", "sleep", "You are short on sleep",
                f"{avg:.1f} h average over {len(nights)} nights",
                "Move bedtime 30 minutes earlier for two weeks. At this level, more sleep is "
                "likely worth more than another session.")
    else:
        unknown.append("Sleep duration (fewer than 7 of the last 14 nights recorded)")
    spread = bedtime_spread_min(days[-14:])
    if spread and spread > 60:
        add("low", "sleep", "Bedtime is irregular", f"Varies by about ±{spread} min",
            "Aim for the same bedtime within 30 minutes, including weekends.")

    # Load
    load = training_load(activities, today, 4)
    ratio = load["acute_chronic_ratio"]
    unit = "Garmin load" if load["basis"] == "load" else "training minutes"
    load_txt = (
        f"{load['acute_7d']} {unit} in 7 days vs {load['chronic_weekly_avg_28d']} weekly average"
    )
    recent = [a for a in activities if (today - date.fromisoformat(a["date"])).days < 28]
    if not recent:
        add("medium", "load", "No recorded training in 28 days", "0 activities",
            "Start with 3 easy 20-40 minute sessions a week.")
    elif ratio is None:
        unknown.append("Load ratio (no training recorded 3-4 weeks ago to compare with)")
    elif ratio > 1.5:
        add("high", "load", "Training load jumped sharply", f"{load_txt} (ratio {ratio})",
            "Hold or cut volume 20-30% this week, then build gradually.")
    elif ratio > 1.3:
        add("medium", "load", "Training load is climbing fast", f"{load_txt} (ratio {ratio})",
            "Repeat this week's volume instead of adding more.")
    elif ratio < 0.8:
        recovered = not (hrv_low or rhr_high)
        add("low", "load", "Training load is below your recent norm", f"{load_txt} (ratio {ratio})",
            "Fine if this is a planned easy week or taper; otherwise add one easy session."
            if recovered else "Good timing given your recovery markers; keep it light.")
    else:
        add("positive", "load", "Training load is steady", f"{load_txt} (ratio {ratio})",
            "Room to add about 5-10% next week if recovery stays good.")
    if load["rest_days_7d"] == 0 and (load["monotony_7d"] or 99) > 2:
        add("medium", "load", "Every day looks the same", "No rest day in 7 days, little variation",
            "Make hard days harder and easy days easier, with at least one rest day.")

    # Intensity mix
    pct = load["hr_zone_pct_28d"]
    if pct and load["hr_zone_hours_28d"] >= 6:
        easy, middle, hard = pct["z1"] + pct["z2"], pct["z3"], pct["z4"] + pct["z5"]
        mix = f"{easy}% Z1-2, {middle}% Z3, {hard}% Z4-5 over {load['hr_zone_hours_28d']} h"
        if easy < 65:
            add("medium", "intensity", "Too little of your training is truly easy", mix,
                "Slow easy sessions until you stay in Z2 and can talk in full sentences; aim for "
                "roughly 80% easy. First check that your max HR and zones are set correctly.")
        elif hard < 5:
            add("medium", "intensity", "Almost no high-intensity work", mix,
                "Once recovered, add one weekly session such as 4-5 x 4 min hard with 3 min easy.")
        else:
            add("positive", "intensity", "Good balance of easy and hard work", mix, "Keep it.")
    else:
        unknown.append("Intensity mix (needs 6+ hours of heart-rate data in 28 days)")

    # Fitness trend
    for sport in ("running", "cycling"):
        eff = efficiency(activities, today, sport)
        if not eff:
            if any(a["sport"] == sport for a in recent):
                unknown.append(f"{sport.capitalize()} efficiency (needs 3 comparable sessions in "
                               "each of the last two 28-day blocks"
                               + (", with power)" if sport == "cycling" else ")"))
            continue
        txt = f"{eff['change_pct']:+}% {eff['metric']} at HR {eff['at_avg_hr']}"
        if eff["change_pct"] >= 2:
            add("positive", "fitness", f"{sport.capitalize()} efficiency is improving", txt,
                "The current plan works; do not change much.")
        elif eff["change_pct"] <= -3:
            add("medium", "fitness", f"{sport.capitalize()} efficiency is slipping", txt,
                "Rule out heat, hills and fatigue first; if it persists, rebuild easy volume.")

    if len(recent) >= 8 and not any(a["sport"] == "strength" for a in recent):
        add("low", "strength", "No strength training recorded", f"0 of {len(recent)} sessions",
            "Add two 20-30 minute sessions a week (squat, hinge, calf raise, core).")

    found.sort(key=lambda f: _ORDER[f["priority"]])
    return {
        "findings": found,
        "not_enough_data_for": unknown,
        "note": "Heuristics, not medical advice. Unlogged training is invisible here.",
    }
