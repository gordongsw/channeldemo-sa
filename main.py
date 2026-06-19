"""
Service-Assurance API  —  P0 service-assurance + the T5 "extra tool"
====================================================================

Powers two things in the NOC Copilot P0 demo:
  1. Tier 2-3 (service assurance): B2B customers, services/circuits riding real
     sites, tickets, and SLA-credit computation.
  2. Tier 5 (the new capability): GET /impacted-customers — joins each customer's
     sites with live site health from the telemetry API. THIS endpoint is the
     "one extra tool": it exists in the v2 toolset and is absent from v1, so the
     agent genuinely can't answer the customer-impact question until the build.

It joins to ran_telemetry_api in-process (both files sit together), so the health
data is the same the monitoring side shows. Run the telemetry file's data; this
imports it.

RUN
    pip install "fastapi" "uvicorn[standard]"
    uvicorn service_assurance_api:app --reload --port 8001
    # openapi: http://localhost:8001/openapi.json   <- register in I²
    # v1 toolset: bind every path EXCEPT /impacted-customers
    # v2 toolset: bind /impacted-customers as well  (that is the whole diff)
"""

from __future__ import annotations
import random
from datetime import datetime, timedelta, timezone
from typing import Optional
from fastapi import FastAPI, HTTPException, Query

# In-process join to the monitoring data (same dir).
from ran_telemetry_api import SITES, SITES_BY_ID  # noqa: E402

SEED = 7
TIERS = {"Platinum": 99.95, "Gold": 99.9, "Silver": 99.5}
CUSTOMER_NAMES = [
    "Acme Corp", "Northwind Logistics", "Vertex Health", "Helios Bank",
    "Cascade Retail", "Orion Media", "Summit Manufacturing", "Delta Freight",
    "Pinnacle Energy", "Beacon Insurance", "Atlas Foods", "Cobalt Mining",
    "Sterling Hotels", "Meridian Telecom", "Quantum Labs", "Harbor Shipping",
    "Ironwood Construction", "Lumina Retail", "Nexus Pharma", "Crestline Auto",
    "Sable Finance", "Verde Agriculture", "Polaris Aviation", "Granite Legal",
    "Tideway Ports", "Emberline Utilities", "Solace Care", "Vantage Realty",
    "Brightwater Foods", "Keystone Defense",
]


def _build():
    rng = random.Random(SEED)
    site_ids = list(SITES_BY_ID.keys())
    customers, tickets = [], []
    for i, name in enumerate(CUSTOMER_NAMES):
        tier = rng.choices(list(TIERS), weights=[2, 4, 5])[0]
        n_sites = rng.randint(1, 4)
        sites = rng.sample(site_ids, n_sites)
        services = [{
            "service_id": f"SVC-{i+1:03d}-{j+1}",
            "type": rng.choice(["Dedicated Internet", "MPLS VPN", "SIP Trunk", "Private 5G"]),
            "site_id": sites[j % len(sites)],
            "status": "active",
        } for j in range(rng.randint(1, n_sites))]
        customers.append({
            "customer_id": f"CUST-{i+1:03d}",
            "name": name,
            "tier": tier,
            "sla_uptime_pct": TIERS[tier],
            "sites": sites,
            "services": services,
        })
        # a few open tickets, biased to higher tiers
        for _ in range(rng.choice([0, 0, 1, 1, 2])):
            sev = rng.choice(["P1", "P2", "P3"])
            tickets.append({
                "ticket_id": f"TKT-{len(tickets)+1:05d}",
                "customer_id": f"CUST-{i+1:03d}",
                "priority": sev,
                "status": rng.choice(["open", "in_progress"]),
                "sla_breached": sev == "P1" and rng.random() < 0.5,
                "opened_at": (datetime.now(timezone.utc) - timedelta(hours=rng.randint(1, 72))).isoformat(),
                "summary": rng.choice(["Service degraded", "Intermittent outage",
                                       "Latency above SLA", "Total loss of service"]),
            })

    # Demo punch: put Acme (Platinum) on at least one currently-critical site.
    crit = next((s["site_id"] for s in SITES if s["health"] == "critical"), None)
    if crit and crit not in customers[0]["sites"]:
        customers[0]["sites"].append(crit)
        customers[0]["services"].append({
            "service_id": "SVC-001-X", "type": "Private 5G",
            "site_id": crit, "status": "active",
        })
    return customers, {c["customer_id"]: c for c in customers}, tickets


CUSTOMERS, CUST_BY_ID, TICKETS = _build()

