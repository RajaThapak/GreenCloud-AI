# Render demo deployment

The root `render.yaml` defines a free-tier FastAPI service and PostgreSQL
database. Create the resources by connecting the GitHub repository to Render
as a Blueprint and selecting `render.yaml`.

The free tier is for demos only:

- The free PostgreSQL database expires after 30 days. Upgrade or back up and
  migrate it before then to retain user and workload records.
- The free API service can spin down when idle, so its first request may take
  about a minute.
- The API process runs the existing market-data collectors when
  `MARKET_DATA_COLLECTION_ENABLED=true`; on the free tier they stop while the
  service is asleep and run again after it wakes.
- Add `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` as Render secrets with
  only `pricing:GetProducts` and `ec2:DescribeSpotPriceHistory` permissions.
  Add `ELECTRICITYMAPS_TOKEN` as a Render secret for carbon data. Do not send
  these secrets in chat or commit them to the repository.
- Collection runs immediately after service startup, then every 5 minutes for
  Spot history, every 30 minutes for carbon data, and daily for On-Demand
  pricing. Initial estimates may take a short time to appear after startup.
- `CLOUD_PROVIDER` remains `fake`. No EC2 instances are launched.
- Estimates and history remain unavailable until the collectors have saved real
  market data. No sample market data is inserted by this deployment.

The API runs Alembic migrations during startup because Render does not support
pre-deploy commands on free web services. Do not scale this demo service to
multiple instances without moving migrations to a paid pre-deploy step.

After the Blueprint deploys, set the Netlify project's `VITE_API_BASE_URL`
environment variable to the new `https://<service>.onrender.com` URL and trigger
a new frontend deploy. The configured API CORS allowlist includes the current
Netlify production domain and localhost development.
