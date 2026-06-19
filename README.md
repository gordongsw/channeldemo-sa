# ChannelDemo · Service Assurance API

Mock B2B service-assurance backend for the ChannelDemo NOC Copilot demo.

Customers, services-to-sites mapping, tickets, SLA status (`/sla-status`),
customer lookup, impacted-customer joins. Acme Corp is Gold tier, breached
on two critical sites.

Imports `ran_telemetry_api` in-process for site-health data — that file is
included as a sibling so this repo is self-contained.

## Run locally
```
pip install -r requirements.txt
uvicorn main:app --reload --port 8001
```
Open http://localhost:8001/docs for Swagger.

## Deploy to Railway
1. Push this directory to a GitHub repo (separate from telemetry).
2. Railway → New Project → Deploy from GitHub repo → pick this repo.
3. Settings → Networking → Generate Domain. Note the public URL.
4. The OpenAPI spec is auto-served at `<public-url>/openapi.json`.
