import json
import sys
from datetime import date, datetime, timedelta, timezone

import anyio
import pytest
from garminconnect import GarminConnectAuthenticationError, GarminConnectConnectionError
from mcp import Client, StdioServerParameters, stdio_client

from garmin_mcp import analysis as an
from garmin_mcp import cli, server
from garmin_mcp.client import GarminReader

TODAY = date.today()


def ago(n):
    return (TODAY - timedelta(days=n)).isoformat()


def raw_activity(n, **kw):
    return {
        "activityId": 1000 + n,
        "activityName": "Run",
        "startTimeLocal": f"{ago(n)} 07:00:00",
        "activityType": {"typeKey": "running"},
        "duration": 3600.0,
        "distance": 10000.0,
        "averageSpeed": 2.78,
        "averageHR": 145.0,
        "activityTrainingLoad": 100.0,
        "elevationGain": 30.0,
        **{f"hrTimeInZone_{z}": s for z, s in zip(range(1, 6), (900, 2100, 300, 200, 100))},
        **kw,
    }


def acts(*items):
    return [an.norm_activity(a) for a in items]


def day(n, hrv=60, rhr=50, sleep=7.8, bed="22:30"):
    return {"date": ago(n), "hrv_ms": hrv, "resting_hr": rhr, "sleep_h": sleep, "bedtime": bed}


def areas(result):
    return {(f["area"], f["priority"]) for f in result["findings"]}


class FakeGarmin:
    """Mimics garminconnect.Garmin's response shapes."""

    def get_full_name(self):
        return "Test"

    def get_user_summary(self, d):
        return {"restingHeartRate": 50, "averageStressLevel": 30, "totalSteps": 9000}

    def get_sleep_data(self, d):
        start = datetime.fromisoformat(d).replace(tzinfo=timezone.utc) - timedelta(minutes=30)
        return {
            "avgOvernightHrv": 60.0,
            "dailySleepDTO": {
                "sleepTimeSeconds": 28800,
                "deepSleepSeconds": 7200,
                "sleepStartTimestampLocal": int(start.timestamp() * 1000),
                "sleepScores": {"overall": {"value": 82}},
            },
        }

    def get_training_readiness(self, d):
        return [
            {"timestamp": "T06", "score": 70, "recoveryTime": 330},
            {"timestamp": "T11", "score": 30, "recoveryTime": 1080, "level": "LOW"},
        ]

    def get_activities_by_date(self, start, end, sport=None):
        return [a for a in (raw_activity(n) for n in range(1, 56, 2))
                if start <= a["startTimeLocal"][:10] <= end]

    def get_training_status(self, d):
        return {
            "mostRecentTrainingStatus": {
                "latestTrainingStatusData": {
                    "1": {"calendarDate": ago(0), "trainingStatusFeedbackPhrase": "BIKE"},
                    "2": {
                        "calendarDate": ago(1),
                        "primaryTrainingDevice": True,
                        "trainingStatusFeedbackPhrase": "PRODUCTIVE_1",
                    },
                }
            },
            "mostRecentVO2Max": {"generic": {"vo2MaxPreciseValue": 52.4}, "cycling": None},
        }

    def get_race_predictions(self):
        return {"time5K": 1290, "time10K": 2700, "timeHalfMarathon": 6000, "timeMarathon": 12700}

    def get_lactate_threshold(self):
        return {"speed_and_heart_rate": {"speed": 0.3888878, "heartRate": 169}}

    def get_cycling_ftp(self):
        raise GarminConnectConnectionError("404 no FTP")

    def get_endurance_score(self, d):
        return {"overallScore": 5600}

    def get_activity(self, aid):
        return {
            "activityName": "Long run",
            "activityTypeDTO": {"typeKey": "running"},
            "summaryDTO": {
                "startTimeLocal": f"{ago(1)}T07:00:00.0", "duration": 4000.0,
                "distance": 11000.0, "averageSpeed": 2.75, "averageHR": 150, "trainingEffect": 3.4,
            },
        }

    def get_activity_hr_in_timezones(self, aid):
        return [{"zoneNumber": 2, "secsInZone": 3000.0, "zoneLowBoundary": 130}]

    def get_activity_splits(self, aid):
        return {"lapDTOs": [{"distance": 1000.0, "duration": 360.0, "averageSpeed": 2.78}]}

    def get_activity_weather(self, aid):
        return None

    def get_activity_details(self, aid):
        return details(hr_second=154)

    def get_weigh_ins(self, startdate, enddate):
        return {"weights": [{"w": i} for i in range(80)]}


