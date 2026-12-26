#!/usr/bin/env bash
# Runs the automated form of the scripts in docs/ACCEPTANCE.md on a new empty database (acceptance).  tools/acceptance.sh <env file>
set -euo pipefail
export MSYS_NO_PATHCONV=1
E="${1:?env file}"
cd "$(dirname "$0")/.."
T=/mos_inbound:.test_full_inbound_flow                                       # 1
T+=,/mos_inbound:.test_rejected_load_creates_no_receipt                      # 2
T+=,/mos_flows:.test_flow_b_receives_into_quarantine_then_releases_on_the_decision   # 3
T+=,/mos_flows:.test_flow_c_lab_opens_the_lot_and_the_receipt_follows        # 4
T+=,/mos_manufacturing:.test_milling_makes_batches_and_traces_back_to_the_delivery   # 5
T+=,/mos_sales:.test_order_inside_credit_confirms_and_delivers_and_invoices_at_the_weighed_quantity   # 6
T+=,/mos_sales:.test_exit_is_refused_until_the_delivery_is_dispatched        # 6
T+=,/mos_payables:.test_payment_flow_with_partial_payments_and_segregation_of_duties # 7
T+=,/mos_counts:.test_a_reviewer_approves_and_the_adjustment_follows         # 8
T+=,/mos_controls:.test_closed_period_refuses_documents                      # 9
T+=,/mos_controls:.test_only_the_general_manager_reopens_a_period            # 9
PW=$(grep MOS_DB_PASSWORD "$E" | cut -d= -f2)
docker compose --env-file "$E" up -d --wait db >/dev/null
docker compose --env-file "$E" exec -T -e PGPASSWORD="$PW" db psql -U odoo -d postgres -c "DROP DATABASE IF EXISTS acceptance" >/dev/null
LOG=$(mktemp)
docker compose --env-file "$E" run --rm -T odoo odoo -d acceptance -i mos_inbound,mos_flows,mos_manufacturing,mos_sales,mos_payables,mos_counts,mos_controls --test-tags "$T" --stop-after-init --no-http --without-demo=all >"$LOG" 2>&1 || { tail -40 "$LOG"; exit 1; }
grep -E "Starting Test|tests\.result|FAIL:|ERROR:" "$LOG" | sed 's/^.*odoo\./odoo./' 
grep -q "0 failed, 0 error(s) of 11 tests" "$LOG" || { echo "not all 11 acceptance tests ran and passed"; exit 1; }