app = FastAPI(
    title="Service-Assurance API",
    version="0.1.0",
    description="P0 service-assurance surface + the customer-impact join. "
                "Bind /impacted-customers only in the v2 toolset.",
)


@app.get("/customers", tags=["customers"])
def list_customers(tier: Optional[str] = None):
    """List B2B customers, optionally by tier (Platinum|Gold|Silver)."""
    out = [c for c in CUSTOMERS if tier is None or c["tier"] == tier]
    return {"count": len(out),
            "customers": [{k: c[k] for k in ("customer_id", "name", "tier", "sla_uptime_pct")} for c in out]}


@app.get("/customers/{customer_id}", tags=["customers"])
def get_customer(customer_id: str):
    """Full customer detail: tier, SLA, services, the sites they ride, open tickets."""
    c = CUST_BY_ID.get(customer_id)
    if not c:
        raise HTTPException(404, f"No such customer '{customer_id}'.")
    open_t = [t for t in TICKETS if t["customer_id"] == customer_id]
    return {**c, "tickets": open_t}


@app.get("/customers/by-name/{name}", tags=["customers"])
def get_customer_by_name(name: str):
    """Lookup by (case-insensitive, partial) name — for natural chat like 'Acme'."""
    matches = [c for c in CUSTOMERS if name.lower() in c["name"].lower()]
    if not matches:
        raise HTTPException(404, f"No customer matching '{name}'.")
    return get_customer(matches[0]["customer_id"])


@app.get("/customers/{customer_id}/sla-status", tags=["sla"])
def sla_status(customer_id: str):
    """Compute SLA standing and the credit owed if breached. The T3 specialist uses this;
    the actual credit issue stays a human-approved action in I²."""
    c = CUST_BY_ID.get(customer_id)
    if not c:
        raise HTTPException(404, f"No such customer '{customer_id}'.")
    # crude demo model: availability of the worst site they ride vs their SLA
    site_avails = [SITES_BY_ID[s]["kpis"]["availability"] for s in c["sites"] if s in SITES_BY_ID]
    worst = min(site_avails) if site_avails else 100.0
    breached = worst < c["sla_uptime_pct"]
    # credit = 5% of notional monthly fee per 0.1% below SLA, capped at 30%
    gap = max(0.0, c["sla_uptime_pct"] - worst)
    credit_pct = min(30.0, round(gap / 0.1 * 5, 1))
    return {
        "customer_id": customer_id, "name": c["name"], "tier": c["tier"],
        "sla_uptime_pct": c["sla_uptime_pct"], "measured_worst_site_availability": round(worst, 3),
        "sla_breached": breached, "recommended_credit_pct": credit_pct if breached else 0.0,
    }


@app.get("/tickets", tags=["tickets"])
def list_tickets(customer_id: Optional[str] = None, priority: Optional[str] = None,
                 breached_only: bool = False):
    """Open tickets, with filters."""
    out = [t for t in TICKETS
           if (customer_id is None or t["customer_id"] == customer_id)
           and (priority is None or t["priority"] == priority)
           and (not breached_only or t["sla_breached"])]
    return {"count": len(out), "tickets": out}


@app.get("/impacted-customers", tags=["impact"])
def impacted_customers(min_health: str = Query("degraded",
                       description="include customers riding sites at this health or worse: degraded | critical")):
    """THE EXTRA TOOL (v2 only). Join: which B2B customers are riding degraded/critical
    sites right now. Bind this ONLY in the v2 toolset — its absence in v1 is what makes
    the agent honestly say 'I can't do that yet'."""
    rank = {"healthy": 0, "degraded": 1, "critical": 2}
    floor = rank.get(min_health, 1)
    rows = []
    for c in CUSTOMERS:
        bad = []
        for sid in c["sites"]:
            s = SITES_BY_ID.get(sid)
            if s and rank[s["health"]] >= floor:
                bad.append({"site_id": sid, "region": s["region"],
                            "health": s["health"], "active_alarms": s["active_alarms"]})
        if bad:
            worst = max(rank[b["health"]] for b in bad)
            rows.append({
                "customer_id": c["customer_id"], "name": c["name"], "tier": c["tier"],
                "sla_uptime_pct": c["sla_uptime_pct"],
                "impacted_sites": bad,
                "worst_health": [k for k, v in rank.items() if v == worst][0],
            })
    # platinum + critical first
    tier_w = {"Platinum": 0, "Gold": 1, "Silver": 2}
    rows.sort(key=lambda r: (tier_w[r["tier"]], -rank[r["worst_health"]]))
    return {"count": len(rows), "min_health": min_health, "impacted_customers": rows}
