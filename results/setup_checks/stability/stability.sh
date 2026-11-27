#!/usr/bin/env bash
# Repeats each workload five times at the final settings. Q17 and Q20 are left out
# of TPC-H because they are too slow with primary keys only.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../../.."
TPCH=q01,q02,q03,q04,q05,q06,q07,q08,q09,q10,q11,q12,q13,q14,q15,q16,q18,q19,q21,q22
./bench run --db tpch_sf10 --label stability --repeat 5 --queries "$TPCH"
./bench run --db job --label stability --repeat 5
./bench run --db tpch_sf30 --label stability --repeat 5 --queries "$TPCH"
