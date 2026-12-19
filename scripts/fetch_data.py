"""fetch_data.py: downloads the public inputs of the case into data/raw/.

Sources (all public):
- NOAA Integrated Surface Database (ISD), hourly observations at Buzau
  (WMO 15350), read from the NOAA open-data mirror on AWS.
- NOAA GHCN-Daily, daily minimum temperature at Buzau (ROE00100900), same mirror.
- Open-Meteo Historical Forecast API, hourly forecast at the vineyard point.

Run: python3 scripts/fetch_data.py [--only noaa|forecast]
Files are committed, so the evaluation never depends on the network.
"""
import csv, gzip, io, json, os, sys, urllib.request, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SETTINGS = ["orchard-apple", "dealu-mare"]
SETTING = json.load(open(os.path.join(ROOT, "spec", "settings", SETTINGS[0] + ".json"), encoding="utf-8"))
RAW = os.path.join(ROOT, "data", "raw")


def get(url, tries=3):
    for i in range(tries):
        try:
            with urllib.request.urlopen(url, timeout=60) as r:
                return r.read()
        except Exception as e:  # network hiccup: retry with backoff
            if i == tries - 1:
                raise
            time.sleep(2 ** i)


def parse_isd_value(field, scale=10.0, missing="+9999"):
    v, q = field.split(",")[:2]
    if v == missing or q not in ("0", "1", "4", "5", "9", "A", "C", "M", "P", "R", "U"):
        return None
    return int(v) / scale


def noaa():
    st = SETTING["station"]
    seasons = SETTING["seasons"]
    rows = []
    for year in seasons["years"]:
        url = f"https://noaa-global-hourly-pds.s3.amazonaws.com/{year}/{st['isd_id']}.csv"
        text = get(url).decode("utf-8")
        for r in csv.DictReader(io.StringIO(text)):
            day = r["DATE"][5:10]
            if not (seasons["start_mmdd"] <= day <= seasons["end_mmdd"]):
                continue
            t = parse_isd_value(r["TMP"])
            if t is None:
                continue
            wnd = r["WND"].split(",")
            speed = None if wnd[3] == "9999" else int(wnd[3]) / 10.0
            rows.append({"utc": r["DATE"], "temp_c": t, "wind_ms": speed})
    with open(os.path.join(RAW, "station_hourly.json"), "w", encoding="utf-8") as f:
        json.dump({"source": "NOAA ISD via noaa-global-hourly-pds (AWS open data)", "station": st, "rows": rows}, f, indent=0)
    daily = []
    text = gzip.decompress(get(f"https://noaa-ghcn-pds.s3.amazonaws.com/csv.gz/by_station/{st['ghcn_id']}.csv.gz")).decode("utf-8")
    for line in text.splitlines():
        p = line.split(",")
        if len(p) < 4 or p[2] != "TMIN":
            continue
        d = p[1]
        if int(d[:4]) in seasons["years"] and seasons["start_mmdd"] <= f"{d[4:6]}-{d[6:8]}" <= seasons["end_mmdd"]:
            daily.append({"date": f"{d[:4]}-{d[4:6]}-{d[6:8]}", "tmin_c": int(p[3]) / 10.0})
    with open(os.path.join(RAW, "station_tmin.json"), "w", encoding="utf-8") as f:
        json.dump({"source": "NOAA GHCN-Daily via noaa-ghcn-pds (AWS open data)", "station": st, "rows": daily}, f, indent=0)
    print(f"station hourly rows: {len(rows)}, daily TMIN rows: {len(daily)}")


def forecast():
    for name in SETTINGS:
        forecast_one(json.load(open(os.path.join(ROOT, "spec", "settings", name + ".json"), encoding="utf-8")))


def forecast_one(setting):
    site = setting["site"]
    seasons = setting["seasons"]
    out = {}
    for year in [y for y in seasons["years"] if y >= seasons["forecast_from_year"]]:
        url = ("https://historical-forecast-api.open-meteo.com/v1/forecast"
               f"?latitude={site['lat']}&longitude={site['lon']}"
               f"&start_date={year}-{seasons['start_mmdd']}&end_date={year}-{seasons['end_mmdd']}"
               "&hourly=temperature_2m,wind_speed_10m,cloud_cover&wind_speed_unit=ms&timezone=GMT")
        data = json.loads(get(url))
        if data.get("error"):
            raise SystemExit(f"Open-Meteo refused: {data.get('reason')}")
        h = data["hourly"]
        for t, temp, wind, cloud in zip(h["time"], h["temperature_2m"], h["wind_speed_10m"], h["cloud_cover"]):
            out[t] = {"temp_c": temp, "wind_ms": wind, "cloud_pct": cloud}
    with open(os.path.join(RAW, f"forecast_{setting['setting']}.json"), "w", encoding="utf-8") as f:
        json.dump({"source": "Open-Meteo Historical Forecast API (stitched short-range forecasts)", "site": site, "rows": out}, f, indent=0)
    print(f"forecast hours: {len(out)}")


if __name__ == "__main__":
    only = sys.argv[2] if len(sys.argv) > 2 and sys.argv[1] == "--only" else None
    if only in (None, "noaa"):
        noaa()
    if only in (None, "forecast"):
        forecast()
