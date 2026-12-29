"""Local Command Center web server for Nusantara Wildfire Early Warning.

Covers all 38 Indonesian provinces using live weather & soil-moisture data from
Open-Meteo (free, no API key required), plus optional scenario stress-tests and
real CSV batch scoring. Uses Python's built-in http.server and src/ modules.

Run: .venv/bin/python app.py
"""
from __future__ import annotations

import csv
import io
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urlparse

import numpy as np

from src.canal_risk import canal_vulnerability_weight
from src.early_warning import PeatlandFireRiskClassifier
from src.fire_indices import PeatlandFireIndices

PORT = int(os.environ.get("PORT", "8000"))
HOST = os.environ.get("HOST", "127.0.0.1")
STATIC_DIR = Path(__file__).parent / "static"
CACHE_TTL_SECONDS = 900  # 15 minutes
WIB = timezone(timedelta(hours=7))

# 38 provinces of Indonesia with representative monitoring centroids.
# distance_to_canal_meters is a typical reference value for peatland/non-peatland zones.
PROVINCE_POINTS: List[Dict[str, Any]] = [
    # Sumatra (10)
    {"id": "aceh", "name": "Aceh (Meulaboh / Tripa)", "region": "Aceh", "island": "Sumatra", "peat": True, "lat": 3.85, "lon": 96.32, "distance_to_canal_meters": 220.0},
    {"id": "sumut", "name": "Sumatera Utara (Labuhanbatu)", "region": "Sumatera Utara", "island": "Sumatra", "peat": True, "lat": 2.18, "lon": 100.05, "distance_to_canal_meters": 240.0},
    {"id": "sumbar", "name": "Sumatera Barat (Pasaman Barat)", "region": "Sumatera Barat", "island": "Sumatra", "peat": True, "lat": 0.12, "lon": 99.82, "distance_to_canal_meters": 380.0},
    {"id": "riau", "name": "Riau (Siak - Kampar)", "region": "Riau", "island": "Sumatra", "peat": True, "lat": 0.62, "lon": 101.95, "distance_to_canal_meters": 140.0},
    {"id": "kepri", "name": "Kepulauan Riau (Bintan)", "region": "Kepulauan Riau", "island": "Sumatra", "peat": False, "lat": 1.08, "lon": 104.48, "distance_to_canal_meters": 520.0},
    {"id": "jambi", "name": "Jambi (Tanjung Jabung Timur)", "region": "Jambi", "island": "Sumatra", "peat": True, "lat": -1.18, "lon": 104.05, "distance_to_canal_meters": 190.0},
    {"id": "sumsel", "name": "Sumatera Selatan (OKI - Sugihan)", "region": "Sumatera Selatan", "island": "Sumatra", "peat": True, "lat": -3.12, "lon": 105.42, "distance_to_canal_meters": 120.0},
    {"id": "babel", "name": "Bangka Belitung (Bangka Selatan)", "region": "Kep. Bangka Belitung", "island": "Sumatra", "peat": True, "lat": -2.65, "lon": 106.35, "distance_to_canal_meters": 340.0},
    {"id": "bengkulu", "name": "Bengkulu (Muko-muko)", "region": "Bengkulu", "island": "Sumatra", "peat": True, "lat": -2.68, "lon": 101.20, "distance_to_canal_meters": 410.0},
    {"id": "lampung", "name": "Lampung (Mesuji / Tulang Bawang)", "region": "Lampung", "island": "Sumatra", "peat": True, "lat": -4.08, "lon": 105.55, "distance_to_canal_meters": 280.0},
    # Jawa & Bali (7)
    {"id": "banten", "name": "Banten (Pandeglang)", "region": "Banten", "island": "Jawa & Bali", "peat": False, "lat": -6.55, "lon": 105.85, "distance_to_canal_meters": 650.0},
    {"id": "jakarta", "name": "DKI Jakarta", "region": "DKI Jakarta", "island": "Jawa & Bali", "peat": False, "lat": -6.20, "lon": 106.85, "distance_to_canal_meters": 800.0},
    {"id": "jabar", "name": "Jawa Barat (Indramayu)", "region": "Jawa Barat", "island": "Jawa & Bali", "peat": False, "lat": -6.45, "lon": 108.15, "distance_to_canal_meters": 620.0},
    {"id": "jateng", "name": "Jawa Tengah (Grobogan / Blora)", "region": "Jawa Tengah", "island": "Jawa & Bali", "peat": False, "lat": -7.08, "lon": 111.12, "distance_to_canal_meters": 700.0},
    {"id": "diy", "name": "DI Yogyakarta (Gunungkidul)", "region": "DI Yogyakarta", "island": "Jawa & Bali", "peat": False, "lat": -7.95, "lon": 110.62, "distance_to_canal_meters": 850.0},
    {"id": "jatim", "name": "Jawa Timur (Bojonegoro / Bromo)", "region": "Jawa Timur", "island": "Jawa & Bali", "peat": False, "lat": -7.55, "lon": 112.18, "distance_to_canal_meters": 720.0},
    {"id": "bali", "name": "Bali (Buleleng)", "region": "Bali", "island": "Jawa & Bali", "peat": False, "lat": -8.25, "lon": 114.95, "distance_to_canal_meters": 900.0},
    # Nusa Tenggara (2)
    {"id": "ntb", "name": "NTB (Dompu / Sumbawa)", "region": "Nusa Tenggara Barat", "island": "Nusa Tenggara", "peat": False, "lat": -8.55, "lon": 118.42, "distance_to_canal_meters": 800.0},
    {"id": "ntt", "name": "NTT (Sumba Timur)", "region": "Nusa Tenggara Timur", "island": "Nusa Tenggara", "peat": False, "lat": -9.85, "lon": 120.25, "distance_to_canal_meters": 880.0},
    # Kalimantan (5)
    {"id": "kalbar", "name": "Kalimantan Barat (Kubu Raya)", "region": "Kalimantan Barat", "island": "Kalimantan", "peat": True, "lat": -0.35, "lon": 109.45, "distance_to_canal_meters": 210.0},
    {"id": "kalteng", "name": "Kalimantan Tengah (Pulang Pisau)", "region": "Kalimantan Tengah", "island": "Kalimantan", "peat": True, "lat": -2.74, "lon": 114.26, "distance_to_canal_meters": 110.0},
    {"id": "kalsel", "name": "Kalimantan Selatan (Barito - Banjar)", "region": "Kalimantan Selatan", "island": "Kalimantan", "peat": True, "lat": -3.38, "lon": 114.78, "distance_to_canal_meters": 230.0},
    {"id": "kaltim", "name": "Kalimantan Timur (Kutai Kartanegara)", "region": "Kalimantan Timur", "island": "Kalimantan", "peat": True, "lat": -0.18, "lon": 116.55, "distance_to_canal_meters": 290.0},
    {"id": "kaltara", "name": "Kalimantan Utara (Bulungan)", "region": "Kalimantan Utara", "island": "Kalimantan", "peat": True, "lat": 2.88, "lon": 117.35, "distance_to_canal_meters": 320.0},
    # Sulawesi (6)
    {"id": "sulut", "name": "Sulawesi Utara (Minahasa)", "region": "Sulawesi Utara", "island": "Sulawesi", "peat": False, "lat": 1.32, "lon": 124.85, "distance_to_canal_meters": 750.0},
    {"id": "gorontalo", "name": "Gorontalo (Pohuwato)", "region": "Gorontalo", "island": "Sulawesi", "peat": False, "lat": 0.55, "lon": 121.95, "distance_to_canal_meters": 700.0},
    {"id": "sulteng", "name": "Sulawesi Tengah (Morowali)", "region": "Sulawesi Tengah", "island": "Sulawesi", "peat": False, "lat": -2.15, "lon": 121.45, "distance_to_canal_meters": 680.0},
    {"id": "sulbar", "name": "Sulawesi Barat (Mamuju)", "region": "Sulawesi Barat", "island": "Sulawesi", "peat": False, "lat": -2.68, "lon": 118.92, "distance_to_canal_meters": 640.0},
    {"id": "sulsel", "name": "Sulawesi Selatan (Luwu Timur)", "region": "Sulawesi Selatan", "island": "Sulawesi", "peat": False, "lat": -2.62, "lon": 120.85, "distance_to_canal_meters": 620.0},
    {"id": "sultra", "name": "Sulawesi Tenggara (Konawe)", "region": "Sulawesi Tenggara", "island": "Sulawesi", "peat": False, "lat": -3.88, "lon": 122.05, "distance_to_canal_meters": 660.0},
    # Maluku (2)
    {"id": "malut", "name": "Maluku Utara (Halmahera Timur)", "region": "Maluku Utara", "island": "Maluku", "peat": False, "lat": 0.92, "lon": 128.25, "distance_to_canal_meters": 780.0},
    {"id": "maluku", "name": "Maluku (Seram Bagian Timur)", "region": "Maluku", "island": "Maluku", "peat": False, "lat": -3.28, "lon": 130.12, "distance_to_canal_meters": 760.0},
    # Papua (6)
    {"id": "pbd", "name": "Papua Barat Daya (Sorong)", "region": "Papua Barat Daya", "island": "Papua", "peat": True, "lat": -1.15, "lon": 131.55, "distance_to_canal_meters": 450.0},
    {"id": "papbar", "name": "Papua Barat (Teluk Bintuni)", "region": "Papua Barat", "island": "Papua", "peat": True, "lat": -2.12, "lon": 133.52, "distance_to_canal_meters": 420.0},
    {"id": "papua", "name": "Papua (Sarmi / Mamberamo)", "region": "Papua", "island": "Papua", "peat": True, "lat": -2.25, "lon": 138.65, "distance_to_canal_meters": 480.0},
    {"id": "papteng", "name": "Papua Tengah (Mimika)", "region": "Papua Tengah", "island": "Papua", "peat": True, "lat": -4.55, "lon": 136.88, "distance_to_canal_meters": 380.0},
    {"id": "pappeg", "name": "Papua Pegunungan (Jayawijaya)", "region": "Papua Pegunungan", "island": "Papua", "peat": False, "lat": -4.08, "lon": 138.95, "distance_to_canal_meters": 900.0},
    {"id": "papsel", "name": "Papua Selatan (Merauke / Mappi)", "region": "Papua Selatan", "island": "Papua", "peat": True, "lat": -7.85, "lon": 139.95, "distance_to_canal_meters": 310.0},
]

