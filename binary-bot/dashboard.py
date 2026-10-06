"""Dashboard for the paper simulator.

Organised around the only question that matters: is accuracy above the
payout hurdle? Everything else is either status (is it alive, what is open)
or diagnosis (which hours, pairs and sessions earn their place, and what
latency is costing).
"""
import json
import os

from flask import Flask, Response, jsonify

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, "state")
PORT = 8766

app = Flask(__name__)


try:
    from signals import PAYOUT
except ImportError:
    PAYOUT = 0.80
STAKE = 10.0
# 2026-10-05 12:30 UTC: the watchlist became Quotex's real instruments and
# payout_for() started reading the live per-instrument payout table.
REAL_PAYOUT_FROM_MS = 1791203400000


def _load_all():
    try:
        with open(os.path.join(STATE, "summary.json"), encoding="utf-8") as f:
            summary = json.load(f)
    except (OSError, ValueError):
        summary = {}
    # EVERY settled trade, from the archives as well as the live file.
    # Archiving on a config change keeps the headline stats honest, but it
    # would also make the history vanish from this list -- and the list
    # exists precisely to show the whole record, not the current era.
    # Each row is tagged with the era it came from.
    import glob
    trades = []
    files = sorted(glob.glob(os.path.join(STATE, "archive", "*.jsonl")))
    live = os.path.join(STATE, "trades.jsonl")
    if os.path.exists(live):
        files.append(live)
    seen = set()
    for path in files:
        era = ("live" if path == live
               else os.path.basename(path)[:-6].split("_", 3)[-1])
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    if not line.strip():
                        continue
                    try:
                        t = json.loads(line)
                    except ValueError:
                        continue
                    if t.get("result") not in ("WIN", "LOSS"):
                        continue
                    key = (t.get("decided_at"), t.get("symbol"),
                           t.get("direction"))
                    if key in seen:
                        continue
                    seen.add(key)
                    t["era"] = era
                    # Legacy rows stored the P&L of whatever flat payout
                    # was configured when they settled (0.80, 0.92, even
                    # 0.68), so they are re-scored at the current PAYOUT to
                    # put them on one scale.
                    #
                    # Rows from REAL_PAYOUT_FROM_MS onward are different:
                    # they carry the payout Quotex was actually granting
                    # that instrument at that moment -- EURUSD at 91%, not
                    # a flat 80%. Flattening those would be a new error,
                    # not consistency, so their stored payout is kept and a
                    # winning EURUSD shows +9.10 rather than +8.00.
                    pay = t.get("payout")
                    if (t.get("decided_at") or 0) >= REAL_PAYOUT_FROM_MS                             and pay:
                        t["pnl"] = (STAKE * pay if t["result"] == "WIN"
                                    else -STAKE)
                    else:
                        t["pnl"] = (STAKE * PAYOUT if t["result"] == "WIN"
                                    else -STAKE)
                    trades.append(t)
        except OSError:
            continue
    for t in trades:
        t["venue"] = "paper"
    # Quotex fills join the same table but are NOT re-scored above: they
    # carry a real profit at the payout the broker actually granted, and
    # overwriting that with STAKE*PAYOUT would throw away the one number
    # the simulator cannot produce. They stay out of summary.json too --
    # the headline accuracy gauge is the paper test, and most Quotex rows
    # so far are OTC, which was measured to be a random walk.
    qx_rows, qx_sum = [], {}
    try:
        import qxlink
        qx_rows = qxlink.quotex_trades()
        qx_sum = qxlink.quotex_summary(qx_rows)
    except Exception as exc:
        qx_sum = {"error": str(exc)[:120]}
    trades += qx_rows
    trades.sort(key=lambda t: t.get("decided_at") or 0)
    slim = [{k: t.get(k) for k in
             ("settled_at", "symbol", "timeframe", "expiry_bars",
              "direction", "rsi", "settled_on", "decision_price",
              "settle_price", "result", "lag_flipped", "pnl", "era",
              "venue", "payout", "stake", "otc")}
            for t in trades]
    return {"summary": summary, "trades": slim, "trade_count": len(slim),
            "quotex": qx_sum, "paper_count": len(slim) - len(qx_rows)}


