#!/usr/bin/env python3
"""omlx observation analyzer.

Reads the live omlx server log (and optional host_mem.csv) and produces:
  - per-request metrics (completions, MTP, throttle, prefill)
  - decoded correlation of tok/s vs context length
  - anomaly flags

Usage: analyze.py --log /path/server.log [--mem host_mem.csv] [--since "2026-09-06"]
"""
import argparse, re, sys, collections, statistics

def iso_dt(s):
    return s

def parse_chat_completions(lines):
    """-> list of dicts: ts, tokens, dur_s, toks, prompt, finish"""
    out=[]
    rx=re.compile(r"Chat completion: model=(\S+), (\d+) tokens in ([0-9.]+)s \(([0-9.]+) tok/s\), prompt: (\d+), finish_reason=\w+")
    for ts,line in lines:
        m=rx.search(line)
        if m:
            out.append(dict(ts=ts, model=m.group(1), tokens=int(m.group(2)),
                          dur=float(m.group(3)), toks=float(m.group(4)),
                          prompt=int(m.group(5))))
    return out

def parse_mtp(lines):
    """-> list of dicts per MTP finish"""
    out=[]
    rx=re.compile(r"MTP\[(\d+)\] finish=\w+ tokens=(\d+) cycles=(\d+) tok/cycle=([0-9.]+) accept=(\d+)/(\d+) \(([0-9.]+)%\)")
    for ts,line in lines:
        m=rx.search(line)
        if m:
            out.append(dict(ts=ts, uid=int(m.group(1)), tokens=int(m.group(2)),
                          cycles=int(m.group(3)), tpc=float(m.group(4)),
                          acc=int(m.group(5)), accden=int(m.group(6)), accpct=float(m.group(7))))
    return out

def parse_throttle(lines):
    """-> list of dicts per throttle:delta line"""
    out=[]
    rx=re.compile(r"\[throttle:external\] (\S+) rid=(\S+) n=(\d+) kv_len=(\d+) delta=(-?[0-9.]+)MB static=([0-9.]+)MB overhead=([0-9.]+)MB debt=([0-9.]+)MB")
    for ts,line in lines:
        m=rx.search(line)
        if m:
            out.append(dict(ts=ts, model=m.group(1), rid=m.group(2), n=int(m.group(3)),
                          kv=int(m.group(4)), delta=float(m.group(5)), static=float(m.group(6)),
                          overhead=float(m.group(7)), debt=float(m.group(8))))
    return out

def parse_prefill(lines):
    """-> count of prefill path lines and any 'query=' sizes"""
    out=collections.Counter()
    for ts,line in lines:
        m=re.search(r"qwen4 QSA prefill path=(\S+) query=(\d+) kv_len=(\d+)", line)
        if m:
            out[(m.group(1), int(m.group(2)), int(m.group(3)))]+=1
    return out

def parse_ssd(lines):
    ones=[]; sizes=[]
    for ts,line in lines:
        m=re.search(r"Enqueued block for SSD cache write: (\S+).*size=([0-9.]+) MB", line)
        if m:
            ones.append(ts); sizes.append(float(m.group(2)))
    return ones, sizes

def parse_errors(lines):
    for ts,line in lines:
        if re.search(r"\b(ERROR|CRITICAL|WARNING)\b", line) and "DEBUG" not in line:
            pass
    return [ (ts,line) for ts,line in lines if re.search(r"\b(ERROR|CRITICAL)\b", line) ]

