#!/bin/bash
set -euo pipefail
source /opt/rnd_pipeline/.env

echo "[1/4] Stopping service..."
systemctl stop rnd-pipeline 2>/dev/null || true

echo "[2/4] Wiping database..."
PGPASSWORD="${PG_PASSWORD}" psql \
"host=${PG_HOST} port=${PG_PORT} dbname=${PG_DBNAME} user=${PG_USER} sslmode=${PG_SSLMODE}" \
-c "DROP TABLE IF EXISTS experiment_impurities, experiment_materials, pipeline_runs, experiments CASCADE; DROP EXTENSION IF EXISTS vector CASCADE;"

echo "[3/4] Clearing files..."
rm -f /opt/rnd_pipeline/logs/*.log
rm -f /opt/rnd_pipeline/output/*.json
rm -f /opt/rnd_pipeline/data/processed/*.xlsx
rm -f /opt/rnd_pipeline/data/failed/*.xlsx
rm -f /opt/rnd_pipeline/data/inbox/*.xlsx 2>/dev/null || true

echo "[4/4] Creating schema and starting service..."
PGPASSWORD="${PG_PASSWORD}" psql \
"host=${PG_HOST} port=${PG_PORT} dbname=${PG_DBNAME} user=${PG_USER} sslmode=${PG_SSLMODE}" \
-f /opt/rnd_pipeline/schema.sql

systemctl start rnd-pipeline
sleep 2
systemctl status rnd-pipeline --no-pager | head -5

echo ""
echo "✓ Ready." 
echo "  Drop file via SFTP into: /opt/rnd_pipeline/data/inbox/"
echo "  Watch live: tail -f /opt/rnd_pipeline/logs/pipeline.log"