@app.route("/api/state")
def api_state():
    """Light: summary only. Polled every 3s."""
    d = _load_all()
    return jsonify({"summary": d["summary"],
                    "trade_count": d["trade_count"],
                    "paper_count": d["paper_count"],
                    "quotex": d["quotex"]})


@app.route("/api/trades")
def api_trades():
    """Heavy: the whole history. Fetched once a minute."""
    d = _load_all()
    return jsonify({"trades": d["trades"], "trade_count": d["trade_count"]})


PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Binary Paper Test</title>
<link rel="icon" href="data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'><text y='80' font-size='80'>&#127919;</text></svg>">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;800&family=JetBrains+Mono:wght@400;600;700&display=swap" rel="stylesheet">
<style>
:root{
  --bg:#0a0e14; --panel:#10161f; --panel2:#141c27; --line:#1e2836;
  --txt:#e8edf4; --dim:#8293a8; --faint:#4a586c;
  --green:#2ee6a8; --red:#ff5c7a; --amber:#f5b544; --blue:#5b9dff;
}
*{box-sizing:border-box;margin:0;padding:0}
html{color-scheme:dark}
body{background:var(--bg);color:var(--txt);
  font:14px/1.55 Inter,system-ui,-apple-system,sans-serif;
  -webkit-font-smoothing:antialiased;padding:0 0 48px}
.mono{font-family:'JetBrains Mono',ui-monospace,monospace;
  font-variant-numeric:tabular-nums}
.wrap{max-width:1120px;margin:0 auto;padding:0 24px}

header{border-bottom:1px solid var(--line);padding:18px 0 16px;margin-bottom:22px}
.htop{display:flex;align-items:center;gap:13px;flex-wrap:wrap}
.logo{display:flex;align-items:center;gap:10px;font-weight:800;font-size:16px;
  letter-spacing:-.02em}
