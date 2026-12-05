# Render demo deployment

The root `render.yaml` defines a free-tier FastAPI service, PostgreSQL database,
and private Key Value instance. Create the resources by connecting the GitHub
repository to Render as a Blueprint and selecting `render.yaml`.

The free tier is for demos only:

- The free PostgreSQL database expires after 30 days. Upgrade or back up and
  migrate it before then to retain user and workload records.
- The free API service can spin down when idle, so its first request may take
  about a minute.
- Free Key Value has no persistence. It is included for Celery configuration;
  this Blueprint does not run a background worker or scheduled market-data
  collectors.
- `CLOUD_PROVIDER` remains `fake`. No EC2 instances are launched.
- Spot, pricing, and carbon-history charts remain unavailable until real market
  data has been collected. No sample market data is inserted by this deployment.

The API runs Alembic migrations during startup because Render does not support
pre-deploy commands on free web services. Do not scale this demo service to
multiple instances without moving migrations to a paid pre-deploy step.

After the Blueprint deploys, set the Netlify project's `VITE_API_BASE_URL`
environment variable to the new `https://<service>.onrender.com` URL and trigger
a new frontend deploy. The configured API CORS allowlist includes the current
Netlify production domain and localhost development.
