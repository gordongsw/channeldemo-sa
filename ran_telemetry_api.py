"""
RAN / TelCo Telemetry API  —  P0 demo data + tool layer
========================================================

The grounding surface for the Analytics expert in the NOC Copilot P0 demo.
Synthetic but realistically shaped: 500 radio sites, 50/50 Ericsson/Huawei,
six regions, with KPIs (health derived from thresholds), alarms, inventory,
and time-series. Deterministic seed -> stable demos.

WHY FASTAPI: it auto-generates an OpenAPI spec at /openapi.json. That spec is
exactly what I² binds as a BYO REST / OpenAPI tool, so the Analytics expert can
call these endpoints with no glue code.

RUN
    pip install "fastapi" "uvicorn[standard]"
    uvicorn ran_telemetry_api:app --reload --port 8000
    # docs:    http://localhost:8000/docs
    # openapi: http://localhost:8000/openapi.json   <- register this in I²

DESIGN NOTE (carries the data-gate forward): "good/bad" is computed from KPIs
against thresholds, NOT from raw counters. That is deliberate — it models the
real production gate (RAN: KPIs + normalization; LLA: correlation). In a real
deploy this judgment comes from the customer's KPI layer; here it is baked in so
the demo shows the value, not the missing plumbing.
"""

from __future__ import annotations

import random
import math
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Optional

from fastapi import FastAPI, Query, HTTPException

SEED = 42
REGIONS = ["North", "South", "East", "West", "Central", "Coast"]
VENDORS = ["Ericsson", "Huawei"]
SITE_COUNT = 500

# --- KPI thresholds: the line between good / degraded / bad -------------------
# (higher is better unless noted). These encode "what's bad".
THRESHOLDS = {
    "rrc_setup_success_rate": {"unit": "%", "good": 99.0, "degraded": 97.0, "higher_better": True},
    "erab_drop_rate":         {"unit": "%", "good": 0.5,  "degraded": 1.5,  "higher_better": False},
    "dl_throughput_mbps":     {"unit": "Mbps", "good": 40.0, "degraded": 20.0, "higher_better": True},
    "availability":           {"unit": "%", "good": 99.9, "degraded": 99.0, "higher_better": True},
    "prb_utilization":        {"unit": "%", "good": 70.0, "degraded": 85.0, "higher_better": False},  # congestion
}

# Vendor-flavored alarm catalogues (illustrative, plausible).
ALARM_TYPES = {
    "Ericsson": ["Cell Down", "VSWR Out Of Range", "Transport Link Failure",
                 "RRU Communication Lost", "External Alarm"],
    "Huawei":   ["NE Is Disconnected", "Cell Unavailable", "RF Unit VSWR Threshold Crossed",
                 "Board Hardware Fault", "IP Path Fault"],
}
SEVERITIES = ["Critical", "Major", "Minor", "Warning"]


class Health(str, Enum):
    healthy = "healthy"
    degraded = "degraded"
    critical = "critical"


def _kpi_health(metric: str, value: float) -> Health:
    t = THRESHOLDS[metric]
    if t["higher_better"]:
        if value >= t["good"]:
            return Health.healthy
        if value >= t["degraded"]:
            return Health.degraded
        return Health.critical
    else:
        if value <= t["good"]:
            return Health.healthy
        if value <= t["degraded"]:
            return Health.degraded
        return Health.critical


def _roll_kpis(rng: random.Random, bias: float) -> dict:
    """bias in [0,1]: 0 = solidly healthy, ~0.4 = degraded, ~0.7+ = critical.
    Slopes are tuned so bias=0 sites sit comfortably above every threshold."""
    rrc = round(max(90.0, 100.0 - bias * 5.0 - rng.uniform(0, 0.4)), 2)
    drop = round(min(5.0, 0.15 + bias * 1.6 + rng.uniform(0, 0.15)), 3)
    thr = round(max(8.0, 52.0 - bias * 40 - rng.uniform(0, 4)), 1)
    avail = round(max(95.0, 100.0 - bias * 1.5 - rng.uniform(0, 0.08)), 3)
    prb = round(min(99.0, 48.0 + bias * 45 + rng.uniform(0, 8)), 1)
    return {
        "rrc_setup_success_rate": rrc,
        "erab_drop_rate": drop,
        "dl_throughput_mbps": thr,
        "availability": avail,
        "prb_utilization": prb,
    }