_LIVE_CACHE: Dict[str, Any] = {"fetched_at": 0.0, "data": None}


def _sm_to_ndmi_proxy(sm: Optional[float], rh: Optional[float]) -> float:
    """Transparent moisture proxy mapped to NDMI-like range [-0.25, 0.55]."""
    if sm is not None:
        return float(np.clip((sm - 0.12) * 1.1, -0.25, 0.55))
    if rh is not None:
        return float(np.clip((rh - 50.0) / 100.0, -0.25, 0.55))
    return 0.25


def _compute_cdd(precip_history: List[Optional[float]], dry_threshold_mm: float = 2.0) -> int:
    cdd = 0
    for val in reversed(precip_history):
        if val is None:
            continue
        if val < dry_threshold_mm:
            cdd += 1
        else:
            break
    return cdd


def _fetch_open_meteo_all(force: bool = False) -> Dict[str, Any]:
    now = time.time()
    if not force and _LIVE_CACHE["data"] is not None and (now - _LIVE_CACHE["fetched_at"] < CACHE_TTL_SECONDS):
        return _LIVE_CACHE["data"]

    lats = ",".join(str(p["lat"]) for p in PROVINCE_POINTS)
    lons = ",".join(str(p["lon"]) for p in PROVINCE_POINTS)
    params = urllib.parse.urlencode({
        "latitude": lats,
        "longitude": lons,
        "daily": "temperature_2m_max,precipitation_sum,relative_humidity_2m_mean,soil_moisture_0_to_7cm_mean",
        "past_days": "14",
        "forecast_days": "7",
        "timezone": "Asia/Jakarta",
    })
    url = f"https://api.open-meteo.com/v1/forecast?{params}"

    req = urllib.request.Request(url, headers={"User-Agent": "nusantara-wildfire-earlywarning/1.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        payload = json.loads(resp.read().decode("utf-8"))

    if not isinstance(payload, list):
        payload = [payload]

    fetched_ts = datetime.now(WIB).strftime("%Y-%m-%d %H:%M WIB")
    by_id: Dict[str, Dict[str, Any]] = {}

    for point, api_item in zip(PROVINCE_POINTS, payload):
        daily = api_item.get("daily", {})
        times = daily.get("time", [])
        temps = daily.get("temperature_2m_max", [])
        rains = daily.get("precipitation_sum", [])
        rhs = daily.get("relative_humidity_2m_mean", [])
        sms = daily.get("soil_moisture_0_to_7cm_mean", [])

        # past_days=14 => indices 0..13 are past, index 14 is today, 14..20 are 7-day forecast
        today_idx = min(14, max(0, len(times) - 1))
        past_rain = rains[: today_idx + 1]
        cdd_live = _compute_cdd(past_rain)
        temp_today = float(temps[today_idx]) if today_idx < len(temps) and temps[today_idx] is not None else 30.0
        rain_today = float(rains[today_idx]) if today_idx < len(rains) and rains[today_idx] is not None else 0.0
        rh_today = float(rhs[today_idx]) if today_idx < len(rhs) and rhs[today_idx] is not None else 75.0
        sm_today = float(sms[today_idx]) if today_idx < len(sms) and sms[today_idx] is not None else None
        ndmi_today = round(_sm_to_ndmi_proxy(sm_today, rh_today), 3)

        forecast_days = []
        running_cdd = cdd_live
        for offset in range(7):
            idx = today_idx + offset
            if idx >= len(times):
                break
            r_mm = float(rains[idx]) if idx < len(rains) and rains[idx] is not None else 0.0
            t_c = float(temps[idx]) if idx < len(temps) and temps[idx] is not None else temp_today
            rh_d = float(rhs[idx]) if idx < len(rhs) and rhs[idx] is not None else rh_today
            sm_d = float(sms[idx]) if idx < len(sms) and sms[idx] is not None else sm_today
            if offset > 0:
                running_cdd = 0 if r_mm >= 2.0 else running_cdd + 1
            ndmi_d = round(_sm_to_ndmi_proxy(sm_d, rh_d), 3)
            forecast_days.append({
                "date": times[idx],
                "day": f"H+{offset + 1}",
                "rainfall_mm": round(r_mm, 1),
                "temperature_celsius": round(t_c, 1),
                "humidity_pct": round(rh_d, 0),
                "soil_moisture": round(sm_d, 3) if sm_d is not None else None,
                "ndmi": ndmi_d,
                "cdd": running_cdd,
            })

        by_id[point["id"]] = {
            "date": times[today_idx] if today_idx < len(times) else "",
            "temperature_celsius": round(temp_today, 1),
            "rainfall_today_mm": round(rain_today, 1),
            "humidity_pct": round(rh_today, 0),
            "soil_moisture": round(sm_today, 3) if sm_today is not None else None,
            "ndmi": ndmi_today,
            "cdd": cdd_live,
            "forecast": forecast_days,
        }

    result = {"fetched_at": fetched_ts, "by_id": by_id, "source": "open-meteo-live"}
    _LIVE_CACHE["fetched_at"] = now
    _LIVE_CACHE["data"] = result
    return result


def _summarize_counts(rows: List[Dict[str, Any]]) -> Dict[str, int]:
    counts = {"LOW": 0, "MODERATE": 0, "HIGH": 0, "EXTREME": 0}
    for row in rows:
        lvl = row.get("alert_level", "LOW")
        if lvl in counts:
            counts[lvl] += 1
    return counts


def _zones_response(mode: str, island: str, force_refresh: bool = False) -> Dict[str, Any]:
    live_error: Optional[str] = None
    live_bundle: Optional[Dict[str, Any]] = None

    if mode == "live":
        try:
            live_bundle = _fetch_open_meteo_all(force=force_refresh)
        except Exception as exc:
            live_error = str(exc)

    zones = []
    for p in PROVINCE_POINTS:
        if island and island != "all" and p["island"] != island:
            continue

        if mode == "live" and live_bundle and p["id"] in live_bundle["by_id"]:
            lv = live_bundle["by_id"][p["id"]]
            ndmi = lv["ndmi"]
            cdd = lv["cdd"]
            temp = lv["temperature_celsius"]
            rain_today = lv["rainfall_today_mm"]
            rh = lv["humidity_pct"]
            sm = lv["soil_moisture"]
            source = "open-meteo-live"
        elif mode == "transition":
            base_dry = 0.04 if p["peat"] else 0.0
            ndmi = round(0.22 - base_dry, 3)
            cdd = 8 if p["peat"] else 6
            temp = 33.2 if p["peat"] else 32.5
            rain_today, rh, sm = 0.0, 62.0, None
            source = "stress_test_transition"
        elif mode == "drought":
            base_dry = 0.04 if p["peat"] else 0.0
            ndmi = round(0.08 - base_dry, 3)
            cdd = 19 if p["peat"] else 15
            temp = 36.8 if p["peat"] else 35.8
            rain_today, rh, sm = 0.0, 44.0, None
            source = "stress_test_drought"
        else:
            # Fallback only if Open-Meteo is unreachable
            ndmi, cdd, temp, rain_today, rh, sm = 0.32, 2, 29.5, 5.0, 82.0, None
            source = "offline_fallback"

        scored = PeatlandFireRiskClassifier.classify_risk(
            ndmi=ndmi,
            consecutive_dry_days=cdd,
            distance_to_canal_meters=p["distance_to_canal_meters"],
            temperature_celsius=temp,
        )
        zones.append({
            "id": p["id"],
            "name": p["name"],
            "region": p["region"],
            "island": p["island"],
            "peat": p["peat"],
            "lat": p["lat"],
            "lon": p["lon"],
            "ndmi": ndmi,
            "consecutive_dry_days": cdd,
            "distance_to_canal_meters": p["distance_to_canal_meters"],
            "temperature_celsius": temp,
            "rainfall_today_mm": rain_today,
            "humidity_pct": rh,
            "soil_moisture": sm,
            "canal_weight": round(canal_vulnerability_weight(p["distance_to_canal_meters"]), 4),
            "risk_score": round(scored["risk_score"], 2),
            "alert_level": scored["alert_level"],
            "intervention_recommended": scored["intervention_recommended"],
            "data_source": source,
        })

    avg_score = round(sum(z["risk_score"] for z in zones) / len(zones), 2) if zones else 0.0
    fetched_at = live_bundle["fetched_at"] if live_bundle else datetime.now(WIB).strftime("%Y-%m-%d %H:%M WIB")

    mode_meta = {
        "live": {
            "label": "Live (Open-Meteo)",
            "note": "Data cuaca & kelembapan tanah real-time untuk seluruh 38 provinsi Indonesia (14 hari riwayat hujan untuk hitung CDD riil + prakiraan 7 hari). NDMI dihitung sebagai proxy dari soil_moisture_0_to_7cm_mean.",
        },
        "transition": {
            "label": "Stress Test: Transisi",
            "note": "Simulasi skenario pancaroba/transisi kemarau untuk menguji sensitivitas risiko seluruh 38 provinsi.",
        },
        "drought": {
            "label": "Stress Test: El Nino",
            "note": "Simulasi skenario puncak kemarau / El Nino ekstrem untuk uji kesiapsiagaan seluruh 38 provinsi.",
        },
    }.get(mode, {"label": "Live (Open-Meteo)", "note": ""})

    return {
        "mode": mode,
        "island": island or "all",
        "meta": mode_meta,
        "fetched_at": fetched_at,
        "is_live": bool(live_bundle and mode == "live"),
        "live_error": live_error,
        "avg_risk_score": avg_score,
        "distribution": _summarize_counts(zones),
        "zones": zones,
    }


def _forecast_response(zone_id: Optional[str], mode: str, ndmi: float, cdd: int, dist: float, temp: float) -> Dict[str, Any]:
    # If mode is live and zone_id exists in Open-Meteo cache, return REAL 7-day forecast!
    if mode == "live" and zone_id:
        try:
            bundle = _fetch_open_meteo_all(force=False)
            lv = bundle["by_id"].get(zone_id)
            if lv and lv.get("forecast"):
                days = []
                for f in lv["forecast"]:
                    scored = PeatlandFireRiskClassifier.classify_risk(
                        ndmi=f["ndmi"],
                        consecutive_dry_days=f["cdd"],
                        distance_to_canal_meters=dist,
                        temperature_celsius=f["temperature_celsius"],
                    )
                    days.append({
                        "day": f["day"],
                        "date": f["date"],
                        "rainfall_mm": f["rainfall_mm"],
                        "ndmi": f["ndmi"],
                        "cdd": f["cdd"],
                        "temperature_celsius": f["temperature_celsius"],
                        "humidity_pct": f["humidity_pct"],
                        "soil_moisture": f["soil_moisture"],
                        "risk_score": round(scored["risk_score"], 2),
                        "alert_level": scored["alert_level"],
                        "intervention_recommended": scored["intervention_recommended"],
                    })
                return {
                    "mode": "live",
                    "source": "open-meteo-live",
                    "fetched_at": bundle["fetched_at"],
                    "zone_id": zone_id,
                    "days": days,
                }
        except Exception:
            pass

    # Fallback stress-test projection for non-live scenarios
    schedules = {
        "transition": ([2.0, 0.0, 0.0, 0.0, 4.0, 0.0, 0.0], [-0.01, -0.015, -0.02, -0.02, 0.01, -0.015, -0.02], [0.3, 0.4, 0.5, 0.4, -0.3, 0.5, 0.6]),
        "drought": ([0.0] * 7, [-0.018, -0.02, -0.022, -0.02, -0.018, -0.015, -0.015], [0.5, 0.6, 0.5, 0.4, 0.4, 0.3, 0.3]),
        "live": ([8.0, 6.0, 0.0, 10.0, 15.0, 3.0, 9.0], [0.005, 0.005, -0.01, 0.01, 0.015, -0.005, 0.01], [-0.2, -0.1, 0.3, -0.2, -0.4, 0.2, -0.2]),
    }
    rain_sched, ndmi_d, temp_d = schedules.get(mode, schedules["drought"])
    days = []
    cur_ndmi, cur_cdd, cur_temp = ndmi, cdd, temp
    for i in range(7):
        rain = rain_sched[i]
        if i > 0:
            cur_cdd = 0 if rain >= 2.0 else cur_cdd + 1
            cur_ndmi = float(np.clip(cur_ndmi + ndmi_d[i], -0.3, 0.6))
            cur_temp = float(np.clip(cur_temp + temp_d[i], 24.0, 44.0))
        scored = PeatlandFireRiskClassifier.classify_risk(
            ndmi=cur_ndmi, consecutive_dry_days=cur_cdd,
            distance_to_canal_meters=dist, temperature_celsius=cur_temp,
        )
        days.append({
            "day": f"H+{i + 1}",
            "date": "",
            "rainfall_mm": rain,
            "ndmi": round(cur_ndmi, 3),
            "cdd": cur_cdd,
            "temperature_celsius": round(cur_temp, 1),
            "humidity_pct": None,
            "soil_moisture": None,
            "risk_score": round(scored["risk_score"], 2),
            "alert_level": scored["alert_level"],
            "intervention_recommended": scored["intervention_recommended"],
        })
    return {
        "mode": mode,
        "source": "stress_test_simulation",
        "fetched_at": datetime.now(WIB).strftime("%Y-%m-%d %H:%M WIB"),
        "zone_id": zone_id,
        "days": days,
    }


def _dnbr_severity(dnbr: float) -> str:
    if dnbr > 0.66:
        return "High Severity"
    if dnbr >= 0.44:
        return "Moderate-high Severity"
    if dnbr >= 0.27:
        return "Moderate-low Severity"
    if dnbr >= 0.10:
        return "Low Severity"
    return "Unburned / Regrowth"


def _risk_breakdown(ndmi: float, consecutive_dry_days: int, distance_to_canal_meters: float, temperature_celsius: float) -> Dict[str, Any]:
    if ndmi < 0.1:
        ndmi_pts, ndmi_note = 0.35, "Sangat kering (< 0.10)"
    elif ndmi < 0.25:
        ndmi_pts, ndmi_note = 0.20, "Kering sedang (0.10 - 0.24)"
    else:
        ndmi_pts, ndmi_note = 0.05, "Lembap (>= 0.25)"

    if consecutive_dry_days >= 14:
        cdd_pts, cdd_note = 0.35, "Kekeringan panjang (>= 14 hari)"
    elif consecutive_dry_days >= 7:
        cdd_pts, cdd_note = 0.20, "Kemarau sedang (7 - 13 hari)"
    elif consecutive_dry_days >= 3:
        cdd_pts, cdd_note = 0.10, "Kering ringan (3 - 6 hari)"
    else:
        cdd_pts, cdd_note = 0.0, "Normal (< 3 hari)"

    if distance_to_canal_meters <= 200:
        canal_pts, canal_note = 0.20, "Sangat dekat kanal (<= 200 m)"
    elif distance_to_canal_meters <= 500:
        canal_pts, canal_note = 0.10, "Zona pengaruh kanal (201 - 500 m)"
    else:
        canal_pts, canal_note = 0.0, "Jauh dari kanal (> 500 m)"

    if temperature_celsius >= 35.0:
        temp_pts, temp_note = 0.10, "Anomali panas (>= 35 C)"
    else:
        temp_pts, temp_note = 0.0, "Normal (< 35 C)"

    result = PeatlandFireRiskClassifier.classify_risk(
        ndmi=ndmi,
        consecutive_dry_days=consecutive_dry_days,
        distance_to_canal_meters=distance_to_canal_meters,
        temperature_celsius=temperature_celsius,
    )
    return {
        **result,
        "risk_score_display": round(result["risk_score"], 2),
        "canal_weight": round(canal_vulnerability_weight(distance_to_canal_meters), 4),
        "factors": [
            {"label": "Kelembapan Kanopi (NDMI)", "points": ndmi_pts, "max": 0.35, "note": ndmi_note},
            {"label": "Hari Tanpa Hujan (CDD)", "points": cdd_pts, "max": 0.35, "note": cdd_note},
            {"label": "Jarak ke Kanal Drainase", "points": canal_pts, "max": 0.20, "note": canal_note},
            {"label": "Anomali Suhu Permukaan", "points": temp_pts, "max": 0.10, "note": temp_note},
        ],
    }


def _score_batch_rows(raw_rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    scored_rows: List[Dict[str, Any]] = []
    errors: List[str] = []
    for idx, row in enumerate(raw_rows, start=1):
        try:
            name = str(row.get("name") or f"Lokasi {idx}").strip()
            region = str(row.get("region") or "-").strip()
            lat = float(row.get("lat")) if row.get("lat") not in (None, "") else None
            lon = float(row.get("lon")) if row.get("lon") not in (None, "") else None
            ndmi = float(row.get("ndmi"))
            cdd = int(float(row.get("cdd", row.get("consecutive_dry_days", 0))))
            dist = float(row.get("distance_to_canal_meters", row.get("dist", 0)))
            temp = float(row.get("temperature_celsius", row.get("temp", 30)))

            res = PeatlandFireRiskClassifier.classify_risk(
                ndmi=ndmi, consecutive_dry_days=cdd,
                distance_to_canal_meters=dist, temperature_celsius=temp,
            )
            scored_rows.append({
                "name": name,
                "region": region,
                "lat": lat,
                "lon": lon,
                "ndmi": round(ndmi, 3),
                "consecutive_dry_days": cdd,
                "distance_to_canal_meters": round(dist, 1),
                "temperature_celsius": round(temp, 1),
                "canal_weight": round(canal_vulnerability_weight(dist), 4),
                "risk_score": round(res["risk_score"], 2),
                "alert_level": res["alert_level"],
                "intervention_recommended": res["intervention_recommended"],
            })
        except (TypeError, ValueError) as exc:
            errors.append(f"Baris {idx}: {exc}")

    return {
        "total": len(scored_rows),
        "errors": errors,
        "distribution": _summarize_counts(scored_rows),
        "rows": scored_rows,
    }


SAMPLE_CSV = """name,region,lat,lon,ndmi,cdd,distance_to_canal_meters,temperature_celsius
Blok A - Siak,Riau,0.65,102.02,0.34,2,180,29.0
Blok B - Pulang Pisau,Kalimantan Tengah,-2.78,114.22,0.05,19,90,37.0
Blok C - Merauke,Papua Selatan,-7.90,140.02,0.28,3,310,30.2
Blok D - OKI Timur,Sumatera Selatan,-3.22,105.55,0.08,14,120,36.2
Blok E - Kubu Raya,Kalimantan Barat,-0.40,109.40,0.38,1,600,28.4
"""


class WildfireHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _send_json(self, code: int, payload: Dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length > 0 else b"{}"
        return json.loads(raw.decode("utf-8"))

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path in ("/", "/index.html"):
            index_file = STATIC_DIR / "index.html"
            body = index_file.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/health":
            self._send_json(200, {"status": "ok"})
            return

        if path == "/api/zones":
            mode = qs.get("mode", qs.get("season", ["live"]))[0]
            if mode == "rainy":
                mode = "live"
            island = qs.get("island", ["all"])[0]
            force = qs.get("refresh", ["0"])[0] == "1"
            self._send_json(200, _zones_response(mode=mode, island=island, force_refresh=force))
            return

        if path == "/api/sample-csv":
            body = SAMPLE_CSV.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", 'attachment; filename="template_karhutla.csv"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        self._send_json(404, {"error": "Not found"})

    def do_POST(self) -> None:
        try:
            body = self._read_json()
        except Exception:
            self._send_json(400, {"error": "Invalid JSON body"})
            return

        if self.path == "/api/risk":
            try:
                res = _risk_breakdown(
                    ndmi=float(body.get("ndmi", 0.32)),
                    consecutive_dry_days=int(body.get("consecutive_dry_days", 2)),
                    distance_to_canal_meters=float(body.get("distance_to_canal_meters", 250.0)),
                    temperature_celsius=float(body.get("temperature_celsius", 29.0)),
                )
                self._send_json(200, res)
            except (TypeError, ValueError) as exc:
                self._send_json(400, {"error": str(exc)})
            return

        if self.path == "/api/indices":
            try:
                nir_pre = np.array([float(body.get("nir_pre", 0.50))])
                swir2_pre = np.array([float(body.get("swir2_pre", 0.12))])
                nir_post = np.array([float(body.get("nir_post", 0.30))])
                swir2_post = np.array([float(body.get("swir2_post", 0.40))])
                swir1 = np.array([float(body.get("swir1", 0.35))])
                ndmi = float(PeatlandFireIndices.calculate_ndmi(nir_post, swir1)[0])
                nbr_pre = float(PeatlandFireIndices.calculate_nbr(nir_pre, swir2_pre)[0])
                nbr_post = float(PeatlandFireIndices.calculate_nbr(nir_post, swir2_post)[0])
                dnbr = float(PeatlandFireIndices.calculate_dnbr(np.array([nbr_pre]), np.array([nbr_post]))[0])
                self._send_json(200, {
                    "ndmi": ndmi, "nbr_pre": nbr_pre, "nbr_post": nbr_post,
                    "dnbr": dnbr, "severity": _dnbr_severity(dnbr),
                })
            except (TypeError, ValueError) as exc:
                self._send_json(400, {"error": str(exc)})
            return

        if self.path == "/api/canal":
            try:
                dist = max(0.0, float(body.get("distance_m", 120.0)))
                curve = [{"d": d, "w": round(canal_vulnerability_weight(float(d)), 6)} for d in range(0, 1501, 50)]
                self._send_json(200, {"distance_m": dist, "weight": canal_vulnerability_weight(dist), "curve": curve})
            except (TypeError, ValueError) as exc:
                self._send_json(400, {"error": str(exc)})
            return

        if self.path == "/api/forecast":
            try:
                res = _forecast_response(
                    zone_id=body.get("zone_id"),
                    mode=str(body.get("mode", body.get("season", "live"))),
                    ndmi=float(body.get("ndmi", 0.34)),
                    cdd=int(body.get("cdd", 2)),
                    dist=float(body.get("distance_to_canal_meters", 140.0)),
                    temp=float(body.get("temperature_celsius", 29.0)),
                )
                self._send_json(200, res)
            except (TypeError, ValueError) as exc:
                self._send_json(400, {"error": str(exc)})
            return

        if self.path == "/api/batch":
            csv_text = body.get("csv_text")
            if isinstance(csv_text, str):
                raw_rows = list(csv.DictReader(io.StringIO(csv_text.strip())))
            elif isinstance(body.get("rows"), list):
                raw_rows = body["rows"]
            else:
                self._send_json(400, {"error": "Provide csv_text or rows"})
                return
            self._send_json(200, _score_batch_rows(raw_rows))
            return

        self._send_json(404, {"error": "Not found"})


def main() -> None:
    server = ThreadingHTTPServer((HOST, PORT), WildfireHandler)
    print(f"Nusantara Wildfire Early Warning running at http://{HOST}:{PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
