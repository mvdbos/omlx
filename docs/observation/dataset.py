#!/usr/bin/env python3
"""Build per-request dataset from omlx server.log.

Emits JSON lines (one per Chat completion) with the immediately-preceding
MTP finish stats, and prints the key correlations. Writes
docs/observation/data/requests.jsonl for reuse.
"""
import re, sys, json, argparse

LOG = "/Users/matthijs/.omlx/logs/server.log"
OUT = "/Users/matthijs/Projects/oMLX/docs/observation/data/requests.jsonl"
# Default cutoff: start of the monitored pi session (2026-09-06T09:29:32Z
# = 11:29:32 local). Data before that came from an older omlx runtime.
DEFAULT_SINCE = "2026-09-06 11:29:32"

ap = argparse.ArgumentParser()
ap.add_argument("log", nargs="?", default=LOG)
ap.add_argument("--since", default=DEFAULT_SINCE, help="include only log lines at/after this timestamp prefix")
ap.add_argument("--out", default=OUT)
a = ap.parse_args()
LOG, OUT, SINCE = a.log, a.out, a.since

comp_rx = re.compile(r"Chat completion: model=(\S+), (\d+) tokens in ([0-9.]+)s \(([0-9.]+) tok/s\), prompt: (\d+)")
mtp_rx  = re.compile(r"MTP\[(\d+)\] finish=\w+ tokens=(\d+) cycles=(\d+) tok/cycle=([0-9.]+) accept=(\d+)/(\d+) \(([0-9.]+)%\).*timing\[backbone=([0-9.]+)ms")

def pear(x, y):
    n = len(x)
    mx = sum(x)/n; my = sum(y)/n
    num = sum((a-mx)*(b-my) for a,b in zip(x,y))
    d = (sum((a-mx)**2 for a in x) * sum((b-my)**2 for b in y)) ** 0.5
    return num/d if d else 0

last = None
rows = []
with open(LOG) as f:
    for line in f:
        if SINCE and line[:19] < SINCE:
            continue
        m = mtp_rx.search(line)
        if m:
            last = dict(uid=int(m.group(1)), tokens=int(m.group(2)),
                        cycles=int(m.group(3)), tpc=float(m.group(4)),
                        acc=int(m.group(5)), accden=int(m.group(6)),
                        accpct=float(m.group(7)), backbone=float(m.group(8)))
        c = comp_rx.search(line)
        if c:
            rows.append(dict(ts=line[:23], model=c.group(1), tokens=int(c.group(2)),
                             dur=float(c.group(3)), toks=float(c.group(4)),
                             prompt=int(c.group(5)), mtp=last))

with open(OUT, 'w') as f:
    for r in rows: f.write(json.dumps(r)+"\n")

xs = [r['prompt'] for r in rows]; ys = [r['toks'] for r in rows]
print(f"requests: {len(rows)}")
print(f"tok/s: min={min(ys):.2f} max={max(ys):.2f} mean={sum(ys)/len(ys):.2f}")
print(f"prompt: min={min(xs)} max={max(xs)} mean={sum(xs)/len(xs):.0f}")
print(f"corr(tok/s, prompt) = {pear(xs,ys):.3f}")

# bucket
import collections
bk = collections.defaultdict(list)
for r in rows:
    bk[int(r['prompt']//20000)*20000].append(r['toks'])
print("\nbucket(prompt) -> tok/s")
for b in sorted(bk):
    v=bk[b]
    print(f"  {b:>6}-{b+20000:<6} n={len(v):2d} mean={sum(v)/len(v):5.1f} min={min(v):5.1f} max={max(v):5.1f}")

# MTP correlation (where mtp present)
rowsm = [r for r in rows if r['mtp'] and r['tokens']>20]
if rowsm:
    px=[r['prompt'] for r in rowsm]; pa=[r['mtp']['accpct'] for r in rowsm]; pt=[r['mtp']['tpc'] for r in rowsm]
    print(f"\nMTP-enabled requests: {len(rowsm)}")
    print(f"corr(acc%, prompt) = {pear(px,pa):.3f}")
    print(f"corr(tok/cycle, prompt) = {pear(px,pt):.3f}")
    # bucketed accept
    bk2 = collections.defaultdict(list)
    for r in rowsm:
        bk2[int(r['prompt']//20000)*20000].append(r['mtp']['accpct'])
    for b in sorted(bk2):
        v=bk2[b]
        print(f"  {b:>6}-{b+20000:<6} n={len(v):2d} mean_acc={sum(v)/len(v):5.1f}")