def load(path, since=None):
    lines=[]
    with open(path) as f:
        for line in f:
            m=re.match(r"^([0-9]{4}-[0-9]{2}-[0-9]{2} [0-9:]{8},\d+) - ", line)
            if not m: continue
            ts=m.group(1)
            if since and not ts.startswith(since): continue
            lines.append((ts,line.rstrip()))
    return lines

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--log", required=True)
    ap.add_argument("--mem")
    ap.add_argument("--since", default="2026-09-06")
    a=ap.parse_args()

    lines=load(a.log, a.since)
    comps=parse_chat_completions(lines)
    mtps=parse_mtp(lines)
    thrs=parse_throttle(lines)
    prefs=parse_prefill(lines)
    ssd_ts, ssd_sizes=parse_ssd(lines)
    errs=parse_errors(lines)

    print(f"=== omlx server analysis (since {a.since}) ===")
    print(f"lines matched: {len(lines)}")
    print(f"completions: {len(comps)}, MTP finishes: {len(mtps)}, throttle events: {len(thrs)}, prefill steps: {sum(prefs.values())}")
    print(f"SSD cache writes: {len(ssd_ts)}, total size: {sum(ssd_sizes):.0f} MB, avg {statistics.mean(ssd_sizes):.1f} MB" if ssd_sizes else "SSD writes: 0")

    # tok/s vs prompt correlation
    if len(comps)>=2:
        xs=[c['prompt'] for c in comps]; ys=[c['toks'] for c in comps]
        # pearson
        def pearson(x,y):
            n=len(x); mx=sum(x)/n; my=sum(y)/n
            num=sum((a-mx)*(b-my) for a,b in zip(x,y))
            dx=sum((a-mx)**2 for a in x)**0.5; dy=sum((b-my)**2 for b in y)**0.5
            return num/(dx*dy) if dx*dy else 0
        print(f"\n--- tok/s vs prompt context ---")
        print(f"prompt min={min(xs)} max={max(xs)} mean={sum(xs)/len(xs):.0f}")
        print(f"tok/s  min={min(ys)} max={max(ys)} mean={sum(ys)/len(ys):.1f}")
        print(f"pearson(tok/s, prompt) = {pearson(xs,ys):.3f}")
        # bucket by prompt
        buckets=collections.defaultdict(list)
        for c in comps:
            b=int(c['prompt']//20000)*20000
            buckets[b].append(c['toks'])
        print("--- tok/s by prompt bucket ---")
        for b in sorted(buckets):
            v=buckets[b]
            print(f"  prompt {b:>6}-{b+20000:<6}: n={len(v):2d} mean_tok/s={sum(v)/len(v):5.1f} min={min(v):5.1f} max={max(v):5.1f}")

    if thrs:
        pos=[t for t in thrs if t['delta']>0]
        neg=[t for t in thrs if t['delta']<0]
        print(f"\n--- throttle ---")
        print(f"total={len(thrs)} positive_delta(grow)={len(pos)} negative_delta(shrunk)={len(neg)}")
        print(f"overhead value: max={max(t['overhead'] for t in thrs):.0f}MB first-seen set={set(t['overhead'] for t in thrs[:5])}")
        print(f"debt seen: max={max(t['debt'] for t in thrs):.0f}MB")
        # sample the largest positive deltas
        biggest=sorted(pos,key=lambda t:-t['delta'])[:4]
        for t in biggest:
            print(f"  GROW: {t['ts']} kv={t['kv']} delta={t['delta']:+.0f}MB static={t['static']:.0f}MB")

    if mtps:
        accs=[m['accpct'] for m in mtps]
        tpcs=[m['tpc'] for m in mtps]
        print(f"\n--- MTP (speculative decode) ---")
        print(f"accept%: mean={statistics.mean(accs):.1f} min={min(accs):.1f} max={max(accs):.1f}")
        print(f"tok/cycle: mean={statistics.mean(tpcs):.2f} min={min(tpcs):.2f} max={max(tpcs):.2f}")

    if prefs:
        paths=collections.Counter({k[0]:v for k,v in prefs.items()})
        print(f"\n--- prefill paths ---")
        for p,c in paths.most_common():
            print(f"  {p}: {c}")
        # largest single query chunk
        # group by path, max query
        print("  max single query size per path:")
        byp=collections.defaultdict(list)
        for (p,q,kv),c in prefs.items():
            byp[p].append((q,kv))
        for p,v in byp.items():
            print(f"    {p}: max query={max(q for q,_ in v)}")

    if errs:
        print(f"\n--- ERRORS/CRITICAL ({len(errs)}) ---")
        for ts,line in errs[:10]:
            print(f"  {ts} {line[:200]}")
    else:
        print("\n--- no ERROR/CRITICAL lines ---")

    # total time span
    if comps:
        print(f"\ncompletions span: {comps[0]['ts']} -> {comps[-1]['ts']}")

if __name__=="__main__":
    main()
