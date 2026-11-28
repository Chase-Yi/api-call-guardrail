#!/usr/bin/env python3
"""
guardrail_dashboard -- local, offline monitoring dashboard for API call volume and cost.

Data sources
------------
1. recost local telemetry  : ``$RECOST_LOCAL_DIR/*.jsonl`` (default ``~/.recost/local-telemetry/``)
   One JSON object per line, protocolVersion 1.0::

       {"protocolVersion":"1.0","environment":"run:<run_id>",...,
        "metrics":[{"provider":"...","endpoint":"...","requestCount":12,
                    "estimatedCostCents":24.0,...}]}

2. guardrail run artifacts : ``<repo>/.api-guardrail/runs/<run_id>/{approval,actual,manifest,runtime,breach}.json``
3. guardrail price catalog : ``<repo>/.api-guardrail/pricing.json``

Everything runs on 127.0.0.1, no external assets, no CDN, no telemetry of its own.

Usage
-----
    python scripts/guardrail_dashboard.py --run-id run-20261128101500
    python scripts/guardrail_dashboard.py --port 8787 --no-open
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
import guardrail as G  # type: ignore  # noqa: E402

DEFAULT_PORT = 8787
IDLE_TIMEOUT = 600.0   # seconds without a request before the panel stops itself (0 = never)
BYE_GRACE = 4.0        # seconds to wait after the page says it is closing

INDEX_HTML = r"""<!DOCTYPE html>
<html lang="en" data-theme="dark">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>API cost guardrail</title>
<style>
  :root{
    --bg:#0a0a0b; --bg2:#141011; --panel:#231f20; --panel2:#1a1617;
    --line:rgba(0,246,255,.13); --line2:rgba(0,246,255,.28);
    --fg:#f2fafb; --fg2:#a0a0a0; --fg3:#6f7175;
    --accent:#00f6ff; --accent2:#00fff0; --accent3:#76cdd8;
    --ok:#00f6ff; --warn:#ffb020; --bad:#ff4d6d;
    --glow:0 0 22px rgba(0,246,255,.35);
    --glass-blur:blur(24px) saturate(170%);
    --glass-line:rgba(255,255,255,.14);
    --glass-shadow:inset 0 1px 0 rgba(255,255,255,.22), inset 0 -1px 0 rgba(255,255,255,.05),
                   0 20px 50px rgba(0,0,0,.45), 0 0 40px rgba(0,246,255,.05);
    --mono:ui-monospace,SFMono-Regular,"SF Mono",Menlo,Consolas,"Liberation Mono",monospace;
  }
  *{box-sizing:border-box}
  body{margin:0;background:
         radial-gradient(980px 460px at 10% -12%, rgba(0,246,255,.13), transparent 62%),
         radial-gradient(760px 420px at 92% -6%, rgba(0,255,240,.08), transparent 64%),
         linear-gradient(180deg,#0c0b0c 0%,var(--bg) 60%);
       color:var(--fg);font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;
       min-height:100vh;padding:22px 26px 60px;position:relative;overflow-x:hidden}
  body::before{content:"";position:fixed;inset:0;pointer-events:none;z-index:0;
       background-image:linear-gradient(rgba(0,246,255,.045) 1px,transparent 1px),
                        linear-gradient(90deg,rgba(0,246,255,.045) 1px,transparent 1px);
       background-size:46px 46px;
       -webkit-mask-image:radial-gradient(1100px 560px at 50% -4%,#000 0%,transparent 76%);
       mask-image:radial-gradient(1100px 560px at 50% -4%,#000 0%,transparent 76%)}
  body>*{position:relative;z-index:1}
  h1{font-size:19px;margin:0;letter-spacing:.3px;font-weight:650}
  .sub{color:var(--fg2);font-size:12.5px;margin-top:3px}
  header{display:flex;justify-content:space-between;align-items:flex-start;gap:20px;
         flex-wrap:wrap;padding:16px 20px;margin-bottom:20px;border-radius:20px;
         background:
           radial-gradient(130% 120% at 6% -40%, rgba(255,255,255,.16), transparent 48%),
           linear-gradient(160deg, rgba(255,255,255,.06), rgba(20,16,17,.58));
         border:1px solid var(--glass-line);
         -webkit-backdrop-filter:var(--glass-blur);backdrop-filter:var(--glass-blur);
         box-shadow:var(--glass-shadow);position:relative;overflow:hidden}
  header::after{content:"";position:absolute;left:12%;right:12%;top:0;height:1px;
         background:linear-gradient(90deg,transparent,rgba(255,255,255,.65),transparent);
         opacity:.5;pointer-events:none}
  .brand{display:flex;gap:12px;align-items:center}
  .brandmark{width:26px;height:26px;border-radius:7px;display:grid;place-items:center;flex:none;
         background:linear-gradient(140deg,var(--accent2),var(--accent) 55%,#0e6d72);
         box-shadow:0 0 18px rgba(0,246,255,.45);color:#04211f;font-weight:800;font-size:13px;
         font-family:var(--mono)}
  .dot{width:9px;height:9px;border-radius:50%;background:var(--accent2);
       box-shadow:0 0 0 4px rgba(0,246,255,.14), 0 0 14px rgba(0,246,255,.6)}
  .dot.live{animation:pulse 2s infinite}
  @keyframes pulse{0%,100%{opacity:1;box-shadow:0 0 0 4px rgba(0,246,255,.14),0 0 14px rgba(0,246,255,.6)}
                   50%{opacity:.45;box-shadow:0 0 0 7px rgba(0,246,255,.06),0 0 6px rgba(0,246,255,.25)}}
  select,button{background:linear-gradient(180deg,rgba(255,255,255,.12),rgba(255,255,255,.03));
        -webkit-backdrop-filter:blur(14px) saturate(160%);backdrop-filter:blur(14px) saturate(160%);
        color:var(--fg);border:1px solid rgba(255,255,255,.18);
        border-radius:12px;padding:7px 12px;font-size:13px;font-family:inherit;cursor:pointer;
        box-shadow:inset 0 1px 0 rgba(255,255,255,.22), 0 6px 18px rgba(0,0,0,.35);
        max-width:100%;transition:box-shadow .2s ease,border-color .2s ease}
  select:hover,button:hover{border-color:var(--accent);box-shadow:inset 0 1px 0 rgba(255,255,255,.28),0 0 18px rgba(0,246,255,.28)}
  select:focus-visible,button:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
  .grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:14px;margin-bottom:20px}
  .card{background:
          radial-gradient(140% 110% at 6% -40%, rgba(255,255,255,.20), transparent 46%),
          radial-gradient(90% 80% at 100% 130%, rgba(0,246,255,.10), transparent 58%),
          linear-gradient(160deg, rgba(255,255,255,.055), rgba(20,16,17,.60));
        border:1px solid var(--glass-line);border-radius:20px;padding:16px 18px;
        -webkit-backdrop-filter:var(--glass-blur);backdrop-filter:var(--glass-blur);
        box-shadow:var(--glass-shadow);position:relative;overflow:hidden;
        transition:transform .25s ease,box-shadow .25s ease}
  .card::after{content:"";position:absolute;left:14%;right:14%;top:0;height:1px;
        background:linear-gradient(90deg,transparent,rgba(255,255,255,.7),transparent);
        opacity:.55;pointer-events:none}
  .card:hover{transform:translateY(-2px);
        box-shadow:inset 0 1px 0 rgba(255,255,255,.28),inset 0 -1px 0 rgba(255,255,255,.06),
                   0 26px 60px rgba(0,0,0,.5),0 0 46px rgba(0,246,255,.10)}
  @media (prefers-reduced-motion: reduce){.card{transition:none}.card:hover{transform:none}}
  .card .k{color:var(--accent3);font-size:11px;text-transform:uppercase;letter-spacing:.9px;font-weight:600}
  .card .v{font:600 26px/1.2 var(--mono);margin-top:7px;font-variant-numeric:tabular-nums;
        color:#fff;text-shadow:var(--glow)}
  .card .m{color:var(--fg2);font-size:11.5px;margin-top:5px}
  .panel{background:
           radial-gradient(140% 120% at 4% -50%, rgba(255,255,255,.14), transparent 46%),
           linear-gradient(165deg, rgba(255,255,255,.045), rgba(20,16,17,.62));
         border:1px solid var(--glass-line);border-radius:20px;padding:18px 20px;
         margin-bottom:18px;min-width:0;position:relative;
         -webkit-backdrop-filter:var(--glass-blur);backdrop-filter:var(--glass-blur);
         box-shadow:var(--glass-shadow)}
  .tablewrap{overflow-x:auto;min-width:0}
  .panel h2{font-size:13px;margin:0 0 14px;color:var(--accent3);text-transform:uppercase;letter-spacing:.9px;font-weight:600}
  table{width:100%;border-collapse:collapse;font-size:13px}
  th{text-align:right;color:var(--fg2);font-weight:600;font-size:11px;text-transform:uppercase;
     letter-spacing:.7px;padding:7px 9px;border-bottom:1px solid var(--line2);white-space:nowrap}
  th:first-child,td:first-child{text-align:left}
  td{padding:8px 9px;border-bottom:1px solid rgba(0,246,255,.08);font-variant-numeric:tabular-nums;text-align:right;white-space:nowrap}
  td:first-child{text-align:left;font-family:var(--mono);font-size:12.5px;color:#dff9fb}
  tr:last-child td{border-bottom:none}
  tr:hover td{background:rgba(0,246,255,.055)}
  .bar{position:relative;height:5px;border-radius:3px;background:rgba(0,246,255,.1);min-width:44px}
  .bar>i{position:absolute;left:0;top:0;bottom:0;border-radius:3px;
         background:linear-gradient(90deg,var(--accent2),var(--accent));box-shadow:0 0 12px rgba(0,246,255,.45)}
  .pill{display:inline-block;padding:1px 7px;border-radius:20px;font-size:11px;font-weight:600}
  .pill.ok{background:rgba(0,246,255,.12);color:var(--accent);border:1px solid rgba(0,246,255,.3)}
  .pill.warn{background:rgba(255,176,32,.14);color:var(--warn)}
  .pill.bad{background:rgba(255,77,109,.14);color:var(--bad)}
  .gauge{height:9px;border-radius:5px;background:rgba(0,246,255,.1);overflow:hidden;margin-top:11px;position:relative}
  .gauge>i{display:block;height:100%;border-radius:5px;
           background:linear-gradient(90deg,var(--accent2),var(--accent));
           box-shadow:0 0 16px rgba(0,246,255,.45);transition:width .5s}
  .gauge.over>i{background:linear-gradient(90deg,#ff4d6d,#ff8fa3);box-shadow:0 0 16px rgba(255,77,109,.5)}
  .spark{display:flex;align-items:flex-end;gap:2px;height:74px;margin-top:8px;min-height:0}
  .spark>i{flex:1;background:linear-gradient(180deg,var(--accent),rgba(0,255,240,.25));
           border-radius:2px 2px 0 0;min-height:1px;position:relative;opacity:.9}
  .spark>i:hover{opacity:1;box-shadow:0 0 10px rgba(0,246,255,.6)}
  .two{display:grid;grid-template-columns:minmax(0,1.45fr) minmax(0,1fr);gap:18px;min-width:0}
  .two>.panel{align-self:start}
  @media(max-width:980px){.two{grid-template-columns:minmax(0,1fr)}}
  @media(max-width:900px){
    th,td{padding:6px 5px;font-size:12px}
    .panel{padding:15px 14px}
    .card{padding:14px 15px}
  }
  @media(max-width:700px){
    /* the cost caps are usually unset; drop them before the call cap and usage bar */
    #dailyPanel th:nth-child(6),#dailyPanel td:nth-child(6),
    #dailyPanel th:nth-child(7),#dailyPanel td:nth-child(7){display:none}
  }
  .empty{color:var(--fg3);text-align:center;padding:34px 10px;font-size:13px}
  .banner{border-radius:10px;padding:13px 16px;margin-bottom:18px;font-size:13px;
          display:flex;gap:12px;align-items:flex-start;border:1px solid}
  .banner.bad{background:rgba(255,77,109,.09);border-color:rgba(255,77,109,.38);color:#ffc2cd}
  .banner.bad b{color:var(--bad)}
  .mono{font-family:var(--mono)}
  body.count-only .cost-only{display:none}
  footer{color:var(--fg3);font-size:11.5px;margin-top:26px;border-top:1px solid var(--line);padding-top:14px}
  a{color:var(--accent)}
  @supports not ((backdrop-filter: blur(4px)) or (-webkit-backdrop-filter: blur(4px))){
    .card,.panel,header{background:#231f20}
    select,button{background:#2b2627}
  }
  .selwrap{display:flex;gap:9px;align-items:center;flex-wrap:wrap}
  @media(max-width:620px){
    body{padding:16px 14px 48px}
    h1{font-size:17px}
    th,td{padding:7px 6px;font-size:12px}
    .card .v{font-size:22px}
  }
  .codebtn{background:linear-gradient(180deg,rgba(0,246,255,.16),rgba(0,246,255,.05));
        border:1px solid rgba(0,246,255,.35);color:var(--accent);border-radius:8px;
        padding:3px 9px;font:600 11px/1.4 var(--mono);letter-spacing:.4px;cursor:pointer;
        box-shadow:none;max-width:none}
  .codebtn:hover{border-color:var(--accent);box-shadow:0 0 14px rgba(0,246,255,.35)}
  .codebtn.off{opacity:.45;border-color:rgba(255,255,255,.18);color:var(--fg3)}
  .modal{position:fixed;inset:0;z-index:50;display:flex;align-items:flex-start;justify-content:center;
        padding:6vh 18px 24px;background:rgba(4,4,5,.62);-webkit-backdrop-filter:blur(6px);backdrop-filter:blur(6px)}
  .modal[hidden]{display:none}
  .modalcard{width:min(980px,100%);max-height:82vh;overflow:auto;border-radius:20px;padding:18px 20px;
        background:radial-gradient(140% 110% at 6% -40%,rgba(255,255,255,.16),transparent 46%),
                   linear-gradient(165deg,rgba(28,24,25,.97),rgba(16,13,14,.99));
        border:1px solid var(--glass-line);box-shadow:var(--glass-shadow)}
  .modalhead{display:flex;justify-content:space-between;align-items:flex-start;gap:16px;margin-bottom:12px}
  .modalhead .mono{font-size:13.5px;color:#dff9fb}
  .site{border:1px solid var(--line);border-radius:12px;margin:0 0 14px;overflow:hidden;background:rgba(0,0,0,.25)}
  .site>header{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;
        padding:9px 12px;background:rgba(0,246,255,.05);border-bottom:1px solid var(--line)}
  .site .loc{font:600 12.5px var(--mono);color:#dff9fb}
  .site .fn{color:var(--fg2);font-size:11.5px;font-family:var(--mono)}
  pre.code{margin:0;padding:10px 0;overflow:auto;font:12px/1.6 var(--mono);color:#cfeff2;tab-size:4}
  pre.code .l{display:block;white-space:pre;padding:0 12px}
  pre.code .l>span.ln{display:inline-block;width:46px;padding-right:12px;text-align:right;
        color:var(--fg3);user-select:none}
  pre.code .l.hl{background:rgba(0,246,255,.13);box-shadow:inset 3px 0 0 var(--accent)}
  .site .why{padding:8px 12px;color:var(--fg2);font-size:11.5px;border-top:1px solid var(--line)}
</style>
</head>
<body>
<header>
  <div class="brand">
    <span class="brandmark">AC</span>
    <span class="dot live" id="liveness"></span>
    <div>
      <h1>API cost guardrail <span class="pill ok" id="mode">listening</span></h1>
      <div class="sub" id="subline">loading...</div>
    </div>
  </div>
  <div class="selwrap">
    <select id="runsel" title="filter by run"></select>
    <button id="refresh">Refresh</button>
  </div>
</header>

<div id="banners"></div>
<div class="grid" id="kpis"></div>

<div class="two">
  <div class="panel">
    <h2 id="epTitle">Cost by endpoint</h2>
    <div class="tablewrap">
      <table>
        <thead><tr>
          <th>provider / endpoint</th><th>calls</th>
          <th class="cost-only">cost</th><th class="cost-only">share</th>
          <th>errors</th><th>p95</th><th>code</th>
        </tr></thead>
        <tbody id="rows"><tr><td colspan="7" class="empty">no telemetry yet</td></tr></tbody>
      </table>
    </div>
  </div>
  <div class="panel">
    <h2>Budget</h2>
    <div id="budget"></div>
    <h2 style="margin-top:22px">Calls per window</h2>
    <div class="spark" id="spark"></div>
    <div class="sub" id="sparknote" style="margin-top:6px"></div>
  </div>
</div>

<div class="panel" id="dailyPanel">
  <h2>Daily allowance <span class="sub" id="dailyDay" style="text-transform:none;letter-spacing:0"></span></h2>
  <div class="tablewrap">
    <table>
      <thead><tr>
        <th>endpoint</th><th>calls today</th><th>cap</th><th>left</th>
        <th class="cost-only">spent</th><th class="cost-only">cap</th>
        <th class="cost-only">left</th><th>usage</th>
      </tr></thead>
      <tbody id="dailyRows">
        <tr><td colspan="8" class="empty">no daily caps configured</td></tr>
      </tbody>
    </table>
  </div>
</div>

<footer>
  Local only &middot; reads recost NDJSON + <span class="mono">.api-guardrail/runs</span> &middot;
  prices from recost registry and <span class="mono">.api-guardrail/pricing.json</span> &middot;
  this panel closes itself when you close the tab
</footer>

<div class="modal" id="codemodal" role="dialog" aria-modal="true" aria-label="call site code" hidden>
  <div class="modalcard">
    <div class="modalhead">
      <div>
        <div class="mono" id="codetitle">call site</div>
        <div class="sub" id="codesub"></div>
      </div>
      <button id="codeclose">Close</button>
    </div>
    <div id="codebody"></div>
  </div>
</div>

<script>
const CFG = __CFG__;
// The URL wins over the server's default: a reused panel must still honour ?run=<id>.
let currentRun = new URLSearchParams(location.search).get("run") || CFG.run_id || "";
let timer = null;
let lastState = {};
// The pricing file's currency is whatever the user wrote (USD, CNY, credits, ...).
// Never relabel those amounts as dollars in the panel.
let displayUnit = "USD";
const money = n => {
  if (n === null || n === undefined) return "?";
  const amount = (n < 0.01 && n > 0) ? n.toFixed(6)
    : n.toLocaleString(undefined,{minimumFractionDigits:2,maximumFractionDigits:2});
  return `${esc(displayUnit)} ${amount}`;
};
const num = n => (n === null || n === undefined) ? "?" : Number(n).toLocaleString();

// Closing or leaving the tab tells the server to stop, so no stray process is left behind.
addEventListener("pagehide", () => { try { navigator.sendBeacon("/api/bye"); } catch (e) {} });

async function loadRuns(){
  try{
    const r = await fetch("/api/runs"); const d = await r.json();
    const sel = document.getElementById("runsel");
    const opts = ['<option value="">all runs</option>'].concat(
      // Run directories are filesystem names, not trusted HTML. A repository can
      // contain a run folder created by another process; never interpolate it raw.
      d.runs.map(x => {
        const id = esc(x.run_id);
        return `<option value="${id}"${x.run_id===currentRun?" selected":""}>${id}${x.breached?" [BREACH]":""}</option>`;
      }));
    sel.innerHTML = opts.join("");
  }catch(e){}
}

async function poll(){
  let d;
  try{
    const r = await fetch("/api/state?run=" + encodeURIComponent(currentRun));
    d = await r.json();
  }catch(e){
    document.getElementById("liveness").style.background = "var(--bad)";
    document.getElementById("mode").textContent = "disconnected";
    return;
  }
  document.getElementById("liveness").style.background = "var(--ok)";
  document.getElementById("mode").textContent = "live";
  displayUnit = String(d.currency || "USD").trim() || "USD";

  if (d.error) {
    // A broken artifact must be visible, not a blank page with no explanation.
    document.getElementById("subline").textContent = "read error";
    document.getElementById("banners").innerHTML = `<div class="banner bad"><span>&#9888;</span><div>
      <b>Could not read this run's artifacts.</b><br><span class="mono">${esc(d.error)}</span></div></div>`;
    return;
  }

  const a = d.actual || {};
  const p = d.predicted || {};
  const b = d.budget || {};
  const timeline = d.timeline || [];
  lastState = d;
  const countOnly = d.pricing_mode === "count-only";
  document.body.classList.toggle("count-only", countOnly);
  document.getElementById("epTitle").textContent =
    countOnly ? "Calls by endpoint" : "Cost by endpoint";
  const start = a.started_at || d.generated_at || "";
  document.getElementById("subline").textContent =
    `project ${d.project_id || "(default)"} · run ${currentRun || "all"} · ${timeline.length} windows` +
    (start ? " · since " + String(start).replace("T"," ").replace("Z","") : "");

  // banners
  const banners = [];
    if (d.pricing_mode === "count-only") banners.push(`<div class="banner" style="background:rgba(210,153,34,.08);border-color:rgba(210,153,34,.3);color:#e3b341">
    <span>&#8226;</span><div><b>Count-only run.</b> No unit price was known, so calls are counted and capped but
    cost is not tracked. Take the money from the vendor's own invoice.</div></div>`);
  if (d.breach) banners.push(`<div class="banner bad"><span>&#9888;</span><div><b>Budget breach.</b>
    ${esc(d.breach.reason)}<br><span class="mono">tripped ${esc(d.breach.tripped_at)} ·
    ${num(d.breach.attempts)} calls${countOnly ? "" : ` · ${money(d.breach.usd)} spent`}</span></div></div>`);
  if (d.unpriced_calls && d.pricing_mode !== "count-only") banners.push(`<div class="banner bad"><span>&#9888;</span><div>
    <b>${num(d.unpriced_calls)} calls hit endpoints with no known price.</b> They are excluded from the cost total.
    Add them with <span class="mono">guardrail.py price --set provider::endpoint=&lt;amount&gt;</span>.</div></div>`);
  if (!a.calls) banners.push(`<div class="banner" style="background:rgba(210,153,34,.08);border-color:rgba(210,153,34,.3);color:#e3b341">
    <span>&#8226;</span><div>No telemetry for this selection yet. If the program already ran, check that it imported
    <span class="mono">guardrail_runtime</span> and called <span class="mono">start()</span>, and that it actually made outbound calls.</div></div>`);
  document.getElementById("banners").innerHTML = banners.join("");

  // KPIs
  const calls = a.calls || 0, usd = a.usd || 0;
  const avgLat = (a.by_endpoint || []).reduce((s,x)=>s+x.avg_latency,0) / Math.max(1,(a.by_endpoint||[]).length);
  const kpi = [];
  kpi.push(card("calls", num(calls), p.calls ? `predicted ${num(p.calls)}` : "actual"));
  if (!countOnly) kpi.push(card("cost", money(usd),
    p.usd_expected !== undefined ? `predicted ${money(p.usd_expected)}` : "actual"));
  kpi.push(card("errors", num(a.errors || 0), calls ? `${(100*(a.errors||0)/calls).toFixed(1)}% of calls` : "-"));
  kpi.push(card("avg latency", avgLat ? Math.round(avgLat) + " ms" : "-", "across endpoints"));
  document.getElementById("kpis").innerHTML = kpi.join("");

  // table
  const rows = (a.by_endpoint || []).slice().sort((x,y)=> (y.usd||0) - (x.usd||0) || y.calls - x.calls);
  const peakUsd = Math.max(1e-9, ...rows.map(r=>r.usd||0));
  document.getElementById("rows").innerHTML = rows.length ? rows.map(r => {
    const share = usd > 0 ? (100*r.usd/usd) : 0;
    const w = Math.max(2, 100*r.usd/peakUsd);
    const sites = ((d.call_sites || {})[r.provider + "/" + r.endpoint] || []).length;
    return `<tr>
      <td>${esc(r.provider)}/<span style="color:var(--fg2)">${esc(r.endpoint)}</span></td>
      <td>${num(r.calls)}</td>
      <td class="cost-only">${money(r.usd)}</td>
      <td class="cost-only"><div style="display:flex;align-items:center;gap:8px;justify-content:flex-end">
        <div class="bar" style="flex:1"><i style="width:${w}%"></i></div>
        <span style="width:44px;display:inline-block">${share.toFixed(1)}%</span></div></td>
      <td>${r.errors ? `<span class="pill bad">${r.errors}</span>` : "0"}</td>
      <td>${Math.round(r.p95_max)} ms</td>
      <td><button class="codebtn${sites ? "" : " off"}"
            data-key="${esc(r.provider + "/" + r.endpoint)}"
            title="${sites ? sites + " call site(s) in .api-guardrail/inventory.json"
                          : "no call site mapped by guardrail.py scan"}">code</button></td>
    </tr>`;
  }).join("") : `<tr><td colspan="${countOnly ? 5 : 7}" class="empty">no call sites observed</td></tr>`;

  // budget
  const maxUsd = b.max_usd, maxCalls = b.max_calls;
  // A ceiling of 0 is a real ceiling (it blocks every call), not "not set".
  const hasUsdCeiling = maxUsd !== null && maxUsd !== undefined;
  const hasCallCeiling = maxCalls !== null && maxCalls !== undefined;
  const pct = hasUsdCeiling ? Math.min(100, 100*usd/Math.max(maxUsd, 1e-9)) : 0;
  const over = hasUsdCeiling && usd > maxUsd;
  document.getElementById("budget").innerHTML = `
    ${countOnly ? "" : `
    <div style="display:flex;justify-content:space-between;font-size:12.5px;color:var(--fg2)">
      <span>spent <b style="color:var(--fg)">${money(usd)}</b></span>
      <span>ceiling ${hasUsdCeiling ? money(maxUsd) : "not set"}</span>
    </div>
    <div class="gauge ${over?'over':''}"><i style="width:${pct}%"></i></div>`}
    <div style="display:flex;justify-content:space-between;font-size:12.5px;color:var(--fg2);margin-top:${countOnly ? 0 : 9}px">
      <span>calls <b style="color:var(--fg)">${num(calls)}</b></span>
      <span>ceiling ${hasCallCeiling ? num(Math.round(maxCalls)) : "not set"}</span>
    </div>
    <div class="gauge ${hasCallCeiling && calls>maxCalls?'over':''}">
      <i style="width:${hasCallCeiling ? Math.min(100,100*calls/Math.max(maxCalls, 1e-9)) : 0}%"></i></div>`;

  // sparkline
  const tl = timeline.slice(-60);
  const peak = Math.max(1, ...tl.map(t=>t.calls));
  document.getElementById("spark").innerHTML = tl.length
    ? tl.map(t=>`<i style="height:${Math.max(3, 100*t.calls/peak)}%"
        title="${esc(t.window_start)} · ${num(t.calls)} calls${countOnly ? "" : " · " + money(t.usd)}"></i>`).join("")
    : "";
  document.getElementById("sparknote").textContent = tl.length
    ? `peak ${num(peak)} calls / window` : "waiting for the first telemetry flush";

  // daily allowance
  const daily = d.daily;
  const dailyBody = document.getElementById("dailyRows");
  const dailyDay = document.getElementById("dailyDay");
  if (!daily || !daily.enabled) {
    dailyDay.textContent = daily ? "disabled" : "";
    dailyBody.innerHTML = `<tr><td colspan="${countOnly ? 5 : 8}" class="empty">no daily caps configured
      — set them with <span class="mono">guardrail.py limits --set "provider::endpoint=2000"</span></td></tr>`;
  } else {
    dailyDay.textContent = `${daily.day} · resets at local midnight`;
    const rowsD = daily.endpoints || [];
    dailyBody.innerHTML = rowsD.length ? rowsD.map(r => {
      const cap = r.max_calls, used = r.calls;
      const hasCap = cap !== null && cap !== undefined;
      const hasUsdCap = r.max_usd !== null && r.max_usd !== undefined;
      const pct = hasCap ? Math.min(100, 100*used/Math.max(cap, 1e-9)) : 0;
      const cls = hasCap && used >= cap ? "pill bad" : (hasCap && used >= 0.8*cap ? "pill warn" : "pill ok");
      return `<tr>
        <td>${esc(r.key)}</td>
        <td>${num(used)}</td>
        <td>${hasCap ? num(Math.round(cap)) : "-"}</td>
        <td>${r.remaining_calls === null ? "-" : num(Math.round(r.remaining_calls))}</td>
        <td class="cost-only">${money(r.usd)}</td>
        <td class="cost-only">${hasUsdCap ? money(r.max_usd) : "-"}</td>
        <td class="cost-only">${r.remaining_usd === null ? "-" : money(r.remaining_usd)}</td>
        <td>${hasCap ? `<div style="display:flex;align-items:center;gap:6px;justify-content:flex-end">
            <div class="bar" style="flex:1;min-width:40px"><i style="width:${Math.max(2,pct)}%"></i></div>
            <span class="${cls}" style="min-width:34px;text-align:center">${pct.toFixed(0)}%</span></div>` : "-"}</td>
      </tr>`;
    }).join("") : `<tr><td colspan="${countOnly ? 5 : 8}" class="empty">no calls recorded today</td></tr>`;
  }
}

function card(k,v,m){ return `<div class="card"><div class="k">${k}</div>
  <div class="v">${v}</div><div class="m">${m||""}</div></div>`; }
function esc(s){ return String(s===undefined||s===null?"":s)
  .replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;"); }

// ---- call-site viewer: one button per endpoint row -----------------------
function riskPill(risk){
  const r = String(risk || "").toUpperCase();
  const cls = (r === "CRITICAL" || r === "HIGH") ? "bad" : (r === "MEDIUM" ? "warn" : "ok");
  return `<span class="pill ${cls}">${esc(r || "LOW")}</span>`;
}
function closeCode(){ document.getElementById("codemodal").hidden = true; }

async function openCode(key){
  const modal = document.getElementById("codemodal");
  const body  = document.getElementById("codebody");
  const sites = ((lastState.call_sites || {})[key]) || [];
  const meta  = lastState.call_site_meta || {};
  const when  = meta.generated_at
    ? String(meta.generated_at).replace("T"," ").replace("Z","") : "never";
  const extra = meta.total
    ? ` · ${meta.total} site${meta.total > 1 ? "s" : ""} in the scan`
      + (meta.unmapped ? `, ${meta.unmapped} not mapped to an endpoint` : "")
    : "";
  document.getElementById("codetitle").textContent = key;
  document.getElementById("codesub").textContent = (sites.length
    ? `${sites.length} call site${sites.length > 1 ? "s" : ""} · scan ${when}`
    : `scan ${when}`) + extra;
  body.innerHTML = "";
  modal.hidden = false;

  if (!sites.length) {
    body.innerHTML = meta.total
      ? `<div class="empty" style="text-align:left;padding:14px 2px;line-height:1.75">
        This endpoint appears in telemetry, but <span class="mono">guardrail.py scan</span> did not map a call site to it.
        Run the scan again for this project — or the call is built at runtime (a host assembled from several
        config keys, a vendored SDK, dynamic dispatch) and needs to be metered with
        <span class="mono">guardrail.track()</span>.</div>`
      : `<div class="empty" style="text-align:left;padding:14px 2px;line-height:1.75">
        No call-site inventory yet. Run <span class="mono">guardrail.py scan</span> in this project; the next refresh
        of this panel will show a <b>code</b> button with the <span class="mono">file:line</span> of every call site.</div>`;
    return;
  }

  for (const s of sites) {
    const sec = document.createElement("div");
    sec.className = "site";
    sec.innerHTML = `<header>
        <span class="loc">${esc(s.file)}:${s.line}</span>
        <span class="fn">${s.function ? esc(s.function) + "()" : "module level"}</span>
        ${riskPill(s.risk)}
      </header>
      <pre class="code" data-slot="code">loading…</pre>
      ${(s.reasons && s.reasons.length)
          ? `<div class="why">${esc(s.reasons.join(" · "))}</div>` : ""}`;
    body.appendChild(sec);
    try {
      const res = await fetch(`/api/code?file=${encodeURIComponent(s.file)}&line=${encodeURIComponent(s.line)}`);
      const d = await res.json();
      const slot = sec.querySelector('[data-slot="code"]');
      if (d.error) { slot.textContent = "cannot show this file: " + d.error; continue; }
      slot.innerHTML = (d.lines || []).map(l =>
        `<span class="l${l.n === d.line ? " hl" : ""}"><span class="ln">${l.n}</span>${esc(l.text)}</span>`
      ).join("");
    } catch (e) {
      sec.querySelector('[data-slot="code"]').textContent = "request failed";
    }
  }
}

document.getElementById("rows").addEventListener("click", e => {
  const btn = e.target.closest("button[data-key]");
  if (btn) openCode(btn.dataset.key);
});
document.getElementById("codeclose").addEventListener("click", closeCode);
document.getElementById("codemodal").addEventListener("click", e => {
  if (e.target.id === "codemodal") closeCode();
});
document.addEventListener("keydown", e => { if (e.key === "Escape") closeCode(); });

document.getElementById("runsel").addEventListener("change", e=>{
  currentRun = e.target.value; poll();
});
document.getElementById("refresh").addEventListener("click", ()=>{ loadRuns(); poll(); });
loadRuns().then(poll);
timer = setInterval(poll, 3000);
</script>
</body>
</html>
"""


def _bind_server(paths: G.Paths, run_id: Optional[str],
                 preferred: int) -> tuple:
    """Bind the first free port at or above ``preferred`` (no check-then-bind race)."""
    handler = make_handler(paths, run_id)
    last: Optional[OSError] = None

    class _Server(ThreadingHTTPServer):
        # Windows SO_REUSEADDR permits two live listeners on one port; the second
        # one silently loses every request (and writes a state file pointing at the
        # wrong panel). POSIX still needs reuse for restart-after-TIME_WAIT.
        allow_reuse_address = os.name != "nt"
        daemon_threads = True

    for port in range(preferred, preferred + 40):
        try:
            server = _Server(("127.0.0.1", port), handler)
            server.daemon_threads = True
            return server, port
        except OSError as exc:
            last = exc
            continue
    raise last if last is not None else OSError("no free port on 127.0.0.1")


SAFE_RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$")


def _clean_run_id(value: Optional[str]) -> Optional[str]:
    """Only a run id that looks like one is allowed near a filesystem path."""
    text = (value or "").strip()
    return text if SAFE_RUN_ID.match(text) else None


_SITE_CACHE: Dict[str, Any] = {"key": None, "index": None}


def _rule_matches_site(rule: Dict[str, Any], hosts: List[str], text: str) -> bool:
    """Does a pricing rule (host_pattern + path_prefix) describe this call site?"""
    pattern = str(rule.get("host_pattern") or "").strip().lower()
    prefix = str(rule.get("path_prefix") or "")
    host_hit = bool(pattern) and any(G._host_matches(pattern, h) for h in hosts)
    path_hit = bool(prefix) and prefix in text
    if pattern and prefix:
        return host_hit or path_hit
    return host_hit or path_hit


def _site_index(paths: G.Paths, catalog: Any) -> Dict[str, Any]:
    """Join what telemetry knows (provider/endpoint) with what the scan knows (file:line).

    Telemetry names the endpoint; `guardrail.py scan` names the line. The join goes through
    the pricing rules (host + path) and, failing that, through the endpoint name appearing in
    the call's own text. Cached against the inventory's mtime because the panel polls.
    """
    try:
        stamp = paths.inventory.stat().st_mtime
    except OSError:
        return {"sites": {}, "generated_at": None, "total": 0, "unmapped": 0}
    # The cache is module-global (the dashboard is one project per process), but
    # keying on the inventory path as well keeps tests and embedded servers honest
    # if they query two roots in one interpreter.
    cache_key = (str(paths.inventory), stamp)
    if _SITE_CACHE["key"] == cache_key and _SITE_CACHE["index"] is not None:
        return _SITE_CACHE["index"]

    doc = G.read_json(paths.inventory, {}) or {}
    if not isinstance(doc, dict):
        doc = {}
    rules: List[Dict[str, Any]] = []
    if catalog is not None:
        rules = list(catalog.custom_rules) + list(catalog.builtin_rules)

    sites: Dict[str, List[Dict[str, Any]]] = {}
    unmapped = 0
    raw_sites = doc.get("call_sites")
    raw_sites = raw_sites if isinstance(raw_sites, list) else []
    for site in raw_sites:
        if not isinstance(site, dict):
            continue
        hosts = [h for h in (site.get("hosts") or []) if h]
        text = " ".join([str(site.get("evidence") or "")] + [str(u) for u in (site.get("url_hints") or [])])
        keys = set()
        for rule in rules:
            provider = str(rule.get("provider") or "")
            endpoint = str(rule.get("endpoint") or "")
            if not provider or not endpoint:
                continue
            if _rule_matches_site(rule, hosts, text):
                keys.add(f"{provider}/{endpoint}")
        if not keys:                      # direct `track("vendor::endpoint")` calls
            for rule in rules:
                endpoint = str(rule.get("endpoint") or "")
                provider = str(rule.get("provider") or "")
                if endpoint and provider and endpoint.lower() in text.lower():
                    keys.add(f"{provider}/{endpoint}")
        if not keys:
            unmapped += 1
            continue
        reasons = site.get("risk_reasons")
        record = {
            "file": str(site.get("file") or "").replace("\\", "/"),
            "line": G._int_or_zero(site.get("line")),
            "function": site.get("enclosing_function") or "",
            "risk": site.get("risk") or "LOW",
            "reasons": [str(r) for r in reasons][:3] if isinstance(reasons, list) else [],
        }
        for key in keys:
            bucket = sites.setdefault(key, [])
            if len(bucket) < 12:          # a polled payload: cap it, the modal says how many
                bucket.append(record)

    for bucket in sites.values():
        bucket.sort(key=lambda r: (r["file"], r["line"]))

    index = {"sites": sites, "generated_at": doc.get("generated_at"),
             "total": len(raw_sites), "unmapped": unmapped}
    _SITE_CACHE.update(key=cache_key, index=index)
    return index


def _code_payload(paths: G.Paths, rel: str, line: int, ctx: int = 10) -> Dict[str, Any]:
    """The few lines around one call site, for the panel's code viewer.

    Only files the scanner actually listed may be read, and only from inside the project:
    a query string must never turn the panel into a file browser.
    """
    rel = (rel or "").replace("\\", "/").lstrip("/")
    if not rel or rel.startswith("../") or "/../" in rel or ":" in rel:
        return {"error": "invalid path"}
    root = paths.root.resolve()
    try:
        target = (root / rel).resolve()
        target.relative_to(root)
    except (OSError, ValueError):
        return {"error": "outside the project"}

    inventory = G.read_json(paths.inventory, {}) or {}
    if not isinstance(inventory, dict):
        inventory = {}
    raw_sites = inventory.get("call_sites")
    raw_sites = raw_sites if isinstance(raw_sites, list) else []
    known = {str(s.get("file") or "").replace("\\", "/")
             for s in raw_sites if isinstance(s, dict)}
    if rel not in known:
        return {"error": "not a call site in .api-guardrail/inventory.json"}

    try:
        if target.stat().st_size > 2 * 1024 * 1024:
            return {"error": "file too large to show"}
        text = target.read_text(encoding="utf-8-sig", errors="replace")
    except OSError as exc:
        return {"error": f"cannot read the file: {exc}"}

    rows = text.splitlines()
    if line < 1 or line > max(1, len(rows)):
        return {"error": "line is outside this file"}
    start = max(1, line - ctx)
    end = min(len(rows), line + ctx)
    return {"file": rel, "line": line, "start": start, "end": end,
            "lines": [{"n": n, "text": rows[n - 1]} for n in range(start, end + 1)]}


def _display_currency(catalog: Any, approval: Any) -> str:
    """Return the unit the user put in pricing.json/approval, verbatim.

    The SQL-style field names stay ``usd`` for compatibility, but the dashboard must
    not relabel CNY/credits/etc. as dollars. The approval's scope wins for an already
    approved run (that is the unit that was confirmed); otherwise use the live catalog.
    """
    scope = approval.get("scope") if isinstance(approval, dict) else None
    candidates = []
    if isinstance(scope, dict):
        candidates.append(scope.get("currency"))
    if catalog is not None:
        candidates.append(getattr(catalog, "currency", None))
    for value in candidates:
        if isinstance(value, str):
            text = " ".join(value.split())
            if text:
                return text[:40]
    return "USD"


def _state_payload(paths: G.Paths, run_id: Optional[str]) -> Dict[str, Any]:
    config = G.read_json(paths.config, {}) or {}
    project_id = config.get("project_id") or None
    local_dir = G.recost_local_dir()
    run_dir = paths.run_dir(run_id) if run_id else None
    manifest = G.read_json(run_dir / "manifest.json", {}) or {} if run_dir else {}

    catalog = None
    try:
        catalog = G.PricingCatalog(paths)
    except Exception:
        catalog = None

    windows = list(G.iter_windows(local_dir, project_id))
    try:
        actual = G.aggregate(windows, run_id, catalog=catalog,
                             since=manifest.get("started_at"))
    except Exception as exc:  # a corrupt pricing file must not blank the whole panel
        actual = {"calls": 0, "errors": 0, "usd": 0.0, "started_at": None,
                  "ended_at": None, "by_endpoint": [], "timeline": [], "error": str(exc)}

    approval = G.read_json(run_dir / "approval.json", {}) or {} if run_dir else {}
    breach = G.read_json(run_dir / "breach.json", {}) if run_dir else {}
    runtime = G.read_json(run_dir / "runtime.json", {}) or {} if run_dir else {}
    actual_doc = G.read_json(run_dir / "actual.json", {}) or {} if run_dir else {}
    pricing_mode = (actual_doc.get("pricing_mode")
                    or approval.get("pricing_mode") or runtime.get("pricing_mode") or "cost")
    count_only = pricing_mode == "count-only"

    # A program that meters calls itself (guardrail.track) leaves no recost windows behind,
    # but guardrail_runtime.stop() still writes runtime.json. Fall back to it, exactly like
    # `guardrail.py run` does, so the panel never shows 0 calls while the CLI reports some.
    if not actual["calls"] and runtime:
        buckets = []
        raw_buckets = runtime.get("by_endpoint")
        if not isinstance(raw_buckets, dict):
            raw_buckets = {}
        for bucket_key, bucket in raw_buckets.items():
            if not isinstance(bucket, dict):
                continue
            buckets.append({
                "provider": bucket.get("provider"),
                "endpoint": bucket.get("endpoint"),
                "calls": max(0, G._int_or_zero(bucket.get("attempts"))),
                "errors": 0,
                "usd": None if count_only else max(0.0, G._num(bucket.get("usd"))),
                "share": 0.0,
                "p95_max": 0.0,
                "avg_latency": 0.0,
                "usd_source": "runtime-guard",
            })
        actual = {
            "calls": max(0, G._int_or_zero(runtime.get("attempts"))),
            "errors": 0,
            "usd": None if count_only else max(0.0, G._num(runtime.get("usd"))),
            "started_at": runtime.get("started_at"),
            "ended_at": runtime.get("generated_at"),
            "by_endpoint": sorted(buckets, key=lambda x: (-(x.get("usd") or 0.0), -x["calls"])),
            "timeline": [],
            "telemetry_source": "runtime-guard",
        }

    if count_only:
        # No cost was measured for this run: a 0.0 total would read as "free" to anything
        # that consumes /api/state directly.
        actual["usd"] = None

    site_index = _site_index(paths, catalog)

    # Last resort for a finished run: the reconciled record `guardrail.py run` wrote. Without
    # this the panel says "no telemetry" for a run that plainly has numbers, whenever recost is
    # not installed or its local telemetry directory has moved.
    recorded_raw = actual_doc.get("actual")
    recorded_raw = recorded_raw if isinstance(recorded_raw, dict) else {}
    if not actual.get("calls") and recorded_raw.get("calls"):
        recorded = dict(recorded_raw)
        recorded.setdefault("timeline", [])
        recorded.setdefault("by_endpoint", [])
        if not isinstance(recorded.get("timeline"), list):
            recorded["timeline"] = []
        if not isinstance(recorded.get("by_endpoint"), list):
            recorded["by_endpoint"] = []
        recorded["calls"] = max(0, G._int_or_zero(recorded.get("calls")))
        recorded["usd"] = None if count_only else max(0.0, G._num(recorded.get("usd")))
        recorded["errors"] = max(0, G._int_or_zero(recorded.get("errors")))
        actual = recorded
        if count_only:
            actual["usd"] = None
    unpriced_calls = 0
    if runtime:
        unpriced_calls = G._int_or_zero(runtime.get("unpriced_attempts"))

    daily = None
    try:
        limits = G.daily_config(paths)
        usage = G.read_daily_usage(paths)
        if limits["enabled"]:
            rows = []
            for key in sorted(set(usage["calls"]) | set(limits["per_endpoint"])):
                rule_doc = G.daily_rule_for(limits, key)
                max_calls = G._num_or_none(rule_doc.get("max_calls"))
                max_usd = G._num_or_none(rule_doc.get("max_usd"))
                used = usage["calls"].get(key, 0)
                spent = usage["usd"].get(key, 0.0)
                rows.append({
                    "key": key,
                    "calls": used,
                    "usd": round(spent, 6),
                    "max_calls": max_calls,
                    "max_usd": max_usd,
                    "remaining_calls": (None if max_calls is None
                                        else max(0.0, max_calls - used)),
                    "remaining_usd": (None if max_usd is None
                                      else max(0.0, max_usd - spent)),
                })
            daily = {
                "enabled": True,
                "day": usage["day"],
                "total_calls": usage["total_calls"],
                "total_usd": round(usage["total_usd"], 6),
                "endpoints": rows,
            }
        else:
            daily = {"enabled": False, "day": usage["day"], "endpoints": []}
    except Exception:
        daily = None

    return {
        "generated_at": G.now_iso(),
        "root": str(paths.root),
        "project_id": config.get("project_id"),
        "run_id": run_id,
        "pricing_mode": pricing_mode,
        "currency": _display_currency(catalog, approval),
        "telemetry_dir": str(local_dir),
        "actual": actual,
        "predicted": approval.get("scope"),
        "budget": approval.get("budget") or runtime.get("budget") or {},
        "approval": {
            "approved_by": approval.get("approved_by"),
            "created_at": approval.get("created_at"),
            "expires_at": approval.get("expires_at"),
            "confirmation_method": approval.get("confirmation_method"),
        } if approval else None,
        "breach": breach or None,
        "unpriced_calls": unpriced_calls,
        "runtime": {
            "attempts": runtime.get("attempts"),
            "usd": runtime.get("usd"),
            "recost_available": runtime.get("recost_available"),
        } if runtime else None,
        "child": {
            "exit_code": actual_doc.get("child_exit_code"),
            "elapsed_s": actual_doc.get("elapsed_s"),
        } if actual_doc else None,
        "timeline": actual.pop("timeline", []),
        "daily": daily,
        "call_sites": site_index["sites"],
        "call_site_meta": {"total": site_index["total"], "unmapped": site_index["unmapped"],
                           "generated_at": site_index["generated_at"]},
        "catalog": {
            "overrides": len(catalog.overrides) if catalog else 0,
            "custom_rules": len(catalog.custom_rules) if catalog else 0,
        } if catalog else None,
    }


def _runs_payload(paths: G.Paths) -> Dict[str, Any]:
    root = paths.runs_root()
    runs: List[Dict[str, Any]] = []
    try:
        run_dirs = sorted([p for p in root.iterdir() if p.is_dir()], reverse=True)[:80] \
            if root.is_dir() else []
    except OSError:
        run_dirs = []
    for run_dir in run_dirs:
        actual = G.read_json(run_dir / "actual.json", {}) or {}
        approval = G.read_json(run_dir / "approval.json", {}) or {}
        if not isinstance(actual, dict):
            actual = {}
        if not isinstance(approval, dict):
            approval = {}
        mode = actual.get("pricing_mode") or approval.get("pricing_mode") or "cost"
        actual_body = actual.get("actual")
        actual_body = actual_body if isinstance(actual_body, dict) else {}
        scope = approval.get("scope")
        scope = scope if isinstance(scope, dict) else {}
        runs.append({
            "run_id": run_dir.name,
            "started_at": (G.read_json(run_dir / "manifest.json", {}) or {}).get("started_at"),
            "breached": bool(actual.get("breached")),
            "pricing_mode": mode,
            "calls": actual_body.get("calls"),
            "usd": (None if mode == "count-only" else actual_body.get("usd")),
            "predicted_calls": scope.get("calls"),
        })
    return {"runs": runs}


def make_handler(paths: G.Paths, default_run: Optional[str]):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"guardrail-dashboard/{G.VERSION}"

        def log_message(self, fmt: str, *args: Any) -> None:  # silence per-request logging
            return

        def _send(self, code: int, body: bytes, content_type: str) -> None:
            try:
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                # The browser navigated away or reloaded mid-response: nothing to report.
                pass

        def _cross_origin(self) -> bool:
            """A page on some other site must not be able to poke this panel."""
            origin = self.headers.get("Origin") or ""
            if not origin:
                return False
            try:
                host = (urlparse(origin).hostname or "").lower()
            except ValueError:
                return True
            return host not in {"127.0.0.1", "localhost", "::1"}

        def _bye(self) -> None:
            """Honour a goodbye only from a page this server has actually served.

            Without this, a tab left over from a previous panel sends its beacon into the
            freshly started one and closes it four seconds later.
            """
            warm = (time.time() - float(getattr(self.server, "started_at", 0) or 0)) > 10
            if not (getattr(self.server, "served_state", False) and warm):
                self._send(200, b'{"ok":true,"ignored":true}', "application/json")
                return
            setattr(self.server, "grace_until", time.time() + BYE_GRACE)
            self._send(200, b'{"ok":true}', "application/json")

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            query = parse_qs(parsed.query)

            if parsed.path == "/api/bye":
                # The page is closing. Stop unless something talks to us again during the
                # grace window (a reload, for instance, cancels this).
                self._bye()
                return

            setattr(self.server, "last_seen", time.time())
            setattr(self.server, "grace_until", None)

            if parsed.path in ("/", "/index.html"):
                # `</script>` inside a run id would end the inline config early.
                cfg = json.dumps({"run_id": default_run or ""}).replace("<", "\\u003c")
                html = INDEX_HTML.replace("__CFG__", cfg)
                self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
                return

            if parsed.path == "/api/state":
                setattr(self.server, "served_state", True)
                requested = _clean_run_id(query.get("run", [""])[0]) or _clean_run_id(default_run)
                run_id = requested
                try:
                    payload = _state_payload(paths, run_id)
                except Exception as exc:  # never let the UI die on a bad artifact
                    # `root` must survive the error path: the CLI identifies a panel by it.
                    payload = {"error": str(exc), "root": str(paths.root),
                               "generated_at": G.now_iso()}
                self._send(200, json.dumps(payload, default=str).encode("utf-8"),
                           "application/json; charset=utf-8")
                return

            if parsed.path == "/api/runs":
                self._send(200, json.dumps(_runs_payload(paths)).encode("utf-8"),
                           "application/json; charset=utf-8")
                return

            if parsed.path == "/api/code":
                file_arg = (query.get("file", [""])[0] or "").strip()
                line_arg = G._int_or_zero(query.get("line", ["0"])[0])
                self._send(200, json.dumps(_code_payload(paths, file_arg, line_arg),
                                           default=str).encode("utf-8"),
                           "application/json; charset=utf-8")
                return

            self._send(404, b'{"error":"not found"}', "application/json")

        def do_POST(self) -> None:  # noqa: N802
            # navigator.sendBeacon() always posts; treat it exactly like the GET form.
            if self._cross_origin():
                self._send(403, b'{"error":"cross-origin"}', "application/json")
                return
            parsed = urlparse(self.path)
            if parsed.path == "/api/bye":
                self._bye()
                return
            self._send(404, b'{"error":"not found"}', "application/json")

    return Handler


def _state_path(paths: G.Paths) -> Path:
    return paths.runs_root() / G.DASHBOARD_STATE


def _write_state(paths: G.Paths, port: int, url: str, run_id: Optional[str]) -> None:
    try:
        G.write_json(_state_path(paths), {"pid": os.getpid(), "port": port, "url": url,
                                         "run_id": run_id, "started_at": G.now_iso()})
    except OSError:
        pass


def _clear_state(paths: G.Paths, port: int) -> None:
    state = G.read_json(_state_path(paths), {}) or {}
    if G._int_or_zero(state.get("port")) == G._int_or_zero(port):
        try:
            _state_path(paths).unlink()
        except OSError:
            pass


def _panel_serves_root(port: int, root: Path) -> bool:
    """True if the dashboard on that port is serving this very project."""
    if not port:
        return False
    try:
        import urllib.request
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/api/state", timeout=0.8) as resp:
            if resp.status != 200:
                return False
            payload = json.loads(resp.read().decode("utf-8") or "{}")
    except Exception:
        return False
    try:
        if not isinstance(payload, dict):
            return False
        return Path(str(payload.get("root") or "")).resolve() == Path(root).resolve()
    except (OSError, ValueError, TypeError):
        return False


def _already_running(paths: G.Paths) -> Optional[int]:
    state = G.read_json(_state_path(paths), {}) or {}
    port = G._int_or_zero(state.get("port"))
    return port if _panel_serves_root(port, paths.root) else None


def serve(paths: G.Paths, run_id: Optional[str] = None, port: Optional[int] = None,
          open_browser: bool = True, block: bool = True,
          idle_timeout: float = IDLE_TIMEOUT) -> Optional[ThreadingHTTPServer]:
    """Start the dashboard. With ``block=False`` returns the server immediately."""
    existing = _already_running(paths)
    if not existing:
        # Give a sibling that is still starting a moment to claim the project.
        for _ in range(10):
            existing = _already_running(paths)
            if existing:
                break
            time.sleep(0.15)
    if existing:
        # Single instance per project: a second launch is a duplicate, not a second panel.
        print(f"[guardrail] dashboard already running on http://127.0.0.1:{existing}/")
        return None
    server, chosen = _bind_server(paths, run_id, port or DEFAULT_PORT)
    setattr(server, "last_seen", time.time())
    setattr(server, "grace_until", None)
    setattr(server, "started_at", time.time())
    setattr(server, "served_state", False)
    url = f"http://127.0.0.1:{chosen}/" + (f"?run={run_id}" if run_id else "")
    _write_state(paths, chosen, url, run_id)

    print()
    print(f"[guardrail] dashboard  ->  {url}")
    print(f"[guardrail] telemetry  ->  {G.recost_local_dir()}")
    if run_id:
        print(f"[guardrail] run        ->  {run_id}")
    print("[guardrail] Ctrl+C to stop the dashboard")
    print()

    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass

    def _watch() -> None:
        """Stop when the page said goodbye, or when nobody has looked at us for a while."""
        while True:
            time.sleep(0.5)
            now = time.time()
            grace = getattr(server, "grace_until", None)
            if grace and now >= grace:
                break
            if idle_timeout and now - getattr(server, "last_seen", now) > idle_timeout:
                break
        # Called from this thread, never from the one inside serve_forever().
        server.shutdown()

    if not block:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        threading.Thread(target=_watch, daemon=True).start()
        return server

    # Blocking mode: serve_forever owns the main thread, the watcher stops it from outside.
    threading.Thread(target=_watch, daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[guardrail] dashboard stopped")
    finally:
        server.server_close()
        _clear_state(paths, chosen)
    return None


def main(argv: Optional[List[str]] = None) -> int:
    G._reconfigure_stdout()
    parser = argparse.ArgumentParser(description="Local API cost dashboard.")
    parser.add_argument("--root", help="repository root")
    parser.add_argument("--run-id")
    parser.add_argument("--port", type=int)
    parser.add_argument("--no-open", action="store_true")
    parser.add_argument("--idle-timeout", type=float, default=IDLE_TIMEOUT,
                        help="stop after this many seconds without a request (0 = never)")
    args = parser.parse_args(argv)
    if args.port is not None and not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if not (args.idle_timeout >= 0):
        parser.error("--idle-timeout must be zero or a positive number")

    paths = G.Paths(Path(args.root) if args.root else None)
    serve(paths, run_id=args.run_id, port=args.port,
          open_browser=not args.no_open, block=True, idle_timeout=args.idle_timeout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
