#!/bin/bash
# Run this ONCE after first successful data load (needs 591+ rows)

source /opt/rnd_pipeline/.env

echo "Creating IVFFlat vector index..."
PGPASSWORD="${PG_PASSWORD}" psql \
"host=${PG_HOST} port=${PG_PORT} dbname=${PG_DBNAME} user=${PG_USER} sslmode=${PG_SSLMODE}" \
-c "CREATE INDEX IF NOT EXISTS idx_exp_vector ON experiments USING ivfflat (narrative_vector vector_cosine_ops) WITH (lists = 100);"

echo "✓ Vector index created"
echo "Verify:"
PGPASSWORD="${PG_PASSWORD}" psql \
"host=${PG_HOST} port=${PG_PORT} dbname=${PG_DBNAME} user=${PG_USER} sslmode=${PG_SSLMODE}" \
-c "SELECT indexname FROM pg_indexes WHERE tablename='experiments' AND indexname='idx_exp_vector';"

