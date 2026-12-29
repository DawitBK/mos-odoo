#!/usr/bin/env bash
# Upgrades every installed MOS addon after the code changed: back up, upgrade, restart.  A new field or view that is not upgraded
# breaks every page that reads the changed table.
#   tools/upgrade.sh <env file> <backup dir> [database, default mos]
set -euo pipefail
export MSYS_NO_PATHCONV=1
E="${1:?env file}"; OUT="${2:?backup directory}"; DB="${3:-mos}"
cd "$(dirname "$0")/.."
node tools/backup.mjs backup --mos-env "$E" --out "$OUT" --db "$DB"
PW=$(grep MOS_DB_PASSWORD "$E" | cut -d= -f2)
MODS=$(docker compose --env-file "$E" exec -T -e PGPASSWORD="$PW" db psql -U odoo -d "$DB" -tAc "SELECT string_agg(name, ',') FROM ir_module_module WHERE state = 'installed' AND name LIKE 'mos\_%'")
docker compose --env-file "$E" run --rm -T odoo odoo -d "$DB" -u "$MODS" --stop-after-init --no-http
docker compose --env-file "$E" restart odoo
node tools/backup.mjs verify --mos-env "$E" --out "$OUT" --db "$DB"
echo "upgraded $DB"
