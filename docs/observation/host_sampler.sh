#!/bin/bash
# Continuous host-memory sampler for omlx observation.
# Records RSS of omlx-server, system load, vm_stat memory pressure, swap.
# Appends one CSV row per sample to docs/observation/data/host_mem.csv
# Usage: host_sampler.sh <interval_seconds>   (default 15)
INTERVAL="${1:-15}"
OUT="/Users/matthijs/Projects/oMLX/docs/observation/data/host_mem.csv"
LOG="/Users/matthijs/Projects/oMLX/docs/observation/data/host_mem_sampler.log"
PIDFILE="/Users/matthijs/Projects/oMLX/docs/observation/data/host_sampler.pid"

if [ ! -f "$OUT" ]; then
  echo "epoch_ms,isot,omlx_rss_mb,omlx_cpu_pct,load1,load5,load15,free_pct,pageins,decomp,swap_used_mb" > "$OUT"
fi
echo $$ > "$PIDFILE"

while true; do
  ts=$(date +%s%3N)
  iso=$(date -Iseconds)
  pid=$(pgrep -f "omlx-server" | head -1)
  if [ -n "$pid" ]; then
    rss_kb=$(ps -o rss= -p "$pid" | tr -d ' ')
    cpu=$(ps -o %cpu= -p "$pid" | tr -d ' ')
  else
    rss_kb=""; cpu=""
  fi
  rss_mb=$(( ${rss_kb:-0} / 1024 ))
  load=$(uptime | grep -oE 'load averages: [0-9.]+ [0-9.]+ [0-9.]+')
  l1=$(echo "$load" | awk '{print $3}'); l5=$(echo "$load" | awk '{print $4}'); l15=$(echo "$load" | awk '{print $5}')
  free_pct=$(memory_pressure 2>/dev/null | grep -oE "free percentage: [0-9]+" | grep -oE "[0-9]+")
  pageins=$(vm_stat | grep "Pageins:" | grep -oE "[0-9]+")
  decomp=$(vm_stat | grep "Decompressions:" | grep -oE "[0-9]+")
  swap_mb=$(sysctl vm.swapusage 2>/dev/null | grep -oE "used = [0-9.]+M" | grep -oE "[0-9.]+")
  echo "$ts,$iso,${rss_mb},${cpu},${l1},${l5},${l15},${free_pct},${pageins},${decomp},${swap_mb}" >> "$OUT"
  sleep "$INTERVAL"
done
