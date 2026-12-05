"""Who and which stats are matchup-proof: how much each player's per-minute output follows the
opponent's defense-by-position factor (leave-one-game-out), with a split-half check of whether
the player differences are real. python scripts/matchup_proof.py (from the repo root)."""
import sys, math, statistics as st, datetime as dt, pathlib, collections, random
sys.path.insert(0, 'scripts'); import nightly as N
players, team_games, allowed = N.load_history(pathlib.Path('data'), dt.date.today() + dt.timedelta(days=1))
STATS = ['PTS','REB','AST','3PM']
# opponent allowed per (pos,stat) per game, leave-one-game-out, relative to league
tot = collections.defaultdict(lambda: collections.defaultdict(float)); cnt = collections.Counter()
for team, games in allowed.items():
    cnt[team] = len(games)
    for gid, d in games.items():
        for k, v in d.items(): tot[team][k] += v
lg = {}
for pos in 'GFC':
    for s in STATS:
        lg[(pos,s)] = st.mean(tot[t][(pos,s)]/cnt[t] for t in tot)
def opp_f(opp, gid, pos, s):
    n = cnt[opp] - 1
    if n < 5: return None
    v = (tot[opp][(pos,s)] - allowed[opp][gid].get((pos,s),0.0)) / n
    return v / lg[(pos,s)]
obs = collections.defaultdict(list)   # (pid,s) -> list of (x, y, date)
for pid, p in players.items():
    gs = [g for g in p['games'] if g['MIN'] >= 15 and g['opp']]
    if len(gs) < 12: continue
    for s in STATS:
        S = sum(g[s] for g in gs); M = sum(g['MIN'] for g in gs)
        for g in gs:
            base = (S - g[s]) / (M - g['MIN'])   # his rate in his other games
            f = opp_f(g['opp'], g['gid'], g['pos'], s)
            if f is None: continue
            e = base * g['MIN']
            obs[(pid,s)].append((e*(f-1), g[s]-e, g['date']))
def beta(o):
    sxx = sum(x*x for x,_,_ in o); return sum(x*y for x,y,_ in o)/sxx if sxx else None, sxx
print('players with 12+ games of 15+ min:', len({k[0] for k in obs}))
info = {pid: (p['name'], st.mean(g['PTS'] for g in p['games']), p['games'][-1]['pos']) for pid,p in players.items()}
for s in STATS:
    allo = [t for (pid,ss),o in obs.items() if ss==s for t in o]
    b,_ = beta(allo)
    # reliability: odd/even split
    pairs=[]
    for (pid,ss),o in obs.items():
        if ss!=s or len(o)<16: continue
        o=sorted(o,key=lambda t:t[2]); b1,_=beta(o[0::2]); b2,_=beta(o[1::2])
        if b1 is not None and b2 is not None: pairs.append((b1,b2))
    xs,ys=zip(*pairs); r=st.correlation(xs,ys)
    # groups
    grp=collections.defaultdict(list)
    for (pid,ss),o in obs.items():
        if ss!=s: continue
        nm,ppg,pos=info[pid]
        grp['stars 18+ ppg' if ppg>=18 else ('10-18 ppg' if ppg>=10 else 'under 10 ppg')]+=o
        grp['pos '+pos]+=o
    print(f"\n{s}: league follow-through {b:.2f} (1 = player moves fully with the defense, 0 = no effect); "
          f"split-half reliability of player sensitivity r={r:.2f} over {len(pairs)} players")
    print('   ' + ' | '.join(f"{k}: {beta(v)[0]:.2f}" for k,v in sorted(grp.items())))
    # player ranking, shrunk toward league b by reliability-based weight
    rows=[]
    for (pid,ss),o in obs.items():
        if ss!=s or len(o)<15: continue
        bi,sxx=beta(o)
        if bi is None: continue
        # sampling variance of bi
        res=[y-bi*x for x,y,_ in o]; var=st.pvariance(res)/sxx if sxx else 9
        rows.append((pid,bi,var,len(o)))
    # empirical Bayes: true spread tau2 = var(bi) - mean(var)
    tau2=max(1e-6, st.pvariance([r[1] for r in rows]) - st.mean(r[2] for r in rows))
    out=[]
    for pid,bi,var,n in rows:
        w=tau2/(tau2+var); sh=b+w*(bi-b); se=math.sqrt(1/(1/tau2+1/var))
        out.append((sh,se,bi,n,pid))
    print(f"   true spread of sensitivity across players (sd) ~ {math.sqrt(tau2):.2f}")
    out.sort()
    print('   most matchup-proof (shrunk β, raw β, games):', '; '.join(f"{info[p][0]} {sh:.2f} ({bi:.2f}, {n})" for sh,se,bi,n,p in out[:8]))
    print('   most matchup-sensitive:', '; '.join(f"{info[p][0]} {sh:.2f} ({bi:.2f}, {n})" for sh,se,bi,n,p in out[-5:]))