.logo .g{width:30px;height:30px;border-radius:9px;display:grid;place-items:center;
  font-size:15px;background:linear-gradient(135deg,#15304a,#0f2740);
  border:1px solid #21425f}
.pill{display:inline-flex;align-items:center;gap:7px;font-size:12px;font-weight:600;
  padding:4px 12px;border-radius:99px;border:1px solid var(--line);
  background:var(--panel);color:var(--dim)}
.pill .dot{width:7px;height:7px;border-radius:50%;background:var(--faint)}
.pill.ok{color:var(--green);border-color:rgba(46,230,168,.28)}
.pill.ok .dot{background:var(--green);animation:pulse 2s infinite}
.pill.bad{color:var(--red);border-color:rgba(255,92,122,.35)}
.pill.bad .dot{background:var(--red)}
@keyframes pulse{0%{box-shadow:0 0 0 0 rgba(46,230,168,.5)}70%{box-shadow:0 0 0 6px rgba(46,230,168,0)}}
.sim{margin-left:auto;font-size:11.5px;font-weight:700;color:var(--amber);
  border:1px solid rgba(245,181,68,.32);background:rgba(245,181,68,.07);
  padding:5px 13px;border-radius:99px;letter-spacing:.03em}
.hsub{color:var(--faint);font-size:12.5px;margin-top:9px}

.hero{background:linear-gradient(160deg,#12202f,#101724);
  border:1px solid #22394f;border-radius:16px;padding:20px 24px;margin-bottom:16px;
  display:grid;grid-template-columns:minmax(210px,1fr) 2fr;gap:26px;align-items:center}
@media(max-width:760px){.hero{grid-template-columns:1fr}}
.hero .lab{font-size:10.5px;font-weight:600;letter-spacing:.09em;
  text-transform:uppercase;color:var(--faint)}
.hero .big{font-size:44px;font-weight:800;letter-spacing:-.03em;line-height:1.05;
  margin-top:3px}
.hero .note{font-size:12.5px;color:var(--dim);margin-top:5px}
.gauge{position:relative;height:12px;background:var(--panel2);border-radius:7px;
  overflow:hidden;margin-top:10px;border:1px solid var(--line)}
.gauge i{display:block;height:100%;border-radius:7px;transition:width .4s}
.gauge u{position:absolute;top:-4px;bottom:-4px;width:2px;background:var(--amber)}
.glabels{display:flex;justify-content:space-between;font-size:11px;
  color:var(--faint);margin-top:6px}
.mini{display:grid;grid-template-columns:repeat(auto-fit,minmax(104px,1fr));gap:11px}
.m{background:rgba(255,255,255,.02);border:1px solid var(--line);border-radius:11px;
  padding:10px 12px}
.m .k{font-size:10px;font-weight:600;letter-spacing:.07em;text-transform:uppercase;
  color:var(--faint)}
.m .v{font-size:18px;font-weight:700;margin-top:2px}
.up{color:var(--green)}.down{color:var(--red)}.flat{color:var(--dim)}

.grid2{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin-bottom:14px}
@media(max-width:860px){.grid2{grid-template-columns:1fr}}
.card{background:var(--panel);border:1px solid var(--line);border-radius:14px;
  padding:15px 18px;margin-bottom:14px}
.card h2{font-size:11px;font-weight:700;letter-spacing:.09em;text-transform:uppercase;
  color:var(--dim);margin-bottom:11px;display:flex;align-items:baseline;gap:9px}
.card h2 .hint{font-weight:400;text-transform:none;letter-spacing:0;
  color:var(--faint);font-size:11.5px}

.tabs{display:flex;gap:5px;margin-bottom:13px;flex-wrap:wrap}
.tab{font-size:12px;font-weight:600;padding:6px 13px;border-radius:8px;cursor:pointer;
  border:1px solid var(--line);background:var(--panel2);color:var(--dim);
  user-select:none}
.tab:hover{color:var(--txt)}
.tab.on{background:rgba(91,157,255,.13);border-color:rgba(91,157,255,.4);
  color:var(--blue)}
.pane{display:none}.pane.on{display:block}

.scroll{overflow-x:auto}
.scrolly{max-height:460px;overflow-y:auto;overflow-x:auto;
         border:1px solid var(--line);border-radius:6px}
.scrolly table{margin:0}
.scrolly thead th{position:sticky;top:0;background:var(--card);
                  z-index:2;box-shadow:0 1px 0 var(--line)}
.scrolly::-webkit-scrollbar{width:10px;height:10px}
.scrolly::-webkit-scrollbar-thumb{background:var(--line);border-radius:5px}
.scrolly::-webkit-scrollbar-thumb:hover{background:var(--dim)}
table{width:100%;border-collapse:collapse}
th{text-align:left;font-size:10px;font-weight:600;letter-spacing:.07em;
  text-transform:uppercase;color:var(--faint);padding:6px 9px;
  border-bottom:1px solid var(--line);white-space:nowrap}
td{padding:7px 9px;font-size:13px;border-bottom:1px solid rgba(30,40,54,.5)}
tr:last-child td{border-bottom:none}
tbody tr:hover td{background:rgba(91,157,255,.03)}
td.num,th.num{text-align:right}
.badge{display:inline-block;font-size:10px;font-weight:700;padding:2px 8px;
  border-radius:5px;letter-spacing:.03em}
.CALL{color:var(--green);background:rgba(46,230,168,.12)}
.PUT{color:var(--red);background:rgba(255,92,122,.12)}
.WIN{color:var(--green);font-weight:700}
.LOSS{color:var(--red);font-weight:700}
.thin{color:var(--amber);font-size:10.5px;font-weight:600}
.tag{font-size:11px;padding:1px 7px;border-radius:5px;background:var(--panel2);
  border:1px solid var(--line);color:var(--dim)}
.tag.v{color:var(--green);border-color:rgba(46,230,168,.3)}
.bar{height:6px;background:var(--panel2);border-radius:4px;overflow:hidden;
  position:relative;min-width:70px}
.bar i{display:block;height:100%}
.bar u{position:absolute;top:-3px;bottom:-3px;width:2px;background:var(--amber)}
.empty{color:var(--faint);text-align:center;padding:20px 10px;font-size:13px}
.foot{color:var(--faint);font-size:11.5px;margin-top:10px;line-height:1.5}
</style></head><body>

<header><div class="wrap">
  <div class="htop">
    <div class="logo"><div class="g">&#127919;</div>Binary paper test</div>
    <span class="pill" id="hb"><span class="dot"></span><span id="hbtxt">connecting</span></span>
    <span class="sim">SIMULATION &middot; NO ORDERS PLACED</span>
  </div>
  <div class="hsub" id="hsub"></div>
</div></header>

<div class="wrap">
  <div class="hero">
    <div>
      <div class="lab">Accuracy vs payout hurdle</div>
      <div class="big mono" id="heroAcc">&mdash;</div>
      <div class="note" id="heroNote">waiting for the first settled trade</div>
      <div class="gauge"><i id="gaugeFill" style="width:0"></i><u id="gaugeMark"></u></div>
      <div class="glabels"><span>0%</span><span id="gaugeHurdle">hurdle</span><span>100%</span></div>
    </div>
    <div class="mini" id="mini"></div>
  </div>

  <div class="grid2">
    <div class="card"><h2>Live watch <span class="hint">fires outside RSI 30&ndash;70</span></h2>
      <div class="scroll" id="watch"></div></div>
    <div class="card"><h2>Open now <span class="hint">awaiting expiry</span></h2>
      <div class="scroll" id="open"></div></div>
  </div>

  <div class="card">
    <h2>Where the edge lives <span class="hint">all hours are traded; this shows which earn it</span></h2>
    <div class="tabs" id="tabs"></div>
    <div class="pane on scroll" id="p-session"></div>
    <div class="pane scroll" id="p-hour"></div>
    <div class="pane scroll" id="p-market"></div>
    <div class="pane scroll" id="p-tier"></div>
    <div class="pane scroll" id="p-latency"></div>
  </div>

  <div class="card"><h2>Quotex &mdash; real fills on the demo account
      <span class="hint">broker payouts, not re-scored</span></h2>
    <div id="qx"></div></div>

  <div class="card"><h2>All settled trades <span id="tcount" style="color:var(--faint);font-weight:400"></span></h2><div class="scrolly" id="trades"></div></div>
</div>

<script>
const $=id=>document.getElementById(id);
const pct=x=>(x*100).toFixed(1)+'%';
const sgn=x=>((x>=0?'+':'')+(x*100).toFixed(1)+'%');
const mny=x=>(x<0?'-$':'$')+Math.abs(x).toFixed(2);
const ts=t=>new Date(t).toLocaleTimeString([],{hour:'2-digit',minute:'2-digit',second:'2-digit'});
const SESS=[['Asian','00-07'],['London','07-12'],['Overlap','12-16'],['NY','16-21'],['Late','21-24']];
let NEED=0.556;

const TABS=[['session','By session'],['hour','By hour'],['market','By pair'],
            ['tier','Validated vs regime'],['latency','Latency cost']];
$('tabs').innerHTML=TABS.map(([k,l],i)=>
  '<div class="tab'+(i===0?' on':'')+'" data-k="'+k+'">'+l+'</div>').join('');
$('tabs').addEventListener('click',function(e){
  const t=e.target.closest('.tab'); if(!t) return;
  document.querySelectorAll('.tab').forEach(x=>x.classList.toggle('on',x===t));
  TABS.forEach(([k])=>$('p-'+k).classList.toggle('on',k===t.dataset.k));
});

function bar(acc){
  const w=Math.min(100,acc*100);
  return '<div class="bar"><i style="width:'+w+'%;background:'+
    (acc>=NEED?'var(--green)':'var(--red)')+'"></i>'+
    '<u style="left:'+(NEED*100)+'%"></u></div>';
}
const HEAD='<tr><th>bucket</th><th class="num">trades</th><th class="num">accuracy</th>'+
  '<th class="num">vs hurdle</th><th class="num">P&amp;L</th><th>hurdle marker</th></tr>';

function perfRows(obj,order,thin,labeller){
  const keys=order||Object.keys(obj).sort();
  return keys.map(function(k){
    const b=obj[k];
    const lbl=labeller?labeller(k):k;
    if(!b) return '<tr><td>'+lbl+'</td><td colspan="5" '+
      'style="color:var(--faint);font-size:12px">no trades yet</td></tr>';
    const e=b.accuracy-NEED;
    return '<tr><td>'+lbl+'</td>'+
      '<td class="num mono">'+b.n+(b.n<thin?' <span class="thin">thin</span>':'')+'</td>'+
      '<td class="num mono '+(b.accuracy>=NEED?'up':'down')+'">'+pct(b.accuracy)+'</td>'+
      '<td class="num mono '+(e>=0?'up':'down')+'">'+sgn(e)+'</td>'+
      '<td class="num mono '+(b.pnl>=0?'up':'down')+'">'+mny(b.pnl)+'</td>'+
      '<td style="width:26%">'+bar(b.accuracy)+'</td></tr>';
  }).join('');
}

async function loadTrades(){
  try{
    const r=await fetch('/api/trades');
    window.__allTrades=(await r.json()).trades||[];
    drawTrades();
  }catch(e){}
}
async function refresh(){
  let d;
  try{ d=await (await fetch('/api/state')).json(); }
  catch(e){ $('hb').className='pill bad'; $('hbtxt').textContent='cannot reach backend'; return; }
  const s=d.summary||{}, o=s.overall||{};
  drawQx(d.quotex);
  const payout=s.payout||0.8; NEED=1/(1+payout);
  const age=(Date.now()-(s.updated||0))/1000;
  const live=s.updated&&age<60;
  $('hb').className='pill '+(s.updated?(live?'ok':'bad'):'');
  $('hbtxt').textContent=s.updated
    ? (live?'backend alive · '+age.toFixed(0)+'s ago'
           :'STALE · no update for '+Math.round(age/60)+' min')
    : 'waiting for first write';
  $('hsub').textContent='payout '+pct(payout)+' · stake $'+(s.stake||0).toFixed(0)+
    ' · breakeven accuracy '+pct(NEED)+' · a win pays '+pct(payout)+', a loss costs 100%';
  $('gaugeHurdle').textContent='hurdle '+pct(NEED);
  $('gaugeMark').style.left=(NEED*100)+'%';

  const n=o.settled||0, acc=o.accuracy||0, edge=acc-NEED;
  $('heroAcc').innerHTML=n?'<span class="'+(acc>=NEED?'up':'down')+'">'+pct(acc)+'</span>':'&mdash;';
  $('heroNote').innerHTML=n
    ? (acc>=NEED
        ? '<span class="up">'+sgn(edge)+' above the hurdle</span> &mdash; profitable at this payout'
        : '<span class="down">'+sgn(edge)+' below the hurdle</span> &mdash; losing at this payout')
      + (n<200?' · <span style="color:var(--amber)">only '+n+' trades, needs 200+ to mean anything</span>':'')
    : 'waiting for the first settled trade';
  $('gaugeFill').style.width=(n?Math.min(100,acc*100):0)+'%';
  $('gaugeFill').style.background=acc>=NEED?'var(--green)':'var(--red)';

  const L=s.latency||{};
  $('mini').innerHTML=
    '<div class="m"><div class="k">Settled</div><div class="v mono">'+n+'</div></div>'+
    '<div class="m"><div class="k">Wins</div><div class="v mono">'+(o.wins||0)+'</div></div>'+
    '<div class="m"><div class="k">Paper P&amp;L</div><div class="v mono '+((o.pnl||0)>=0?'up':'down')+'">'+(n?mny(o.pnl||0):'—')+'</div></div>'+
    '<div class="m"><div class="k">Open</div><div class="v mono">'+((s.open||[]).length)+'</div></div>'+
    '<div class="m"><div class="k">Avg lag</div><div class="v mono">'+(L.avg_lag_ms!=null&&L.n?L.avg_lag_ms+'ms':'—')+'</div></div>';

  const wl=s.watching||[];
  $('watch').innerHTML=wl.length?'<table><thead>'+
    '<tr><th>market</th><th>tier</th><th class="num">RSI</th><th>state</th></tr></thead><tbody>'+
    wl.map(function(w){const hot=w.state&&w.state!=='waiting'&&w.state!=='no data';
    return '<tr><td class="mono">'+w.key+'</td>'+
      '<td><span class="tag '+(w.tier==='validated'?'v':'')+'">'+
        (w.tier==='validated'?'validated':'regime')+'</span></td>'+
      '<td class="num mono">'+(w.rsi===null?'—':w.rsi)+'</td>'+
      '<td class="'+(hot?'up':'')+'">'+(hot?'<b>'+w.state+'</b>':'waiting')+'</td></tr>';}).join('')+
    '</tbody></table><div class="foot">All five trade around the clock. "waiting" means RSI '+
    'sits inside 30&ndash;70, not that anything is broken.</div>'
    :'<div class="empty">backend has not reported yet</div>';

  const op=s.open||[];
  $('open').innerHTML=op.length?'<table><thead>'+
    '<tr><th>market</th><th>dir</th><th class="num">RSI</th><th class="num">fill</th><th class="num">expires</th></tr></thead><tbody>'+
    op.map(t=>'<tr><td class="mono">'+t.symbol+'</td>'+
      '<td><span class="badge '+t.direction+'">'+t.direction+'</span></td>'+
      '<td class="num mono">'+(t.rsi==null?'<span style="color:var(--faint)">&mdash;</span>':t.rsi)+'</td>'+
      '<td class="num mono">'+(t.entry_price||t.decision_price||0).toFixed(5)+'</td>'+
      '<td class="num mono">'+ts(t.expiry_at)+'</td></tr>').join('')+'</tbody></table>'
    :'<div class="empty">nothing open &mdash; waiting for an RSI extreme</div>';

  const bs=s.by_session||{};
  $('p-session').innerHTML=Object.keys(bs).length
    ?'<table><thead>'+HEAD+'</thead><tbody>'+perfRows(bs,SESS.map(x=>x[0]),30,
        k=>k+' <span style="color:var(--faint)" class="mono">'+
           ((SESS.find(x=>x[0]===k)||['',''])[1])+' UTC</span>')+'</tbody></table>'
    :'<div class="empty">no settled trades yet</div>';

  const bh=s.by_hour||{};
  const hkeys=[...Array(24).keys()].map(String);
  $('p-hour').innerHTML=Object.keys(bh).length
    ?'<table><thead>'+HEAD+'</thead><tbody>'+perfRows(bh,hkeys,20,
        k=>String(k).padStart(2,'0')+':00')+'</tbody></table>'+
      '<div class="foot">Each hour collects roughly 5 trades a day, so hourly numbers need '+
      'about a week before they are worth acting on. Thin buckets are flagged.</div>'
    :'<div class="empty">no settled trades yet &mdash; fills in hour by hour</div>';

  const bm=s.by_market||{};
  $('p-market').innerHTML=Object.keys(bm).length
    ?'<table><thead>'+HEAD+'</thead><tbody>'+perfRows(bm,null,25)+'</tbody></table>'
    :'<div class="empty">no settled trades yet</div>';

  const bt=s.by_tier||{};
  $('p-tier').innerHTML=Object.keys(bt).length
    ?'<table><thead>'+HEAD+'</thead><tbody>'+perfRows(bt,['validated','regime_dependent'],25,
        k=>k==='validated'
          ?'validated <span style="color:var(--faint)">(cleared both halves)</span>'
          :'regime-dependent <span style="color:var(--faint)">(recent half only)</span>')+
      '</tbody></table><div class="foot">If both hold near the hurdle, the mean-reverting '+
      'regime is durable. If regime-dependent collapses while validated holds, those four '+
      'were never an edge.</div>'
    :'<div class="empty">no settled trades yet</div>';

  $('p-latency').innerHTML=(L.n)?'<table><thead>'+
    '<tr><th>measure</th><th class="num">value</th><th>meaning</th></tr></thead><tbody>'+
    '<tr><td>average detection lag</td><td class="num mono">'+(L.avg_lag_ms||0)+' ms</td>'+
      '<td style="color:var(--dim)">candle close to our actual fill</td></tr>'+
    '<tr><td>accuracy at an instant fill</td><td class="num mono">'+pct(L.ideal_accuracy||0)+'</td>'+
      '<td style="color:var(--dim)">what a backtest would claim</td></tr>'+
    '<tr><td>accuracy at our real fill</td><td class="num mono '+((L.real_accuracy||0)>=NEED?'up':'down')+'">'+pct(L.real_accuracy||0)+'</td>'+
      '<td style="color:var(--dim)">what we actually got</td></tr>'+
    '<tr><td>cost of the delay</td><td class="num mono '+((L.cost||0)>0?'down':'up')+'">'+sgn(-(L.cost||0))+'</td>'+
      '<td style="color:var(--dim)">accuracy lost to latency</td></tr>'+
    '<tr><td>trades the lag flipped</td><td class="num mono">'+(L.flipped||0)+' of '+L.n+'</td>'+
      '<td style="color:var(--dim)">won at the close, lost at our fill (or the reverse)</td></tr>'+
    '</tbody></table>'
    :'<div class="empty">no settled trades yet &mdash; this is the number that kills most binary backtests</div>';

}

function drawQx(q){
  const el=$('qx'); if(!el) return;
  if(!q || q.error){ el.innerHTML='<div class="empty">'+
    (q&&q.error?('importer: '+q.error):'no Quotex record yet')+'</div>'; return; }
  const a=q.all||{}, r=q.real_only||{};
  if(!a.trades){ el.innerHTML='<div class="empty">no Quotex fills recorded yet</div>';
    return; }
  function blk(label,b,note){
    if(!b||!b.trades) return '<tr><td>'+label+'</td>'+
      '<td colspan="4" class="thin" style="color:var(--faint)">'+note+'</td></tr>';
    const over=b.accuracy>=b.hurdle;
    return '<tr><td>'+label+'</td>'+
      '<td class="num mono">'+b.trades+'</td>'+
      '<td class="num mono '+(over?'up':'down')+'">'+(b.accuracy*100).toFixed(1)+'%</td>'+
      '<td class="num mono" style="color:var(--dim)">'+(b.hurdle*100).toFixed(1)+'%'+
      ' <span class="thin">@'+(b.avg_payout*100).toFixed(0)+'%</span></td>'+
      '<td class="num mono '+(b.pnl>=0?'up':'down')+'">'+mny(b.pnl)+'</td></tr>';
  }
  el.innerHTML='<table><thead><tr><th>set</th><th class="num">trades</th>'+
    '<th class="num">accuracy</th><th class="num">hurdle</th>'+
    '<th class="num">P&amp;L</th></tr></thead><tbody>'+
    blk('real markets',r,'none yet — nothing has qualified at 80%+')+
    blk('all incl. OTC',a,'')+
    '</tbody></table>'+
    '<div class="note" style="margin-top:8px">'+
      (q.otc_count||0)+' OTC rows appear in the record below but are kept out '+
      'of <b>real markets</b>, because OTC was measured to be a random walk. '+
      q.with_rsi+' of '+a.trades+' joined to a logged RSI signal.'+
    '</div>';
}

function drawTrades(){
  const tr=(window.__allTrades||[]).slice().reverse();
  $('tcount').textContent = tr.length ? '('+tr.length.toLocaleString()+
      ' — newest first, scroll for all)' : '';
  $('trades').innerHTML=tr.length?'<table><thead>'+
    '<tr><th>settled</th><th>market</th><th>dir</th><th class="num">RSI</th>'+
    '<th class="num">fill</th><th class="num">exit</th><th>result</th>'+'<th class="num">P&amp;L</th><th>venue</th><th>era</th></tr></thead><tbody>'+
    tr.map(t=>'<tr><td class="mono" style="color:var(--dim)">'+ts(t.settled_at)+'</td>'+
      '<td class="mono">'+t.symbol+' <span style="color:var(--faint)">'+t.timeframe+'/'+t.expiry_bars+'</span></td>'+
      '<td><span class="badge '+t.direction+'">'+t.direction+'</span></td>'+
      '<td class="num mono">'+(t.rsi==null?'<span style="color:var(--faint)">&mdash;</span>':t.rsi)+'</td>'+
      '<td class="num mono">'+(t.settled_on||t.decision_price||0).toFixed(5)+'</td>'+
      '<td class="num mono">'+(t.settle_price||0).toFixed(5)+'</td>'+
      '<td class="'+t.result+'">'+t.result+(t.lag_flipped?' <span class="thin">lag</span>':'')+'</td>'+
      '<td class="num mono '+(t.pnl>=0?'up':'down')+'">'+mny(t.pnl)+'</td>'+
      '<td class="thin">'+(t.venue==='quotex'
        ? '<span class="badge PUT" style="background:rgba(91,157,255,.14);'+
          'color:var(--blue);border-color:rgba(91,157,255,.3)">QUOTEX'+
          (t.otc?' OTC':'')+'</span>'
        : '<span style="color:var(--faint)">paper</span>')+'</td>'+
      '<td class="thin" style="color:var(--faint)">'+(t.era||'')+'</td></tr>').join('')+
    '</tbody></table>'
    :'<div class="empty">no settled trades yet</div>';
}
refresh();setInterval(refresh,3000);
loadTrades();setInterval(loadTrades,60000);
</script></body></html>"""


@app.route("/")
def index():
    return Response(PAGE, mimetype="text/html")


if __name__ == "__main__":
    app.run(port=PORT, use_reloader=False)