def _overall_health(kpis: dict, has_critical_alarm: bool) -> Health:
    if has_critical_alarm:
        return Health.critical
    states = [_kpi_health(m, v) for m, v in kpis.items()]
    if Health.critical in states:
        return Health.critical
    if Health.degraded in states:
        return Health.degraded
    return Health.healthy


def _build_population() -> tuple[list[dict], list[dict]]:
    rng = random.Random(SEED)
    sites, alarms = [], []
    now = datetime.now(timezone.utc)
    for i in range(SITE_COUNT):
        region = REGIONS[i % len(REGIONS)]
        vendor = VENDORS[i % 2]
        # Degradation is mostly driven by real events, so causes are genuine.
        huawei_fw = (vendor == "Huawei" and region in ("South", "Central"))
        west_grid = (region == "West")
        rr = rng.random()
        if huawei_fw and rr < 0.42:
            bias = rng.uniform(0.4, 0.85)      # firmware push
        elif west_grid and rr < 0.42:
            bias = rng.uniform(0.4, 0.80)      # grid outage
        elif rr < 0.05:
            bias = rng.uniform(0.35, 0.70)     # background, unexplained
        else:
            bias = 0.0
        kpis = _roll_kpis(rng, bias)

        site_alarms = []
        n_alarms = 0 if bias < 0.3 else rng.randint(1, 4 if bias > 0.6 else 2)
        for _ in range(n_alarms):
            sev = rng.choices(SEVERITIES, weights=[3, 4, 5, 4] if bias < 0.6 else [6, 5, 3, 2])[0]
            a = {
                "alarm_id": f"ALM-{len(alarms)+1:05d}",
                "site_id": f"SITE-{i+1:04d}",
                "region": region,
                "vendor": vendor,
                "severity": sev,
                "type": rng.choice(ALARM_TYPES[vendor]),
                "raised_at": (now - timedelta(minutes=rng.randint(5, 1440))).isoformat(),
            }
            alarms.append(a)
            site_alarms.append(a)

        has_crit = any(a["severity"] == "Critical" for a in site_alarms)
        health = _overall_health(kpis, has_crit)

        sites.append({
            "site_id": f"SITE-{i+1:04d}",
            "name": f"{region[:3].upper()}-{vendor[:3].upper()}-{i+1:04d}",
            "region": region,
            "vendor": vendor,
            "lat": round(34.0 + REGIONS.index(region) * 0.7 + rng.uniform(-0.3, 0.3), 4),
            "lon": round(-118.0 + (i % 25) * 0.15 + rng.uniform(-0.1, 0.1), 4),
            "health": health.value,
            "active_alarms": len(site_alarms),
            "critical_alarms": sum(1 for a in site_alarms if a["severity"] == "Critical"),
            "kpis": kpis,
            "_bias": round(bias, 3),  # internal, used for time-series shaping
        })
    return sites, alarms


SITES, ALARMS = _build_population()
SITES_BY_ID = {s["site_id"]: s for s in SITES}


# --- API ----------------------------------------------------------------------
app = FastAPI(
    title="RAN / TelCo Telemetry API",
    version="0.1.0",
    description="P0 demo grounding surface for the NOC Copilot Analytics expert. "
                "Register /openapi.json as a tool in I².",
)


def _public(site: dict) -> dict:
    return {k: v for k, v in site.items() if not k.startswith("_")}


@app.get("/", tags=["meta"])
def index():
    """Quick orientation for the agent / a human."""
    return {
        "service": "RAN / TelCo Telemetry API",
        "sites": len(SITES),
        "regions": REGIONS,
        "vendors": VENDORS,
        "kpi_thresholds": THRESHOLDS,
        "endpoints": ["/network/health", "/sites", "/sites/{site_id}", "/sites/worst",
                      "/alarms", "/kpis/timeseries", "/inventory"],
    }


