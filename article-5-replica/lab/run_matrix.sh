#!/usr/bin/env bash
# Run the Article 5 comparison: posting latency (always on the primary) while
#   B = no report running
#   X = heavy reports running through an Odoo WITHOUT db_replica_host (reports hit the primary)
#   Y = heavy reports running through an Odoo WITH db_replica_host    (reports hit the standby)
# Each scenario 3 times, interleaved, with CPU of both containers sampled every 2 s.
#
# usage: bash run_matrix.sh OUTDIR  (Odoo X on :8097, Odoo Y on :8098, both on database perf_repl_5m)
set -u
OUT=${1:?outdir}; mkdir -p "$OUT"
DB=perf_repl_5m; LOGIN=admin; PW=${ODOO_LOGIN_PASSWORD:-admin}
N_WRITES=${N_WRITES:-100}; THREADS=${THREADS:-2}; REPORT_SECONDS=${REPORT_SECONDS:-110}
cd "$(dirname "$0")"

sample_cpu() {  # $1 = file; runs until killed
  while true; do
    docker stats --no-stream --format '{{.Name}},{{.CPUPerc}}' perf_primary perf_standby \
      | sed "s/^/$(date +%s),/" >> "$1"
    sleep 2
  done
}

run() {  # $1 scenario, $2 round
  local s=$1 r=$2 tag="$1_r$2" url
  echo "== $tag start $(date +%T)"
  sample_cpu "$OUT/cpu_$tag.csv" & local cpu_pid=$!
  if [ "$s" != B ]; then
    [ "$s" = X ] && url=http://127.0.0.1:8097 || url=http://127.0.0.1:8098
    python run_report.py "$url" $DB $LOGIN "$PW" "$THREADS" "$REPORT_SECONDS" "$OUT/report_$tag.csv" \
      > "$OUT/report_$tag.txt" 2>&1 & local rep_pid=$!
    sleep 10   # let the reports get going before measuring writes
  fi
  # writes always go through the SAME Odoo as the reports (X or Y); B uses X
  [ "$s" = Y ] && url=http://127.0.0.1:8098 || url=http://127.0.0.1:8097
  python load_writes.py "$url" $DB $LOGIN "$PW" "$N_WRITES" "$OUT/writes_$tag.csv" | tee "$OUT/writes_$tag.txt"
  [ "$s" != B ] && wait $rep_pid && cat "$OUT/report_$tag.txt"
  kill $cpu_pid 2>/dev/null; wait $cpu_pid 2>/dev/null
  echo "== $tag end $(date +%T)"
  sleep 15   # let both clusters settle (checkpoint, replay) between runs
}

# warm both paths once (cache), not measured
python run_report.py http://127.0.0.1:8097 $DB $LOGIN "$PW" 1 20 /dev/null >/dev/null 2>&1
python run_report.py http://127.0.0.1:8098 $DB $LOGIN "$PW" 1 20 /dev/null >/dev/null 2>&1

for r in 1 2 3; do
  case $r in
    1) order="B X Y" ;;
    2) order="Y B X" ;;
    3) order="X Y B" ;;
  esac
  for s in $order; do run "$s" "$r"; done
done
echo "ALL DONE $(date +%T)"