def details(hr_second, n=200, step=20):
    keys = ["sumDuration", "directHeartRate", "directSpeed"]
    return {
        "metricDescriptors": [{"key": k, "metricsIndex": i} for i, k in enumerate(keys)],
        "activityDetailMetrics": [
            {"metrics": [i * step, 140 if i < n / 2 else hr_second, 2.8]} for i in range(n)
        ],
    }


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(server, "garmin", GarminReader(FakeGarmin()))


def call(name, **args):
    async def go():
        async with Client(server.mcp) as c:
            return await c.call_tool(name, args)

    r = anyio.run(go)
    return r.is_error, r.content[0].text


def ok(name, **args):
    is_error, text = call(name, **args)
    assert not is_error, text
    return json.loads(text)


# --- analysis ---


def test_formatting():
    assert an.pace(2.7778, "running") == "6:00 /km"
    assert an.pace(1.0, "swimming") == "1:40 /100m"
    assert an.pace(10, "cycling") == "36.0 km/h"
    assert an.clock(3599.7) == "1:00:00"
    assert [an.sport_of(k) for k in ("trail_running", "virtual_ride", "lap_swimming", "yoga")] == [
        "running", "cycling", "swimming", "yoga"]


def test_bedtime_spread_handles_midnight():
    days = [day(i, bed=b) for i, b in enumerate(["23:50", "00:10"] * 4)]
    assert an.bedtime_spread_min(days) == 10


def test_under_recovery_needs_both_signals():
    base = [day(n, hrv=60 + n % 3) for n in range(34, 6, -1)]
    both = an.insights(base + [day(n, hrv=48, rhr=55) for n in range(6, -1, -1)], [], TODAY)
    assert ("recovery", "high") in areas(both)
    one = an.insights(base + [day(n, hrv=48) for n in range(6, -1, -1)], [], TODAY)
    assert ("recovery", "medium") in areas(one)


def test_thin_data_is_reported_not_guessed():
    r = an.insights([day(n) for n in range(3)], acts(raw_activity(1)), TODAY)
    assert not {a for a, _ in areas(r)} & {"recovery", "sleep", "load"}
    assert len(r["not_enough_data_for"]) >= 4


def test_load_spike():
    steady = [raw_activity(n) for n in (8, 11, 15, 18, 22, 25)]
    spike = [raw_activity(n, activityTrainingLoad=250.0) for n in range(5)]
    load = an.training_load(acts(*steady, *spike), TODAY, 4)
    assert load["acute_7d"] == 1250
    assert load["acute_chronic_ratio"] == pytest.approx(1250 / (1850 / 4), abs=0.01)
    assert ("load", "high") in areas(an.insights([], acts(*steady, *spike), TODAY))


def test_load_falls_back_to_duration():
    items = acts(*(raw_activity(n, activityTrainingLoad=None) for n in (1, 25)))
    load = an.training_load(items, TODAY, 4)
    assert (load["basis"], load["acute_7d"]) == ("duration_min", 60)


def test_efficiency_ignores_hills_and_other_intensities():
    new = [raw_activity(n, averageSpeed=2.9) for n in (1, 5, 9)]
    old = [raw_activity(n, averageSpeed=2.7) for n in (30, 35, 40)]
    noise = [raw_activity(3, averageSpeed=1.5, elevationGain=900.0),
             raw_activity(4, averageSpeed=4.5, averageHR=175.0)]
    eff = an.efficiency(acts(*new, *old, *noise), TODAY, "running")
    assert eff["sessions"] == [3, 3]
    assert eff["change_pct"] == pytest.approx(7.4, abs=0.1)


def test_decoupling():
    assert an.decoupling(details(154))["decoupling_pct"] == pytest.approx(9.1, abs=0.2)
    assert an.decoupling(details(140))["decoupling_pct"] == 0
    assert an.decoupling(details(154, n=50)) is None  # under 30 minutes
    assert an.decoupling(None) is None