@app.get("/network/health", tags=["health"])
def network_health(region: Optional[str] = None, vendor: Optional[str] = None):
    """Overall and per-region rollup of site health. The 'is the network good or bad' answer."""
    pool = [s for s in SITES
            if (region is None or s["region"] == region)
            and (vendor is None or s["vendor"] == vendor)]
    if not pool:
        raise HTTPException(404, "No sites match that filter.")

    def rollup(group):
        c = {"healthy": 0, "degraded": 0, "critical": 0}
        for s in group:
            c[s["health"]] += 1
        total = len(group)
        score = round(100 * (c["healthy"] + 0.5 * c["degraded"]) / total, 1) if total else 0.0
        return {"total": total, **c, "health_score": score}

    by_region = {r: rollup([s for s in pool if s["region"] == r])
                 for r in REGIONS if any(s["region"] == r for s in pool)}
    return {
        "filter": {"region": region, "vendor": vendor},
        "overall": rollup(pool),
        "by_region": by_region,
        "as_of": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/sites", tags=["sites"])
def list_sites(region: Optional[str] = None, vendor: Optional[str] = None,
               health: Optional[Health] = None, limit: int = Query(50, le=500)):
    """List sites with optional filters."""
    out = [s for s in SITES
           if (region is None or s["region"] == region)
           and (vendor is None or s["vendor"] == vendor)
           and (health is None or s["health"] == health.value)]
    return {"count": len(out), "sites": [_public(s) for s in out[:limit]]}


@app.get("/sites/worst", tags=["sites"])
def worst_sites(n: int = Query(10, le=100), region: Optional[str] = None,
                vendor: Optional[str] = None,
                metric: str = Query("composite",
                                    description="composite | rrc_setup_success_rate | erab_drop_rate "
                                                "| dl_throughput_mbps | availability | prb_utilization")):
    """The 'show me the worst sites' answer. metric=composite ranks by overall degradation."""
    pool = [s for s in SITES
            if (region is None or s["region"] == region)
            and (vendor is None or s["vendor"] == vendor)]
    if metric != "composite" and metric not in THRESHOLDS:
        raise HTTPException(400, f"Unknown metric '{metric}'.")

    def score(s):
        if metric == "composite":
            return s["_bias"] + 0.1 * s["critical_alarms"]
        v = s["kpis"][metric]
        return -v if THRESHOLDS[metric]["higher_better"] else v

    ranked = sorted(pool, key=score, reverse=True)[:n]
    return {"metric": metric, "region": region, "vendor": vendor,
            "sites": [_public(s) for s in ranked]}


@app.get("/sites/{site_id}", tags=["sites"])
def get_site(site_id: str):
    """Full detail for one site, including its active alarms."""
    s = SITES_BY_ID.get(site_id)
    if not s:
        raise HTTPException(404, f"No such site '{site_id}'.")
    site_alarms = [a for a in ALARMS if a["site_id"] == site_id]
    return {**_public(s), "alarms": site_alarms}


@app.get("/alarms", tags=["alarms"])
def list_alarms(region: Optional[str] = None, vendor: Optional[str] = None,
                severity: Optional[str] = None, site_id: Optional[str] = None,
                limit: int = Query(100, le=2000)):
    """Active alarms with filters. severity in Critical|Major|Minor|Warning."""
    if severity and severity not in SEVERITIES:
        raise HTTPException(400, f"severity must be one of {SEVERITIES}")
    out = [a for a in ALARMS
           if (region is None or a["region"] == region)
           and (vendor is None or a["vendor"] == vendor)
           and (severity is None or a["severity"] == severity)
           and (site_id is None or a["site_id"] == site_id)]
    summary = {sev: sum(1 for a in out if a["severity"] == sev) for sev in SEVERITIES}
    return {"count": len(out), "by_severity": summary, "alarms": out[:limit]}


@app.get("/kpis/timeseries", tags=["kpis"])
def kpi_timeseries(metric: str = Query("dl_throughput_mbps"),
                   site_id: Optional[str] = None, region: Optional[str] = None,
                   hours: int = Query(24, le=168)):
    """Hourly time-series for one KPI, for a site or a region average. Powers trend questions."""
    if metric not in THRESHOLDS:
        raise HTTPException(400, f"Unknown metric '{metric}'.")
    if site_id:
        sel = [SITES_BY_ID.get(site_id)]
        if sel[0] is None:
            raise HTTPException(404, f"No such site '{site_id}'.")
        label = site_id
    else:
        sel = [s for s in SITES if region is None or s["region"] == region]
        label = region or "all-regions"
    if not sel:
        raise HTTPException(404, "No sites match.")

    base_bias = sum(s["_bias"] for s in sel) / len(sel)
    base_val = sum(s["kpis"][metric] for s in sel) / len(sel)
    now = datetime.now(timezone.utc)
    rng = random.Random(hash((metric, label)) & 0xFFFF)
    points = []
    for h in range(hours, -1, -1):
        diurnal = 1 + 0.06 * math.sin((h / 24) * 2 * math.pi)  # mild daily swing
        noise = rng.uniform(-0.03, 0.03)
        val = base_val * diurnal * (1 + noise)
        points.append({"ts": (now - timedelta(hours=h)).isoformat(), "value": round(val, 3)})
    return {"metric": metric, "scope": label, "unit": THRESHOLDS[metric]["unit"],
            "avg_bias": round(base_bias, 3), "points": points}


@app.get("/inventory", tags=["inventory"])
def inventory(region: Optional[str] = None, vendor: Optional[str] = None,
              limit: int = Query(100, le=500)):
    """Site inventory / CM view: vendor, region, coordinates."""
    out = [{"site_id": s["site_id"], "name": s["name"], "region": s["region"],
            "vendor": s["vendor"], "lat": s["lat"], "lon": s["lon"]}
           for s in SITES
           if (region is None or s["region"] == region)
           and (vendor is None or s["vendor"] == vendor)]
    return {"count": len(out), "inventory": out[:limit]}


# --- Change & environmental events: the source the causal tool taps -----------
CHANGE_EVENTS = [
    {"event_id": "CHG-1012", "date": "2026-06-12", "vendor": "Huawei",
     "type": "firmware push", "regions": ["South", "Central"],
     "description": "RAN firmware 21.1.3 rolled to Huawei sites in South & Central"},
    {"event_id": "CHG-1009", "date": "2026-06-09", "vendor": "Ericsson",
     "type": "parameter change", "regions": ["North"],
     "description": "Ericsson cell-reselection parameters retuned in North"},
]
ENV_EVENTS = [
    {"event_id": "ENV-0421", "date": "2026-06-14", "region": "West",
     "type": "grid outage", "description": "Regional power-grid instability in West"},
]


def _attribute_cause(site: dict):
    """Best-guess common cause for a degraded/critical site (synthetic attribution)."""
    if site["health"] == "healthy":
        return None
    if site["vendor"] == "Huawei" and site["region"] in ("South", "Central"):
        return ("CHG-1012", "Huawei firmware push 21.1.3 (Jun 12 · South/Central)")
    if site["region"] == "West":
        return ("ENV-0421", "West grid outage (Jun 14)")
    return ("unexplained", "No correlated change or environmental event")


@app.get("/root-cause-patterns", tags=["patterns"])
def root_cause_patterns(min_health: str = Query("degraded", description="degraded | critical")):
    """THE EXTRA TOOL (v2 only). Correlates degraded/critical sites against change &
    environmental events to surface common causes — the causal layer the descriptive
    tools cannot provide. Bind ONLY in the v2 toolset; its absence is the honest T4 wall."""
    rank = {"healthy": 0, "degraded": 1, "critical": 2}
    floor = rank.get(min_health, 1)
    clusters: dict = {}
    for s in SITES:
        if rank[s["health"]] < floor:
            continue
        attr = _attribute_cause(s)
        if not attr:
            continue
        cid, label = attr
        c = clusters.setdefault(cid, {"cause_id": cid, "label": label, "site_count": 0,
                                      "regions": set(), "vendors": set(), "sample_sites": []})
        c["site_count"] += 1
        c["regions"].add(s["region"]); c["vendors"].add(s["vendor"])
        if len(c["sample_sites"]) < 5:
            c["sample_sites"].append(s["site_id"])
    out = []
    for c in clusters.values():
        ev = next((e for e in CHANGE_EVENTS + ENV_EVENTS if e["event_id"] == c["cause_id"]), None)
        out.append({**c, "regions": sorted(c["regions"]), "vendors": sorted(c["vendors"]), "evidence": ev})
    out.sort(key=lambda x: -x["site_count"])
    return {"clusters": out, "change_events": CHANGE_EVENTS, "env_events": ENV_EVENTS}