def test_readiness_uses_latest_snapshot_and_finished_recovery():
    assert an.norm_readiness(FakeGarmin().get_training_readiness(""))["recovery_time_h"] == 18
    done = {"score": 80, "recoveryTime": 500, "recoveryTimeChangePhrase": "REACHED_ZERO"}
    assert an.norm_readiness([done])["recovery_time_h"] == 0
    assert an.norm_readiness([]) is None


# --- server ---


def test_tools_end_to_end(fake):
    r = ok("get_insights")
    assert ("intensity", "positive") in areas(r) and ("today", "medium") in areas(r)
    assert "can absorb" not in json.dumps(r)  # must not contradict low readiness
    rec = ok("get_recovery", days=28)
    assert rec["versus_baseline"]["hrv_ms"]["change"] == 0
    assert rec["days"][-1]["bedtime"] == "23:30" and rec["days"][-1]["sleep_score"] == 82
    assert ok("get_training_load")["hr_zone_pct_28d"]["z2"] == 58
    fit = ok("get_fitness")
    assert fit["training_status"] == "PRODUCTIVE_1"  # primary device wins
    assert fit["race_predictions"]["5k"] == "21:30"
    assert fit["lactate_threshold"]["pace"] == "4:17 /km"
    assert fit["cycling_ftp_w"] is None  # missing metric does not sink the tool
    one = ok("analyze_activity", activity_id=1)
    assert one["decoupling"]["decoupling_pct"] > 8 and one["aerobic_te"] == 3.4
    assert ok("list_activities", limit=2)["total"] > 2


def test_query(fake):
    r = ok("query_garmin_data", method="get_weigh_ins",
           arguments={"startdate": ago(9), "enddate": ago(0)}, max_items=5)
    assert r["weights"]["total_items"] == 80 and len(r["weights"]["first_items"]) == 5
    assert ok("query_garmin_data", method="get_weigh_ins", path="weights.3.w",
              arguments={"startdate": ago(9), "enddate": ago(0)}) == 3
    for bad in ("delete_activity", "login", "connectapi", "_token_state", "get_dog_stats"):
        assert call("query_garmin_data", method=bad)[0], bad
    assert "startdate" in call("query_garmin_data", method="get_weigh_ins")[1]
    assert "get_weigh_ins(startdate, enddate)" in call("find_garmin_data", search="weigh")[1]


def test_expired_login_tells_user_what_to_do(monkeypatch):
    class Expired:
        def __getattr__(self, name):
            def fail(*a, **k):
                raise GarminConnectAuthenticationError("401")
            return fail

    monkeypatch.setattr(server, "garmin", GarminReader(Expired()))
    is_error, text = call("get_insights")
    assert is_error and "garmin-mcp login" in text


def test_stdio_server_starts_without_login(tmp_path):
    async def go():
        params = StdioServerParameters(command=sys.executable, args=["-m", "garmin_mcp"],
                                       env={"GARMIN_MCP_TOKENS": str(tmp_path)})
        async with Client(stdio_client(params)) as c:
            tools = (await c.list_tools()).tools
            return tools, await c.call_tool("get_fitness", {})

    tools, result = anyio.run(go)
    assert len(tools) == 8 and all(t.annotations.read_only_hint for t in tools)
    assert result.is_error and "garmin-mcp login" in result.content[0].text


# --- install ---


def test_install_keeps_other_settings(tmp_path):
    path = tmp_path / "claude_desktop_config.json"
    path.write_text('{"theme":"dark","mcpServers":{"other":{"command":"x"}}}')
    cli.install(path)
    cfg = json.loads(path.read_text())
    assert cfg["theme"] == "dark" and set(cfg["mcpServers"]) == {"other", "garmin"}
    assert "garmin" not in path.with_suffix(".json.bak").read_text()


def test_install_refuses_broken_config(tmp_path):
    path = tmp_path / "claude_desktop_config.json"
    path.write_text("{oops")
    with pytest.raises(SystemExit):
        cli.install(path)
    assert path.read_text() == "{oops"
