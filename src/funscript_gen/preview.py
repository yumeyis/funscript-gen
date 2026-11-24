"""OFS-style preview player: video + live position bar + scrolling action timeline + speed heatmap.

Produces a self-contained HTML document; the web UI embeds it in an <iframe srcdoc> so its script runs.
"""

from __future__ import annotations

import html
import itertools
import json
import re

from funscript_gen import i18n
from funscript_gen.export.funscript import Funscript
from funscript_gen.multiaxis import AXIS_IDS, MAIN_AXIS

AXIS_STRIP_PX = 62  # what one axis strip adds to the player: its canvas (58 px) and the gap

_AXISBOX = r"""<label id="axisbox" style="display:none" title="@@preview.axis_title@@">@@preview.axis@@ <select id="axissel"></select>
      <span class="multi">@@preview.axis_keys@@</span></label>"""

# The read-only player (the 產生 tab): the scene and its navigation in the info line.
_SCENEBAR = r"""<span>@@preview.scene@@ <b id="iscene">-</b><span id="icheck"></span></span>
    <span id="scenenav" title="@@preview.scenenav_title@@">
      <button class="small" id="prevscene">@@preview.prev_scene@@</button> <button class="small" id="nextscene">@@preview.next_scene@@</button>
      @@preview.scene_keys@@</span>
    <button id="nextcheck" title="@@preview.nextcheck_title@@">@@preview.nextcheck@@</button>
    __AXISBOX__"""

# The editing player (the 編輯 tab): a side panel with the scene, the editing tools, the scene list and saving.
_SIDE = r"""<aside id="side">
 <div id="sidemain">
  <section class="card" id="cardscene">
    <div class="head"><b>@@preview.scene@@ <span id="iscene">-</span></b><span class="muted" id="iscenetime"></span><span id="icheck"></span></div>
    <div id="sceneinfo"></div>
    <details id="scenemore"><summary>@@preview.more@@</summary><div id="sceneinfomore"></div></details>
    <div class="row">
      <button class="primary" id="flipscene" title="@@preview.flipscene_title@@">@@preview.flipscene@@</button>
      <span id="scenenav" title="@@preview.scenenav_title@@">
        <button class="small" id="prevscene" title="@@preview.prev_scene@@">◀</button><button class="small" id="nextscene" title="@@preview.next_scene@@">▶</button></span>
      <button id="nextcheck" title="@@preview.nextcheck_title@@">@@preview.nextcheck@@</button>
    </div>
  </section>
  <section class="card" id="cardedit">
    <div class="row">
      <label title="@@preview.edit_title@@"><input type="checkbox" id="editon"> @@preview.edit@@</label>
      <button class="small" id="undo" title="@@preview.undo_title@@">@@preview.undo@@</button>
      <button class="small" id="redo" title="@@preview.redo_title@@">@@preview.redo@@</button>
      __AXISBOX__
    </div>
    <div class="row" id="axistools" style="display:none">
      <label title="@@preview.link_title@@"><input type="checkbox" id="linkaxes"> @@preview.link@@</label>
      <button class="small" id="follow" title="@@preview.follow_title@@">@@preview.follow@@</button>
      <button class="small" id="neutral" title="@@preview.neutral_title@@">@@preview.neutral@@</button>
      <button class="small" id="fillmain" title="@@preview.fillmain_title@@">@@preview.fillmain@@</button>
      <button class="small" id="copyspan" title="@@preview.copyspan_title@@">@@preview.copyspan@@</button>
      <button class="small" id="pastespan" title="@@preview.pastespan_title@@" disabled>@@preview.pastespan@@</button>
      <button class="small" id="relink" title="@@preview.relink_title@@" style="display:none">@@preview.relink@@</button>
    </div>
    <div class="row">
      <span title="@@preview.scale_title@@">@@preview.scale@@
        <button class="small" id="scaledown">−</button><button class="small" id="scaleup">+</button><b id="iscale"></b></span>
      <button class="small" id="mirror" title="@@preview.mirror_title@@">@@preview.mirror@@</button>
    </div>
    <div class="row" title="@@preview.peaks_title@@">
      @@preview.top@@ <input type="number" id="topval" min="0" max="100" value="100"><button class="small" id="settop">@@preview.set@@</button>
      @@preview.bottom@@ <input type="number" id="botval" min="0" max="100" value="0"><button class="small" id="setbot">@@preview.set@@</button>
    </div>
    <div id="note" role="status"></div>
  </section>
  <section class="card" id="cardlist">
    <div class="head"><b>@@preview.scenes@@</b><span class="muted" id="scenecount"></span></div>
    <div id="scenelist"></div>
  </section>
 </div>
 <div id="sidefoot">
  <section class="card" id="cardsave">
    <div class="row"><button class="primary" id="save" title="@@preview.save_title@@">@@preview.save@@</button><span id="iedit"></span>
      <button class="small" id="keysbtn" style="margin-left:auto">@@preview.keys_title@@</button></div>
  </section>
  <div id="keypop" hidden>
    <div id="help">
      <span>@@preview.help.select@@</span>
      <span>@@preview.help.move@@</span>
      <span>@@preview.help.add@@</span>
      <span>@@preview.help.delete@@</span>
      <span>@@preview.help.position@@</span>
      <span>@@preview.help.size@@</span>
      <span>@@preview.help.peaks@@</span>
      <span>@@preview.help.scope@@</span>
      <span>@@preview.help.flip@@</span>
      <span>@@preview.help.scenes@@</span>
      <span>@@preview.help.mirror@@</span>
      <span class="multi">@@preview.help.axes@@</span>
      <span class="multi">@@preview.help.axis_tools@@</span>
      <span class="multi">@@preview.help.axis_snap@@</span>
      <span>@@preview.help.undo@@</span>
      <span>@@preview.help.save@@</span>
    </div>
  </div>
 </div>
</aside>"""


_PLAYER = r"""<!doctype html>
<html lang="__LANG__">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>funscript preview</title>
<style>
:root {
  --bg: #ffffff; --panel: #f4f4f5; --text: #18181b; --muted: #71717a; --grid: #d4d4d8;
  --line: #ea580c; --axis: #2563eb; --ref: #52525b; --cursor: #dc2626; --scene: #a1a1aa; --fill: #ea580c;
  --check: rgba(234, 179, 8, .22); --checkline: #ca8a04; --accent: #4f46e5; --accent-text: #ffffff;
}
@media (prefers-color-scheme: dark) {
  :root { --bg: #0b0f19; --panel: #1f2937; --text: #e5e7eb; --muted: #9ca3af; --grid: #374151;
          --line: #fb923c; --axis: #60a5fa; --ref: #9ca3af; --cursor: #f87171; --scene: #6b7280; --fill: #fb923c;
          --check: rgba(250, 204, 21, .18); --checkline: #facc15; --accent: #6366f1; }
}
* { box-sizing: border-box; }
html, body { height: 100%; }
body { margin: 0; background: var(--bg); color: var(--text); font: 13px/1.4 system-ui, sans-serif; }
#wrap { display: flex; flex-direction: column; gap: 6px; padding: 6px; }
#main { display: flex; flex-direction: column; gap: 6px; min-width: 0; }
#top { display: flex; gap: 6px; align-items: stretch; }
#vwrap { flex: 1; min-width: 0; position: relative; display: flex; }
#video { width: 100%; max-height: calc(100vh - 380px - __AXH__px);  /* the iframe grows with the axis strips: the video does not */ background: #000; border-radius: 6px; }
#roi { position: absolute; pointer-events: none; display: none; background: none; border-radius: 0; }  /* over the video */
#bar { width: 56px; background: var(--panel); border-radius: 6px; position: relative; overflow: hidden; }
#barfill { position: absolute; left: 0; right: 0; bottom: 0; background: var(--fill); opacity: .85; }
#barref { position: absolute; left: 0; right: 0; height: 3px; background: var(--ref); display: none; }
#barval { position: absolute; top: 4px; width: 100%; text-align: center; font-weight: 600;
          font-variant-numeric: tabular-nums; mix-blend-mode: difference; color: #fff; }
canvas { width: 100%; display: block; background: var(--panel); border-radius: 6px; cursor: pointer; }
#timeline { height: 190px; }
#axes { display: flex; flex-direction: column; gap: 4px; }
canvas.axis { height: 58px; }
#overview { height: 34px; }
#info { display: flex; flex-wrap: wrap; gap: 4px 16px; color: var(--muted); font-variant-numeric: tabular-nums; }
#info b { color: var(--text); font-weight: 600; }
#err { color: var(--cursor); display: none; }
.key { border: 1px solid var(--grid); border-radius: 3px; padding: 0 4px; }
#nextcheck { display: none; font: inherit; color: var(--text); background: var(--check); border: 1px solid var(--checkline);
             border-radius: 4px; padding: 0 8px; cursor: pointer; }
#icheck { color: var(--checkline); font-weight: 600; }
#iedit { color: var(--cursor); font-weight: 600; }
button.small { font: inherit; color: var(--text); background: var(--panel); border: 1px solid var(--grid);
               border-radius: 4px; padding: 0 6px; cursor: pointer; }
input[type=number] { font: inherit; width: 3.5em; color: var(--text); background: var(--panel);
                     border: 1px solid var(--grid); border-radius: 4px; padding: 0 2px; }
#help { display: flex; flex-direction: column; gap: 3px; padding: 2px 0; font-variant-numeric: tabular-nums; }
.multi { display: none; }
body.axes-on .multi { display: inline; }
select { font: inherit; color: var(--text); background: var(--panel); border: 1px solid var(--grid);
         border-radius: 4px; padding: 0 2px; max-width: 100%; }
.editkeys { display: none; }
body.editing .editkeys { display: inline; }
body.editing #timeline { outline: 2px solid var(--line); cursor: crosshair; }
body.editing #bar { cursor: ns-resize; }
/* The editing layout: everything in one window (the page gives the iframe the window's height). The video takes
   what the timeline, the strips and the info line leave; the side panel scrolls inside itself when it is too tall. */
body.edit { overflow: hidden; }
body.edit #wrap { display: grid; grid-template-columns: minmax(0, 1fr) 6px var(--sidew, 330px); grid-template-rows: minmax(0, 1fr); height: 100vh; gap: 8px; }
body.edit #main { min-height: 0; }
body.edit #top { flex: 1 1 0; min-height: 100px; }
body.edit #vwrap { min-height: 0; }
body.edit #video { height: 100%; max-height: none; min-height: 0; object-fit: contain; }
body.edit #timeline { height: var(--tlh, clamp(100px, 26vh, 190px)); flex: none; }
/* The two splitters (editing layout only): video | timeline (height) and main | side panel (width); double-click resets. */
.split { display: none; background: var(--grid); border-radius: 3px; opacity: .45; touch-action: none; }
.split:hover, .split.drag { background: var(--accent); opacity: 1; }
body.edit .split { display: block; }
#splitv { flex: none; height: 6px; cursor: ns-resize; margin: -2px 0; }
#splith { cursor: ew-resize; }
body.edit #overview, body.edit canvas.axis { flex: none; }
#side { display: flex; flex-direction: column; gap: 6px; min-height: 0; overflow: hidden; }
/* The scenes and tools scroll inside themselves when the window is low; saving and the keys stay at the bottom. */
#sidemain { display: flex; flex-direction: column; gap: 6px; flex: 1 1 0; min-height: 0; overflow-y: auto; }
#sidefoot { display: flex; flex-direction: column; gap: 6px; flex: none; position: relative; }
#side { position: relative; }
.card { background: var(--panel); border-radius: 8px; padding: 8px; display: flex; flex-direction: column; gap: 6px; flex: none; }
.card .row { display: flex; flex-wrap: wrap; gap: 4px 8px; align-items: center; }
.card .head { display: flex; flex-wrap: wrap; gap: 2px 8px; align-items: baseline; }
.card button, .card select { min-height: 24px; }
button.primary { font: inherit; font-weight: 600; color: var(--accent-text); background: var(--accent); border: 0;
                 border-radius: 6px; padding: 4px 10px; cursor: pointer; }
button.primary:disabled { opacity: .5; cursor: default; }
button.primary.dirty { background: var(--cursor); }
#sceneinfo { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 1px 8px; font-size: 12px; }
#sceneinfo span { color: var(--muted); white-space: nowrap; }
#sceneinfo b { text-align: right; font-weight: 500; min-width: 0; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
#cardlist { flex: 1 1 84px; min-height: 84px; }
#scenelist { position: relative; flex: 1; min-height: 0; overflow-y: auto; border-radius: 4px; }
.srow { display: flex; gap: 8px; align-items: center; padding: 1px 4px; cursor: pointer; border-radius: 4px; font-variant-numeric: tabular-nums; }
.srow:hover { background: color-mix(in srgb, var(--text) 8%, transparent); }
.srow.cur { background: color-mix(in srgb, var(--accent) 24%, transparent); font-weight: 600; }
.srow .sn { min-width: 3.2em; }
.srow .sf { flex: 1; color: var(--checkline); font-size: 12px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.srow.flipped .sf { color: var(--cursor); }
.srow button { padding: 0 5px; line-height: 1.1; min-height: 18px !important; }
#note { color: var(--checkline); font-weight: 600; }
#note:empty { display: none; }
/* The keys: a popover over the side panel, above the save bar (Esc, a click elsewhere or the button closes it). */
#keypop { position: absolute; left: 0; right: 0; bottom: calc(100% + 6px); z-index: 20; max-height: min(70vh, 460px); overflow-y: auto;
          background: var(--bg); border: 1px solid var(--grid); border-radius: 8px; padding: 6px 10px; box-shadow: 0 4px 16px rgba(0, 0, 0, .3); }
#keypop[hidden] { display: none; }
#scenemore summary { cursor: pointer; font-size: 12px; color: var(--muted); }
#scenemore { font-size: 12px; }
#sceneinfomore { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 1px 8px; }
#sceneinfomore span { color: var(--muted); white-space: nowrap; }
#sceneinfomore b { text-align: right; font-weight: 500; min-width: 0; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.card .row input[type=number] { width: 3.8em; }
.muted { color: var(--muted); }
</style>
</head>
<body class="__BODYCLS__">
<div id="wrap">
<div id="main">
  <div id="top">
    <div id="vwrap"><video id="video" controls preload="metadata" src="__VIDEO__"></video><canvas id="roi"></canvas></div>
    <div id="bar" title="@@preview.bar_title@@"><div id="barfill"></div><div id="barref"></div><div id="barval">-</div></div>
  </div>
  <div id="splitv" class="split" title="@@preview.split_v_title@@"></div>
  <div id="err">@@preview.err@@</div>
  <canvas id="timeline" title="@@preview.timeline_title@@"></canvas>
  <div id="axes">__AXES__</div>
  <canvas id="overview" title="@@preview.overview_title@@"></canvas>
  <div id="info">
    <span>@@preview.time@@ <b id="itime">0:00.000</b></span>
    __SCENEBAR__
    <span>@@preview.position@@ <b id="ipos">-</b></span>
    <span>@@preview.speed@@ <b id="ispeed">-</b> @@preview.speed_unit@@</span>
    <span>@@preview.actions@@ <b id="icount">__COUNT__</b></span>
    <span>@@preview.window@@ <b id="iwin">10</b> @@preview.seconds@@</span>
    <span title="@@preview.rate@@">@@preview.rate@@
      <button class="small" id="slower">−</button> <b id="irate">1×</b> <button class="small" id="faster">+</button>
      @@preview.rate_keys@@</span>
    <label id="roilabel" title="@@preview.roi_title@@">
      <input type="checkbox" id="roion" checked> @@preview.roi@@<b id="iroi"></b></label>
    <span>@@preview.keys@@</span>
    __EDITKEYS__
  </div>
</div>
<div id="splith" class="split" title="@@preview.split_h_title@@"></div>
__SIDE__
</div>
<script>
const DATA = __DATA__;
const I18N = __I18N__;  // the language pack's preview.js.* texts
const EDITABLE = DATA.editable;  // the 編輯 tab's player; the 產生 tab's only shows (its page has none of the editing controls)
const $ = id => document.getElementById(id) || document.createElement("span");  // a control the page does not have: a stand-in
function T(key, p) { let s = I18N[key] || key; for (const k in p || {}) s = s.split("{" + k + "}").join(p[k]); return s; }
// The axes of the script: the main one (L0) and the others, in the order of DATA.catalog. One of them is the current
// axis: its actions (`acts`) are in the timeline and the editing tools work on them; the others are strips.
const L0 = DATA.actions, ref = DATA.reference, scenes = DATA.scenes, sceneList = DATA.scene_list;
const MAIN = "L0", multi = DATA.axes.length > 0 || EDITABLE;  // an editing player can always add axes
const axisInfo = [{ id: MAIN, label: DATA.main_label.slice(MAIN.length + 1), actions: L0, manual: false }, ...DATA.axes];
for (const a of axisInfo) a.orig = JSON.stringify(a.actions);  // to tell an axis that was edited from one that was edited back
let acts = L0, curId = MAIN;  // acts: the current axis's action array, changed in place, never replaced
let flipSet = new Set(sceneList.filter(x => x.flipped).map(x => x.i)), savedFlip = new Set(flipSet);  // the scenes flipped now, and as saved
const isFlipped = x => flipSet.has(x.i);
const checks = sceneList.filter(x => (x.check || x.unsure) && !x.flipped);  // possibly upside down or no evidence for the direction, not flipped since
const hasRegions = sceneList.some(x => x.region);
const video = $("video");
const tl = $("timeline"), ov = $("overview");
let axCanvas = Array.from(document.querySelectorAll("canvas.axis"));  // one strip per axis that is not the current one
let stripAxes = axisInfo.slice(1);  // the axes the strips show, in the same order
const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
let windowS = 10;

function posAt(a, t) {  // linear interpolation of position at time t (ms)
  if (!a.length) return null;
  if (t <= a[0].at) return a[0].pos;
  if (t >= a[a.length - 1].at) return a[a.length - 1].pos;
  let lo = 0, hi = a.length - 1;
  while (hi - lo > 1) { const m = (lo + hi) >> 1; if (a[m].at <= t) lo = m; else hi = m; }
  const p = a[lo], q = a[hi];
  return p.pos + (q.pos - p.pos) * (t - p.at) / Math.max(1, q.at - p.at);
}
function sceneAt(t) {  // the scene playing at t (ms): the last one starting at or before it
  let s = null;
  for (const x of sceneList) { if (x.at <= t) s = x; else break; }
  return s;
}
function sceneEnd(s) {
  const k = sceneList.indexOf(s);
  return k + 1 < sceneList.length ? sceneList[k + 1].at : duration();
}
const queue = [...checks.filter(x => x.check), ...checks.filter(x => !x.check)];  // scenes with evidence against the direction first, then those with none
function nextCheck() {  // the next scene in the queue after the one playing (the first when it is not in it), wrapping around
  const open = queue.filter(x => !isFlipped(x));  // one flipped since is done with
  if (!open.length) return;
  const k = open.indexOf(sceneAt(video.currentTime * 1000));
  const s = open[(k + 1) % open.length];
  video.currentTime = s.at / 1000;
  video.play().catch(() => {});
}
function jumpScene(fwd) {  // to the start of the next scene, or of the one before the scene playing
  const starts = [0, ...scenes], t = video.currentTime * 1000 + 1;  // + 1: a seek to a start can land just before it
  const k = starts.filter(s => s <= t).length - 1 + (fwd ? 1 : -1);
  if (k < starts.length) video.currentTime = starts[Math.max(0, k)] / 1000;
}
function speedAt(a, t) {
  if (a.length < 2) return 0;
  let i = a.findIndex(x => x.at > t);
  if (i <= 0) return 0;
  return Math.abs(a[i].pos - a[i - 1].pos) / Math.max(1, a[i].at - a[i - 1].at) * 1000;
}
function speedColor(v) {  // OFS-like heat: slow blue -> green -> yellow -> red
  const h = 240 - Math.min(1, v / 500) * 240;
  return `hsl(${h}, 85%, 50%)`;
}
function fmt(ms) {
  const s = Math.max(0, ms) / 1000, m = Math.floor(s / 60);
  return `${m}:${(s - m * 60).toFixed(3).padStart(6, "0")}`;
}
function setup(c) {
  const r = c.getBoundingClientRect(), d = window.devicePixelRatio || 1;
  if (c.width !== Math.round(r.width * d) || c.height !== Math.round(r.height * d)) {
    c.width = Math.round(r.width * d); c.height = Math.round(r.height * d);
  }
  const g = c.getContext("2d"); g.setTransform(d, 0, 0, d, 0, 0);
  return [g, r.width, r.height];
}
function duration() {
  const last = Math.max(L0.length ? L0[L0.length - 1].at : 0, ref.length ? ref[ref.length - 1].at : 0);
  return isFinite(video.duration) && video.duration > 0 ? video.duration * 1000 : last + 1000;
}

function drawSeries(g, a, t0, t1, x, y, color, width, dots) {
  if (!a.length) return;
  let i = 0;
  while (i < a.length - 1 && a[i + 1].at < t0) i++;
  g.strokeStyle = color; g.lineWidth = width; g.beginPath();
  let started = false;
  for (let j = i; j < a.length; j++) {
    const px = x(a[j].at), py = y(a[j].pos);
    started ? g.lineTo(px, py) : g.moveTo(px, py); started = true;
    if (a[j].at > t1) break;
  }
  g.stroke();
  if (dots) {
    g.fillStyle = color;
    for (let j = i; j < a.length && a[j].at <= t1; j++) {
      g.beginPath(); g.arc(x(a[j].at), y(a[j].pos), 3, 0, 2 * Math.PI); g.fill();
    }
  }
}

function geom(t) {  // the timeline's mapping between (ms, pos) and canvas pixels around time t
  const r = tl.getBoundingClientRect(), w = r.width, h = r.height;
  const pad = 14, half = windowS * 500, t0 = t - half, t1 = t + half;
  return { w, h, t0, t1, x: ms => (ms - t0) / (t1 - t0) * w, y: p => pad + (1 - p / 100) * (h - 2 * pad),
           ms: px => t0 + px / w * (t1 - t0), pos: py => Math.round(Math.min(100, Math.max(0, (1 - (py - pad) / (h - 2 * pad)) * 100))) };
}
function drawTimeline(t) {
  const [g, w, h] = setup(tl);
  const { t0, t1, x, y } = geom(t);
  g.clearRect(0, 0, w, h);
  g.strokeStyle = css("--grid"); g.lineWidth = 1; g.fillStyle = css("--muted"); g.font = "10px system-ui";
  for (const p of [0, 50, 100]) { g.beginPath(); g.moveTo(0, y(p)); g.lineTo(w, y(p)); g.stroke(); g.fillText(p, 3, y(p) - 2); }
  const step = windowS > 30 ? 5000 : windowS > 12 ? 2000 : 1000;
  for (let s = Math.ceil(t0 / step) * step; s <= t1; s += step) {
    if (s < 0) continue;
    g.beginPath(); g.moveTo(x(s), h - 10); g.lineTo(x(s), h); g.stroke();
    g.fillText(fmt(s).replace(/\.\d+$/, ""), x(s) + 2, h - 2);
  }
  if (multi) {
    g.fillStyle = css("--text"); g.font = "600 11px system-ui";
    g.fillText(axisTitle(curAxis()) + (editing ? T("preview.js.editing") : ""), 30, 12);
  }
  g.fillStyle = css("--check");
  for (const s of checks) { if (isFlipped(s)) continue; const a = x(s.at), b = x(sceneEnd(s)); if (b > 0 && a < w) g.fillRect(a, 0, b - a, h); }
  g.setLineDash([4, 4]); g.strokeStyle = css("--scene");
  for (const s of scenes) if (s > t0 && s < t1) { g.beginPath(); g.moveTo(x(s), 0); g.lineTo(x(s), h); g.stroke(); }
  g.setLineDash([]);
  if (curId === MAIN) drawSeries(g, ref, t0, t1, x, y, css("--ref"), 1.2, false);
  else {  // the stroke as the faint guide of another axis
    g.globalAlpha = .35; drawSeries(g, L0, t0, t1, x, y, css("--line"), 1.2, false);
    if (editing) {  // where new points go: the main axis's action times
      g.globalAlpha = .22; g.strokeStyle = css("--line"); g.lineWidth = 1;
      for (const a of L0) if (a.at >= t0 && a.at <= t1) { g.beginPath(); g.moveTo(x(a.at), 0); g.lineTo(x(a.at), h); g.stroke(); }
    }
    g.globalAlpha = 1;
  }
  drawSeries(g, acts, t0, t1, x, y, css(curId === MAIN ? "--line" : "--axis"), 2, true);
  if (editing && selected.size) {
    g.strokeStyle = css("--text"); g.lineWidth = 2;
    for (const a of selected) if (a.at >= t0 && a.at <= t1) { g.beginPath(); g.arc(x(a.at), y(a.pos), 7, 0, 2 * Math.PI); g.stroke(); }
    g.fillStyle = css("--text"); g.font = "11px system-ui";
    const a = [...selected][0];
    g.fillText(selected.size > 1 ? T("preview.js.selected", {n: selected.size}) : `${fmt(a.at)}  ${a.pos}`,
               Math.min(w - 120, Math.max(0, x(a.at) + 10)), Math.max(12, y(a.pos) - 10));
  }
  if (band) {
    g.strokeStyle = css("--text"); g.lineWidth = 1; g.setLineDash([3, 3]);
    g.strokeRect(x(band.ms0), y(band.pos0), x(band.ms1) - x(band.ms0), y(band.pos1) - y(band.pos0));
    g.setLineDash([]);
  }
  g.strokeStyle = css("--cursor"); g.lineWidth = 2;
  g.beginPath(); g.moveTo(w / 2, 0); g.lineTo(w / 2, h); g.stroke();
}

// The axes that are not the current one: one strip each under the timeline, in the same time window and with the same
// cursor. Clicking a strip's label makes its axis the current one.
function curAxis() { return axisInfo.find(a => a.id === curId); }
function axisTitle(a) { return a.id + " " + a.label; }
function axisKey(a) { const k = axisInfo.indexOf(a); return k < 9 ? String(k + 1) + " " : ""; }
function axisStatus(a) {  // only where the axes are derived from the stroke (the 產生 tab)
  if (!DATA.axis_auto || a.id === MAIN) return "";
  if (relinked.has(a.id)) return T("preview.js.relinked");
  if (a.manual || a.added || touched.has(a.id)) return T("preview.js.manual");
  return T(touched.has(MAIN) && !LIVE.includes(a.id) ? "preview.js.auto_pending" : "preview.js.auto");
}
function drawAxes(t) {
  if (!stripAxes.length) return;
  const { t0, t1, x } = geom(t);
  stripAxes.forEach((ax, k) => {
    const c = axCanvas[k], [g, w, h] = setup(c), pad = 6, y = p => pad + (1 - p / 100) * (h - 2 * pad);
    const color = css(ax.id === MAIN ? "--line" : "--axis");
    g.clearRect(0, 0, w, h);
    g.strokeStyle = css("--grid"); g.lineWidth = 1;
    for (const p of [0, 50, 100]) { g.beginPath(); g.moveTo(0, y(p)); g.lineTo(w, y(p)); g.stroke(); }
    drawSeries(g, ax.actions, t0, t1, x, y, color, 1.8, false);
    g.strokeStyle = css("--cursor"); g.lineWidth = 2;
    g.beginPath(); g.moveTo(w / 2, 0); g.lineTo(w / 2, h); g.stroke();
    const p = posAt(ax.actions, t);
    if (p !== null) { g.fillStyle = color; g.beginPath(); g.arc(w / 2, y(p), 4, 0, 2 * Math.PI); g.fill(); }
    const status = axisStatus(ax);
    const label = axisKey(ax) + axisTitle(ax) + "  " + (p === null ? "-" : Math.round(p)) + (status ? "  " + status : "");
    g.font = "600 11px system-ui";
    const lw = g.measureText(label).width + 8;
    g.globalAlpha = .85; g.fillStyle = css("--panel"); g.fillRect(28, 2, lw, 15); g.globalAlpha = 1;
    g.fillStyle = css("--text"); g.fillText(label, 32, 13);
    c._label = [28, 28 + lw, 2, 17];  // where a click switches to this axis
  });
}

let heat = null;  // cached overview background
function drawOverview(t) {
  const [g, w, h] = setup(ov);
  const dur = duration();
  if (!heat || heat.w !== w || heat.dur !== dur) {
    const off = document.createElement("canvas"), d = window.devicePixelRatio || 1;
    off.width = Math.round(w * d); off.height = Math.round(h * d);
    const o = off.getContext("2d"); o.setTransform(d, 0, 0, d, 0, 0);
    for (let i = 1; i < L0.length; i++) {
      const a = L0[i - 1], b = L0[i];
      const v = Math.abs(b.pos - a.pos) / Math.max(1, b.at - a.at) * 1000;
      o.fillStyle = speedColor(v);
      const x0 = a.at / dur * w, x1 = Math.max(x0 + 0.5, b.at / dur * w);
      o.fillRect(x0, 0, x1 - x0, h);
    }
    o.strokeStyle = "rgba(255,255,255,.55)"; o.lineWidth = 1; o.beginPath();
    L0.forEach((a, i) => { const px = a.at / dur * w, py = 2 + (1 - a.pos / 100) * (h - 4); i ? o.lineTo(px, py) : o.moveTo(px, py); });
    o.stroke();
    heat = { w, dur, canvas: off };
  }
  g.clearRect(0, 0, w, h);
  g.drawImage(heat.canvas, 0, 0, w, h);
  g.fillStyle = css("--checkline");
  for (const s of checks) { if (isFlipped(s)) continue; const a = s.at / dur * w; g.fillRect(a, 0, Math.max(2, sceneEnd(s) / dur * w - a), 4); }
  g.fillStyle = "rgba(0,0,0,.18)"; g.fillRect(t / dur * w - windowS * 500 / dur * w, 0, windowS * 1000 / dur * w, h);
  g.strokeStyle = css("--cursor"); g.lineWidth = 2;
  g.beginPath(); g.moveTo(t / dur * w, 0); g.lineTo(t / dur * w, h); g.stroke();
}

const roiCanvas = $("roi"), roiOn = $("roion");
function regionsAt(sc, t) {  // [[box 0..1 or null = whole frame, label, in use], ...] of the scene at t
  const r = sc && sc.region;
  if (!r) return [];
  if (!r.hybrid) return [[r.box, T("preview.js.region"), true]];
  let focus = false;  // the nearest key frame's decision, as frame_choice
  if (r.box && r.dec.length) focus = r.dec.reduce((a, b) => Math.abs(b[0] - t) < Math.abs(a[0] - t) ? b : a)[1];
  const out = [[r.alt, T("preview.js.region_general"), !focus]];
  if (r.box) out.push([r.box, T("preview.js.region_genital"), focus]);
  return out;
}
function axisText(ax) {  // the scene's initial axis for the info bar
  const source = T("preview.js.tilt_" + ax.source);
  return T("preview.js.tilt", {tilt: (ax.tilt > 0 ? "+" : "") + ax.tilt.toFixed(0),
    source: ax.from == null ? source : T("preview.js.tilt_from", {source: source, at: (ax.from / 1000).toFixed(1)})});
}
function rotAt(ax, t) {  // the measured rotation nearest to t (within 1.5 s): {d: degrees from the initial axis, l: the penis's line now}, or null
  const r = ax && ax.rot;
  if (!r || !r.t.length) return null;
  let lo = 0, hi = r.t.length - 1;
  while (lo < hi) { const m = (lo + hi) >> 1; if (r.t[m] < t) lo = m + 1; else hi = m; }
  if (lo > 0 && t - r.t[lo - 1] < r.t[lo] - t) lo--;
  return Math.abs(r.t[lo] - t) <= 1500 ? {d: r.d[lo], l: r.l[lo]} : null;
}
function rotText(rot) {  // the rotation at the cursor for the info bar and the label on the line
  return T("preview.js.rotation", {delta: (rot.d > 0 ? "+" : "") + rot.d.toFixed(0)});
}
function drawRegions(t) {
  const show = hasRegions && roiOn.checked;
  roiCanvas.style.display = show ? "block" : "none";
  const sc = sceneAt(t), shown = show ? regionsAt(sc, t) : [], ax = show && sc && sc.region ? sc.region.axis : null;
  const rotNow = ax ? rotAt(ax, t) : null;
  $("iroi").textContent = shown.length
    ? T("preview.js.colon") + shown.filter(x => x[2]).map(x => x[1] + (x[0] ? "" : T("preview.js.whole_frame"))).join("")
      + (ax ? " · " + axisText(ax) + (rotNow ? " · " + rotText(rotNow) : "") : "") : "";
  if (!show) return;
  roiCanvas.style.left = video.offsetLeft + "px"; roiCanvas.style.top = video.offsetTop + "px";
  roiCanvas.style.width = video.clientWidth + "px"; roiCanvas.style.height = video.clientHeight + "px";
  const [g, w, h] = setup(roiCanvas);
  g.clearRect(0, 0, w, h);
  if (!video.videoWidth) return;
  const k = Math.min(w / video.videoWidth, h / video.videoHeight);  // the picture inside the element (contain)
  const pw = video.videoWidth * k, ph = video.videoHeight * k, ox = (w - pw) / 2, oy = (h - ph) / 2;
  g.font = "600 12px system-ui"; g.textBaseline = "top";
  for (const [box, label, used] of shown) {
    const [x1, y1, x2, y2] = box || [0, 0, 1, 1];
    const x = ox + x1 * pw, y = oy + y1 * ph, bw = (x2 - x1) * pw, bh = (y2 - y1) * ph;
    if (!used) {  // dark under the dashes, so they show on bright pictures too
      g.setLineDash([]); g.lineWidth = 3; g.strokeStyle = "rgba(0,0,0,.45)"; g.strokeRect(x + 1.5, y + 1.5, bw - 3, bh - 3);
    }
    g.setLineDash(used ? [] : [6, 4]); g.lineWidth = used ? 3 : 1.5;
    g.strokeStyle = used ? css("--line") : "rgba(255,255,255,.9)";
    g.strokeRect(x + 1.5, y + 1.5, bw - 3, bh - 3);
    g.setLineDash([]); g.fillStyle = "rgba(0,0,0,.6)";
    const tw = g.measureText(label).width + 8;
    g.fillRect(x + 2, y + 2, tw, 17);
    g.fillStyle = used ? css("--line") : "#fff"; g.fillText(label, x + 6, y + 4);
  }
  const stroke = (line, width, color, dash) => {  // a line of the picture's 0..1 coordinates, with a dark edge under it
    const [tx0, ty0, bx0, by0] = line;
    g.lineCap = "round";
    for (const [w, c] of [[width + 2.5, "rgba(0,0,0,.55)"], [width, color]]) {
      g.setLineDash(dash && w === width ? [6, 4] : []); g.lineWidth = w; g.strokeStyle = c;
      g.beginPath(); g.moveTo(ox + bx0 * pw, oy + by0 * ph); g.lineTo(ox + tx0 * pw, oy + ty0 * ph); g.stroke();
    }
    g.setLineDash([]);
  };
  const label = (text, line, color) => {
    const tw = g.measureText(text).width + 8, tx = line[0] * pw, ty = line[1] * ph;
    const lx = Math.min(Math.max(ox + tx - tw / 2, ox), ox + pw - tw), ly = Math.max(oy + ty - 22, oy);
    g.fillStyle = "rgba(0,0,0,.6)"; g.fillRect(lx, ly, tw, 17);
    g.fillStyle = color; g.fillText(text, lx + 4, ly + 2);
  };
  if (ax && ax.line && (ax.from == null || t >= ax.from)) {  // the initial axis, on the penis, from where it shows (thin and dashed: the zero of the rotation)
    stroke(ax.line, 1.5, "rgba(255,255,255,.9)", true);
    if (!rotNow) label(axisText(ax), ax.line, "#fff");
  }
  if (rotNow) {  // the axis as it is measured now (yellow), with its rotation
    stroke(rotNow.l, 2.5, "#ffd400", false);
    g.fillStyle = "#ffd400"; g.beginPath(); g.arc(ox + rotNow.l[0] * pw, oy + rotNow.l[1] * ph, 4, 0, 2 * Math.PI); g.fill();
    label(rotText(rotNow), rotNow.l, "#ffd400");
  }
}
// The side panel (the editing player): the scene playing, with what is known about it, and the list of the scenes.
let shownScene;  // the scene the panel shows (undefined: none yet)
const sceneRows = [];
const clock = ms => fmt(ms).replace(/\.\d+$/, "");
function buildScenes() {
  const box = $("scenelist");
  for (const x of sceneList) {
    const row = document.createElement("div"), n = document.createElement("span"), at = document.createElement("span");
    const flag = document.createElement("span"), flip = document.createElement("button");
    row.className = "srow"; n.className = "sn"; flag.className = "sf"; flip.className = "small";
    n.textContent = "#" + x.i; at.textContent = clock(x.at); flip.textContent = "⇅"; flip.title = T("preview.js.flip_row");
    flip.addEventListener("click", e => { e.stopPropagation(); flipScene(x); });
    row.addEventListener("click", () => { video.currentTime = x.at / 1000; });
    row.append(n, at, flag, flip); box.append(row);
    sceneRows.push({ x, row, flag });
  }
  $("scenecount").textContent = T("preview.js.scene_count", { n: sceneList.length });
}
function showScenes() {  // the marks of the rows: flipped, to check, no evidence for the direction
  for (const r of sceneRows) {
    const flipped = isFlipped(r.x);
    r.row.classList.toggle("flipped", flipped);
    r.flag.textContent = flipped ? T("preview.js.flipped_short") : r.x.check ? T("preview.js.check_short") : r.x.unsure ? T("preview.js.unsure_short") : "";
  }
}
function showScene(sc) {  // the scene playing changed
  const box = $("sceneinfo"), info = (sc && DATA.scene_info[sc.i]) || {};
  $("iscenetime").textContent = sc ? clock(sc.at) + " – " + clock(sceneEnd(sc)) : "";
  box.textContent = ""; $("sceneinfomore").textContent = "";
  Object.keys(info).forEach((k, n) => {  // the first rows are always shown, the rest are under the details toggle
    const a = document.createElement("span"), b = document.createElement("b");
    a.textContent = k; b.textContent = info[k]; b.title = info[k];
    (n < DATA.info_main ? box : $("sceneinfomore")).append(a, b);
  });
  $("scenemore").style.display = Object.keys(info).length > DATA.info_main ? "" : "none";
  const list = $("scenelist");
  sceneRows.forEach(r => r.row.classList.toggle("cur", r.x === sc));
  const cur = sceneRows.find(r => r.x === sc);
  if (cur && (cur.row.offsetTop < list.scrollTop || cur.row.offsetTop + cur.row.offsetHeight > list.scrollTop + list.clientHeight))
    list.scrollTop = cur.row.offsetTop - list.clientHeight / 2;
}
if (EDITABLE) { buildScenes(); showScenes(); }
if (EDITABLE) {  // the keys popover, and whether the scene details are open (remembered)
  const pop = $("keypop"), more = $("scenemore");
  const closeKeys = () => { pop.hidden = true; };
  $("keysbtn").addEventListener("click", e => { e.stopPropagation(); pop.hidden = !pop.hidden; });
  document.addEventListener("click", e => { if (!pop.contains(e.target)) closeKeys(); });
  document.addEventListener("keydown", e => { if (e.key === "Escape") closeKeys(); }, true);
  try { more.open = localStorage.getItem("funscript-gen-scene-more") === "1"; } catch (_) {}
  more.addEventListener("toggle", () => { try { localStorage.setItem("funscript-gen-scene-more", more.open ? "1" : "0"); } catch (_) {} });
}
const fill = $("barfill"), refm = $("barref"), val = $("barval");
function frame() {
  if (!tl.getBoundingClientRect().width) { requestAnimationFrame(frame); return; }  // hidden (other tab): nothing to draw
  const t = video.currentTime * 1000;
  const p = posAt(acts, t), rp = curId === MAIN ? posAt(ref, t) : null;  // the reference is the main axis's
  fill.style.height = p === null ? "0" : p + "%";
  val.textContent = p === null ? "-" : Math.round(p);
  if (rp !== null) { refm.style.display = "block"; refm.style.bottom = `calc(${rp}% - 1px)`; } else refm.style.display = "none";
  $("itime").textContent = fmt(t);
  $("ipos").textContent = p === null ? "-" : Math.round(p) + (rp !== null ? T("preview.js.reference", {n: Math.round(rp)}) : "");
  $("ispeed").textContent = Math.round(speedAt(acts, t));
  $("icount").textContent = acts.length;
  const sc = sceneAt(t);
  $("iscene").textContent = sc === null ? "-" : sc.i + (isFlipped(sc) ? T("preview.js.flipped") : "");
  $("icheck").textContent = sc !== null && checks.includes(sc) && !isFlipped(sc) ? T(sc.check ? "preview.js.check" : "preview.js.unsure") : "";
  if (sc !== shownScene) { shownScene = sc; showScene(sc); }
  $("iscale").textContent =
    scaled && scaled.at === dirty && scaled.key === target().key ? ` ×${scaled.factor.toFixed(2)}` : "";
  drawTimeline(t); drawAxes(t); drawOverview(t); drawRegions(t);
  requestAnimationFrame(frame);
}

// Editing: the actions of the current axis are changed in place; window.getEdits() gives the axes that were edited to
// the page around the player (the 儲存編輯 / 反轉 buttons), or null when nothing changed.
// The selection is a set of the action objects themselves, so it survives the inserts and deletes around it.
let editing = false, selected = new Set(), drag = null, band = null, pan = null, barDrag = null, held = false, dirty = 0;
// touched: the axes edited since the player was made or saved; relinked: those given back to the automatic derivation.
// undo and redo are shared by all the axes: each entry is a state before (or after) an edit: the axis, its actions,
// whether it was relinked, the scenes flipped, whether the main axis was edited by hand and the count of edits
// ({axis, added} for an axis added: undoing it removes the axis). handMain: the main axis was edited by something other
// than a flip, which the page needs to know when it saves (a flip alone is made again from the scenes there).
const undo = [], redo = [], touched = new Set(), relinked = new Set(), editOn = $("editon");
let handMain = false, steps = 0, savedSteps = 0;  // steps: the edits made; savedSteps: as saved
// The 產生 tab's axes that follow the stroke (pitch, surge) are derived again here as the main axis changes, the way
// axes.coupled and axes.simplify do (the page derives them again from the saved script, so this is what it will give,
// up to a rounding of .5). The twist and the roll come from the scenes and wait for the save.
const LIVE = ["R2", "L1"];
function derivedActions(id) {
  const { gain, follow } = followOf(id), lo = DATA.flip_lo, span = Math.max(DATA.flip_hi - lo, 1);
  const out = L0.map(a => {
    if (DATA.rest.some(([s, e]) => s <= a.at && a.at < e)) return { at: a.at, pos: 50 };
    const n = (a.pos - lo) / span * 100, pos = follow === "opposite" ? 50 - gain * n : 50 + gain * (n - 50);
    return { at: a.at, pos: Math.round(Math.min(100, Math.max(0, pos))) };
  });
  const keep = [];  // a run of equal positions keeps its first and last point
  out.forEach((p, k) => { if (k === 0 || k === out.length - 1 || p.pos !== out[k - 1].pos || p.pos !== out[k + 1].pos) keep.push(p); });
  return keep;
}
function rederive() {
  if (!DATA.axis_auto) return;
  for (const a of axisInfo) {
    if (a.id === MAIN || !LIVE.includes(a.id) || !DATA.auto_axes.includes(a.id) || a.manual || a.added
        || touched.has(a.id) || relinked.has(a.id)) continue;
    a.actions.splice(0, a.actions.length, ...derivedActions(a.id));
    a.orig = JSON.stringify(a.actions);  // derived, not edited
  }
}
function edited(axis = curId, hand = true) {  // axis: the one that changed (null: none did, only a flag)
  dirty++; steps++; heat = null;
  if (axis === MAIN) rederive();
  const a = axisInfo.find(x => x.id === axis);
  if (a) {  // an axis back to what it was when the player was made is not edited
    if (a.added || JSON.stringify(a.actions) !== a.orig) touched.add(a.id); else touched.delete(a.id);
    relinked.delete(a.id);
    if (a.id === MAIN && hand) handMain = true;
  }
  showUnsaved(); showScenes();
  syncAxisUI();
}
function showUnsaved() {
  const n = Math.abs(steps - savedSteps);
  $("iedit").textContent = n ? T("preview.js.unsaved", { n }) : "";
  $("save").classList.toggle("dirty", n > 0);
}
function stateOf(axis) {
  const a = axisInfo.find(x => x.id === axis);
  return { axis, actions: a.actions.map(p => ({ ...p })), relinked: relinked.has(axis), flips: new Set(flipSet), hand: handMain, steps };
}
function pushUndo(entry) { undo.push(entry); redo.length = 0; if (undo.length > 200) undo.shift(); }
function snapshot() { pushUndo(stateOf(curId)); }
function setEditing(on) {
  if (!EDITABLE) on = false;
  editing = on; editOn.checked = on; document.body.classList.toggle("editing", on); if (!on) selected.clear();
}
let noteTimer = 0;
function notice(text) {  // a short message in the side panel
  $("note").textContent = text; clearTimeout(noteTimer); noteTimer = setTimeout(() => { $("note").textContent = ""; }, 5000);
}
function select(...as) { selected = new Set(as.filter(Boolean)); }
function selectedIdx() { return acts.map((a, k) => selected.has(a) ? k : -1).filter(k => k >= 0); }
// What the amplitude and top / bottom tools change: the selected actions when two or more are selected while
// editing, otherwise the scene playing.
function target() {
  if (editing && selected.size > 1) { const idx = selectedIdx(); return { idx, key: "sel " + idx.join(","), sel: true }; }
  const t = video.currentTime * 1000, sc = sceneAt(t), t0 = sc ? sc.at : 0, t1 = sc ? sceneEnd(sc) : Infinity;
  const idx = [];
  acts.forEach((a, k) => { if (a.at >= t0 && a.at < t1) idx.push(k); });
  return { idx, key: "scene " + t0, sel: false };
}
function hit(e, t = video.currentTime * 1000) {  // the action under the mouse (within 8 px) and the mouse in timeline terms
  const r = tl.getBoundingClientRect(), G = geom(t);
  const px = e.clientX - r.left, py = e.clientY - r.top;
  let best = -1, bd = 64;
  acts.forEach((a, k) => {
    if (a.at < G.t0 || a.at > G.t1) return;
    const d = (G.x(a.at) - px) ** 2 + (G.y(a.pos) - py) ** 2;
    if (d < bd) { bd = d; best = k; }
  });
  return { k: best, ms: Math.round(G.ms(px)), pos: G.pos(py) };
}
// How far the selected actions (indices idx, ascending) can move together in time: each run of selected neighbours
// stays between the unselected actions around it, so the order never changes.
function moveLimits(idx) {
  let lo = -acts[idx[0]].at, hi = Infinity;
  idx.forEach((k, j) => {
    if (j === 0 || idx[j - 1] !== k - 1) { if (k > 0) lo = Math.max(lo, acts[k - 1].at + 1 - acts[k].at); }
    if (j === idx.length - 1 || idx[j + 1] !== k + 1) { if (k + 1 < acts.length) hi = Math.min(hi, acts[k + 1].at - 1 - acts[k].at); }
  });
  return [lo, hi];
}
// Another axis takes its new points at the main axis's action times (the axis stays simplified; the stroke's points are
// only where an edit can anchor): the time nearest t among L0's, within lo..hi; null when there is none. `free` (Alt)
// or an editing of the main axis itself leaves the time as it is.
function snapTime(t, lo = -Infinity, hi = Infinity) {
  t = Math.min(hi, Math.max(lo, t));
  let a = 0, b = L0.length;
  while (a < b) { const m = (a + b) >> 1; if (L0[m].at < t) a = m + 1; else b = m; }  // the first action at or after t
  const left = a > 0 && L0[a - 1].at >= lo ? L0[a - 1].at : null, right = a < L0.length && L0[a].at <= hi ? L0[a].at : null;
  return left === null ? right : right === null ? left : (t - left <= right - t ? left : right);
}
const snapping = free => curId !== MAIN && !free && L0.length > 0;
// The move in time of a drag (dt from where it began): within its limits; a single action on another axis also snaps.
function dragDt(d, dt, free) {
  const at = d.base[0].at;
  if (d.base.length === 1 && snapping(free)) {
    const s = snapTime(at + dt, at + d.lim[0], at + d.lim[1]);
    if (s !== null) return s - at;
  }
  return Math.min(d.lim[1], Math.max(d.lim[0], dt));
}
// A new action of the current axis at ms (with pos; null: the axis's own position there). On another axis the time
// snaps to the stroke's; an action already there is selected instead. Returns whether one was added.
function addAction(ms, pos, free) {
  if (snapping(free)) { const s = snapTime(ms); if (s !== null) ms = s; }
  if (ms < 0) return false;
  const same = acts.find(a => a.at === ms);
  if (same) { select(same); return false; }
  snapshot();
  let k = acts.findIndex(a => a.at > ms); if (k < 0) k = acts.length;
  if (pos === null) { const p = posAt(acts, ms); pos = p === null ? 50 : Math.round(p); }
  acts.splice(k, 0, { at: ms, pos }); select(acts[k]);
  edited(); return true;
}
window.getEdits = () => {
  const out = {};
  for (const a of axisInfo) if (touched.has(a.id)) out[a.id] = a.actions.map(p => [p.at, p.pos]);
  const relink = axisInfo.filter(a => relinked.has(a.id)).map(a => a.id);
  const flips = [...flipSet].filter(i => !savedFlip.has(i)).concat([...savedFlip].filter(i => !flipSet.has(i)));  // flipped since the save
  return dirty && (Object.keys(out).length || relink.length || flips.length)
    ? { axes: out, relink, flips, main_hand: handMain } : null;
};
// The page saved what getEdits gave and the player was not made again: what is shown is now what is saved.
window.markSaved = () => {
  for (const a of axisInfo) {
    if (DATA.axis_auto && a.id !== MAIN && (touched.has(a.id) || a.added)) a.manual = true;  // saved by hand: no longer derived
    a.orig = JSON.stringify(a.actions); a.added = false;
  }
  touched.clear(); relinked.clear(); handMain = false; savedSteps = steps; savedFlip = new Set(flipSet);
  for (const x of sceneList) x.flipped = flipSet.has(x.i);
  showUnsaved(); showScenes(); syncAxisUI();
};
function saveEdits() {  // the page's own (hidden) button reads getEdits and the place in the video, and writes the files
  try { parent.document.querySelector("#edit-save-button").click(); } catch (_) { notice(T("preview.js.save_failed")); }
}

editOn.addEventListener("change", () => setEditing(editOn.checked));
tl.addEventListener("contextmenu", e => e.preventDefault());
let clickT = 0;  // the playback time (s) before a click: the first click of a double-click seeks, the second must not read the moved timeline
tl.addEventListener("mousedown", e => {
  held = false;
  if (e.detail < 2) clickT = video.currentTime;
  if (e.button === 2) {  // right drag: scroll the timeline
    pan = { x: e.clientX, t: video.currentTime, play: !video.paused };
    video.pause(); tl.style.cursor = "grabbing"; return;
  }
  if (e.button !== 0 || !editing) return;
  const h = hit(e);
  if (h.k < 0) { band = { ms0: h.ms, pos0: h.pos, ms1: h.ms, pos1: h.pos, add: e.shiftKey, x: e.clientX, y: e.clientY }; return; }
  held = true; video.pause();
  const a = acts[h.k];
  if (e.shiftKey) { if (selected.has(a)) { selected.delete(a); return; } selected.add(a); }
  else if (!selected.has(a)) select(a);
  const idx = selectedIdx();
  drag = { ms: h.ms, pos: h.pos, base: idx.map(k => ({ ...acts[k] })), idx, lim: moveLimits(idx), moved: false };
});
// Position bar while editing: dragging on it sets the position of the selected action (the first one when several
// are selected; the others move with it, as far as 0 or 100 allow). The video seeks to that action, so the frame
// and the bar show what is being set.
const bar = $("bar");
function barMove(e) {
  const r = bar.getBoundingClientRect(), { idx, base } = barDrag;
  const p = Math.round(Math.min(100, Math.max(0, (1 - (e.clientY - r.top) / r.height) * 100)));
  const d = Math.min(100 - Math.max(...base), Math.max(-Math.min(...base), p - base[0]));
  if (acts[idx[0]].pos === base[0] + d) return;
  if (!barDrag.moved) { snapshot(); barDrag.moved = true; }
  idx.forEach((k, j) => { acts[k].pos = base[j] + d; });
  edited();
}
bar.addEventListener("mousedown", e => {
  if (e.button !== 0 || !editing || !selected.size) return;
  e.preventDefault();
  const idx = selectedIdx();
  video.pause(); video.currentTime = acts[idx[0]].at / 1000;
  barDrag = { idx, base: idx.map(k => acts[k].pos), moved: false };
  barMove(e);
});
window.addEventListener("mousemove", e => {
  if (barDrag) { barMove(e); return; }
  if (pan) {
    const w = tl.getBoundingClientRect().width;
    video.currentTime = Math.max(0, pan.t - (e.clientX - pan.x) / w * windowS); return;
  }
  if (band) { const h = hit(e); band.ms1 = h.ms; band.pos1 = h.pos; return; }
  if (!drag) return;
  const h = hit(e), { base, idx } = drag;
  if (!drag.moved) { snapshot(); drag.moved = true; }
  const lo = Math.min(...base.map(a => a.pos)), hi = Math.max(...base.map(a => a.pos));
  const dt = dragDt(drag, h.ms - drag.ms, e.altKey), dp = Math.min(100 - hi, Math.max(-lo, h.pos - drag.pos));
  idx.forEach((k, j) => { acts[k].at = base[j].at + dt; acts[k].pos = base[j].pos + dp; });
  edited();
});
window.addEventListener("mouseup", e => {
  if (pan) { if (pan.play) video.play().catch(() => {}); pan = null; tl.style.cursor = ""; }
  if (band) {
    if (Math.abs(e.clientX - band.x) + Math.abs(e.clientY - band.y) > 4) {  // a drag, not a click: no seek
      held = true;
      const [m0, m1] = [band.ms0, band.ms1].sort((a, b) => a - b), [p0, p1] = [band.pos0, band.pos1].sort((a, b) => a - b);
      const inside = acts.filter(a => a.at >= m0 && a.at <= m1 && a.pos >= p0 && a.pos <= p1);
      if (band.add) inside.forEach(a => selected.add(a)); else select(...inside);
    } else if (!band.add) selected.clear();
    band = null;
  }
  drag = null; barDrag = null;
});
tl.addEventListener("click", e => {
  if (held) return;  // a click on an action selects it, it does not seek
  const r = tl.getBoundingClientRect(), t = video.currentTime * 1000;
  video.currentTime = Math.max(0, (t + ((e.clientX - r.left) / r.width - 0.5) * windowS * 1000) / 1000);
});
tl.addEventListener("dblclick", e => {
  if (!editing) return;
  const h = hit(e, clickT * 1000);
  if (h.k >= 0 || h.ms < 0) return;
  video.currentTime = clickT;  // the clicks of the double-click seeked: back to where the mouse was read
  addAction(h.ms, h.pos, e.altKey);
});
// Undo and redo (Ctrl+Z, Ctrl+Y, Ctrl+Shift+Z, the buttons): a state before an edit is put back, the one it replaces is
// kept for redo. A new edit empties redo.
function restoreState(u) {
  switchAxis(u.axis);  // to the axis that is put back, so the change can be seen
  acts.splice(0, acts.length, ...u.actions.map(p => ({ ...p }))); selected.clear(); edited(u.axis);
  if (u.relinked) relinked.add(u.axis);
  flipSet = new Set(u.flips); handMain = u.hand; steps = u.steps;
  showUnsaved(); showScenes(); syncAxisUI();
}
function stepHistory(from, to) {  // undo: (undo, redo), redo: (redo, undo)
  if (!from.length) return;
  const u = from.pop();
  if (u.group) {  // one tool on several axes: every axis goes back
    const live = u.group.filter(g => axisInfo.some(a => a.id === g.axis));
    to.push({ group: live.map(g => stateOf(g.axis)) });
    live.forEach(restoreState);
    return;
  }
  if (u.added) {  // an axis added by an edit: removed, or put back
    const info = axisInfo.find(a => a.id === u.axis);
    if (info) {
      to.push({ axis: u.axis, readd: info, flips: new Set(flipSet), hand: handMain, steps });
      removeAxis(u.axis); edited(null);
    }
    flipSet = new Set(u.flips); handMain = u.hand; steps = u.steps; showUnsaved(); showScenes();
    return;
  }
  if (u.readd) {
    if (axisInfo.some(a => a.id === u.axis)) return;
    to.push({ axis: u.axis, added: true, flips: new Set(flipSet), hand: handMain, steps });
    axisInfo.push(u.readd);
    const order = x => x === MAIN ? -1 : DATA.catalog.findIndex(c => c.id === x);
    axisInfo.sort((a, b) => order(a.id) - order(b.id));
    setEditing(true); switchAxis(u.axis); edited(u.axis);
    flipSet = new Set(u.flips); handMain = u.hand; steps = u.steps; showUnsaved(); showScenes();
    return;
  }
  if (!axisInfo.some(a => a.id === u.axis)) return;
  to.push(stateOf(u.axis));
  restoreState(u);
}
const undoStep = () => stepHistory(undo, redo), redoStep = () => stepHistory(redo, undo);
function saveKeys(e) {  // Ctrl+Z, Ctrl+Y / Ctrl+Shift+Z, Ctrl+S: true when the key was one of them
  if (!EDITABLE || !(e.ctrlKey || e.metaKey) || e.altKey) return false;
  const k = e.key.toLowerCase();
  if (k === "z") { e.shiftKey ? redoStep() : undoStep(); return true; }
  if (k === "y") { redoStep(); return true; }
  if (k === "s") { saveEdits(); return true; }
  return false;
}

// Flip the scene (the whole of it, whatever is selected): the positions of the main axis's actions in it are mirrored
// within the range the page gives (the generator's, or the loaded script's own), so that flipping again puts them back.
// The scene is remembered in flipSet; the page flips the scene itself when it saves.
function flipScene(sc = sceneAt(video.currentTime * 1000)) {
  if (!EDITABLE || !sc) return;
  if (curId !== MAIN) { flipAxisScene(sc); return; }
  const k = sceneList.indexOf(sc), t1 = k + 1 < sceneList.length ? sceneList[k + 1].at : Infinity;
  const inScene = L0.filter(a => a.at >= sc.at && a.at < t1);
  if (!inScene.length) { notice(T("preview.js.flip_empty")); return; }
  pushUndo(stateOf(MAIN));
  for (const a of inScene) a.pos = Math.round(Math.min(100, Math.max(0, DATA.flip_lo + DATA.flip_hi - a.pos)));
  if (flipSet.has(sc.i)) flipSet.delete(sc.i); else flipSet.add(sc.i);
  edited(MAIN, false);
  notice(T(flipSet.has(sc.i) ? "preview.js.flip_done" : "preview.js.flip_undone", { i: sc.i }));
}

function editKey(e) {  // true when the key was an editing command
  if (e.key === "Delete" || e.key === "Backspace") {
    if (!selected.size) return true;
    snapshot();
    const k = acts.findIndex(a => selected.has(a));
    acts.splice(0, acts.length, ...acts.filter(a => !selected.has(a)));
    select(selected.size === 1 ? acts[Math.min(k, acts.length - 1)] : null);  // one deleted: on to the next
    edited(); return true;
  }
  if (e.key === "ArrowUp" || e.key === "ArrowDown") {  // the selection moves together, as far as 0 or 100 allow
    if (!selected.size) return true;
    const ps = [...selected].map(a => a.pos);
    const d = Math.min(100 - Math.max(...ps), Math.max(-Math.min(...ps), (e.key === "ArrowUp" ? 1 : -1) * (e.shiftKey ? 1 : 5)));
    if (!d) return true;
    snapshot(); selected.forEach(a => { a.pos += d; });
    edited(); return true;
  }
  if (e.key === "a" || e.key === "A" || e.key === "Insert") {
    if (e.ctrlKey || e.metaKey) return false;
    addAction(Math.round(video.currentTime * 1000), null, e.altKey);
    return true;
  }
  if (e.key === "Escape") { selected.clear(); return true; }
  return false;
}

// Amplitude of the scene playing (or of the selected actions): each stroke is scaled around its own middle, so strokes that drift up or down
// within the scene keep their level instead of being pushed against 0 or 100. A point is moved around the mean of
// the middles of the strokes on either side of it; a run of equal positions (a hold) counts as one point, so it stays
// flat. Repeated steps on the same scene with nothing edited in between scale the positions it had before the first
// step, so − undoes + exactly even where a step was clipped at 0 or 100.
function strokeCenters(base) {
  return base.map((p, j) => {
    let a = j, b = j;
    while (a > 0 && base[a] === p) a--;
    while (b < base.length - 1 && base[b] === p) b++;
    const mids = [a, b].filter(k => base[k] !== p).map(k => (p + base[k]) / 2);
    return mids.length ? mids.reduce((s, m) => s + m, 0) / mids.length : p;
  });
}
// Selected actions take their strokes from all the actions, so a point's unselected neighbours count too.
let scaled = null;  // {key, base: positions before the first step, centers, factor, at: the edit count after the last step}
function scaleScene(up) {
  const { idx, key, sel } = target();
  if (idx.length < 2) return;
  setEditing(true);
  if (!scaled || scaled.key !== key || scaled.at !== dirty) {
    const base = idx.map(k => acts[k].pos), all = sel ? strokeCenters(acts.map(a => a.pos)) : null;
    scaled = { key, base, centers: sel ? idx.map(k => all[k]) : strokeCenters(base), factor: 1 };
  }
  snapshot();
  scaled.factor = Math.min(5, Math.max(0.2, scaled.factor * (up ? 1.25 : 0.8)));
  const { base, centers, factor } = scaled;
  idx.forEach((k, j) => { acts[k].pos = Math.round(Math.min(100, Math.max(0, centers[j] + (base[j] - centers[j]) * factor))); });
  edited(); scaled.at = dirty;
}

// Upside down: the positions of the selected actions mirrored within their own lowest and highest, so a stretch of a
// scene that runs the other way (the direction changes in the middle of a long scene) can be turned over without
// flipping the whole scene. The ends do not meet the actions outside any more where the stretch
// began or ended in the middle of a stroke; the others are the user's to adjust.
function mirrorScene() {
  const idx = selected.size > 1 ? selectedIdx() : [];
  if (idx.length < 2) { notice(T("preview.js.mirror_select")); return; }  // not the scene: that is what flipping it is for
  const ps = idx.map(k => acts[k].pos), total = Math.min(...ps) + Math.max(...ps);
  if (Math.min(...ps) === Math.max(...ps)) return;
  setEditing(true); snapshot();
  idx.forEach(k => { acts[k].pos = total - acts[k].pos; });
  edited();
}

// Tops and bottoms: the points nearest each crest and trough of the curve through the actions. A run of equal
// positions counts as one point; the first and last action are one when they end a stroke.
function turns(pos) {  // 1 at a top, -1 at a bottom, 0 between
  const kind = pos.map(() => 0);
  for (let a = 0; a < pos.length;) {
    let b = a;
    while (b + 1 < pos.length && pos[b + 1] === pos[a]) b++;
    const sides = [pos[a - 1], pos[b + 1]].filter(p => p !== undefined);
    kind.fill(!sides.length ? 0 : sides.every(p => p < pos[a]) ? 1 : sides.every(p => p > pos[a]) ? -1 : 0, a, b + 1);
    a = b + 1;
  }
  return kind;
}
// Positions with the tops (or bottoms) among the indices idx set to value; the points of idx between move with the
// stroke they lie on, keeping their fraction of it, so the strokes stay monotonic.
function setTurns(pos, idx, top, value) {
  const kind = turns(pos), want = top ? 1 : -1, inside = new Set(idx);
  const moved = k => kind[k] === want && inside.has(k) ? value : pos[k];
  const out = pos.slice();
  for (const k of idx) {
    if (kind[k]) { out[k] = moved(k); continue; }
    let a = k, b = k;
    while (a > 0 && !kind[a]) a--;
    while (b < pos.length - 1 && !kind[b]) b++;
    if (kind[a] && kind[b]) out[k] = Math.round(moved(a) + (pos[k] - pos[a]) / (pos[b] - pos[a]) * (moved(b) - moved(a)));
  }
  return out;
}
function levelScene(top) {
  const input = $(top ? "topval" : "botval"), v = parseFloat(input.value);
  if (isNaN(v)) return;
  const value = Math.round(Math.min(100, Math.max(0, v)));
  input.value = value;
  try { localStorage.setItem(top ? "funscript-gen-top" : "funscript-gen-bottom", String(value)); } catch (_) {}
  const out = setTurns(acts.map(a => a.pos), target().idx, top, value);
  if (out.every((p, k) => p === acts[k].pos)) return;
  setEditing(true); snapshot();
  out.forEach((p, k) => { acts[k].pos = p; });
  edited();
}

// Axes. The tools above work on the current axis; these change which one it is, and make an axis from the stroke.
// Follow the stroke and neutral work on a span of time (the actions of another axis do not line up with the main
// axis's): the span of the selected actions (two or more, while editing), otherwise the scene playing.
function timeRange() {
  if (editing && selected.size > 1) {
    const ats = [...selected].map(a => a.at);
    return { t0: Math.min(...ats), t1: Math.max(...ats), last: true };
  }
  const sc = sceneAt(video.currentTime * 1000);
  return { t0: sc ? sc.at : 0, t1: sc ? sceneEnd(sc) : Infinity, last: false };  // last: t1 is in the span
}
const inRange = (r, a) => a.at >= r.t0 && (r.last ? a.at <= r.t1 : a.at < r.t1);
function followOf(id) { return DATA.axis_follow[id] || { gain: 0.5, follow: "opposite" }; }
// The stroke as another axis: n = the stroke's position, "opposite" gives 50 - gain * n, "same" 50 + gain * (n - 50)
// (axes.coupled's, without its rest scenes), within 0..100.
function followed(id, a) {
  const { gain, follow } = followOf(id), n = a.pos;
  return Math.round(Math.min(100, Math.max(0, follow === "same" ? 50 + gain * (n - 50) : 50 - gain * n)));
}
// The span tools work on the current axis, or on every other axis at once when "all axes" is on. One undo step covers
// all the axes a tool changed.
const linkOn = () => $("linkaxes").checked;
function toolAxes() { return linkOn() ? axisInfo.filter(a => a.id !== MAIN) : [curAxis()].filter(a => a.id !== MAIN); }
function onAxes(op) {  // op(actions, id) changes one axis's actions in place; nothing happens without a target
  const targets = toolAxes();
  if (!targets.length) return;
  setEditing(true);
  const states = targets.map(a => stateOf(a.id));
  pushUndo(states.length === 1 ? states[0] : { group: states });
  for (const a of targets) op(a.actions, a.id);
  selected.clear(); targets.forEach(a => edited(a.id));
}
const setActions = (arr, list) => arr.splice(0, arr.length, ...list.sort((x, y) => x.at - y.at));
// The actions in the span become one per action of the stroke in it, following it.
function followStroke() {
  if (curId === MAIN) return;
  const r = timeRange(), src = L0.filter(a => inRange(r, a));
  if (!src.length) return;
  onAxes((arr, id) => setActions(arr, [...arr.filter(a => !inRange(r, a)), ...src.map(a => ({ at: a.at, pos: followed(id, a) }))]));
}
// The actions in the span become a hold at 50: two points, at its start and its end.
function neutralize() {
  if (curId === MAIN) return;
  const r = timeRange();
  const t0 = Math.round(r.t0), t1 = isFinite(r.t1) ? Math.round(r.t1) - (r.last ? 0 : 1) : Math.round(duration());
  onAxes(arr => {
    const hold = [{ at: t0, pos: 50 }];
    if (t1 > t0) hold.push({ at: t1, pos: 50 });
    setActions(arr, [...arr.filter(a => !inRange(r, a)), ...hold]);
  });
}
// An action at every action time of the stroke in the span that has none, where the axis is there already (nothing
// moves): a flat run, kept as its two ends, gets the points of the strokes back to be dragged.
function fillMain() {
  if (curId === MAIN) return;
  const r = timeRange(), missing = arr => { const have = new Set(arr.map(a => a.at)); return L0.filter(a => inRange(r, a) && !have.has(a.at)); };
  if (!toolAxes().some(a => missing(a.actions).length)) return;  // nothing to add is not an edit
  onAxes(arr => setActions(arr, [...arr, ...missing(arr).map(a => ({ at: a.at, pos: Math.round(posAt(arr, a.at) ?? 50) }))]));
}
// The scene playing, upside down on the axis (100 - position): each axis has its own flip, no mark is kept for it.
function flipAxisScene(sc) {
  const k = sceneList.indexOf(sc), r = { t0: sc.at, t1: k + 1 < sceneList.length ? sceneList[k + 1].at : Infinity, last: false };
  if (!toolAxes().some(a => a.actions.some(p => inRange(r, p)))) { notice(T("preview.js.flip_empty")); return; }
  onAxes(arr => { for (const p of arr) if (inRange(r, p)) p.pos = 100 - p.pos; });
  notice(T("preview.js.axis_flipped", { i: sc.i }));
}
// Copy and paste between axes: the points of the current axis in the span (any axis, the main one too) are kept, and
// pasting puts them on another axis over the same span of time, replacing that axis's points there.
let clip = null;
function copySpan() {
  const r = timeRange(), pts = acts.filter(a => inRange(r, a)).map(a => ({ at: a.at, pos: a.pos }));
  if (!pts.length) return;
  clip = { from: curId, r, pts };
  $("pastespan").disabled = false;
}
function pasteSpan() {
  if (!clip || curId === MAIN) return;
  onAxes(arr => setActions(arr, [...arr.filter(a => !inRange(clip.r, a)), ...clip.pts.map(a => ({ at: a.at, pos: a.pos }))]));
}
// Back to the automatic axis (the 產生 tab): the hand-made one is dropped when the script is saved.
function relinkAxis() {
  const a = curAxis();
  if (!canRelink(a)) return;
  snapshot(); relinked.add(a.id); edited(null);
}
function canRelink(a) {
  return DATA.axis_auto && a.id !== MAIN && DATA.auto_axes.includes(a.id) && !relinked.has(a.id)
         && (a.manual || touched.has(a.id));
}
function switchAxis(id) {
  const a = axisInfo.find(x => x.id === id);
  if (!a || id === curId) return;
  curId = id; acts = a.actions;
  try { localStorage.setItem("funscript-gen-axis", id); } catch (_) {}  // a rebuilt player (save, flip) opens on it again
  selected.clear(); scaled = null; band = null; drag = null; barDrag = null;  // a selection belongs to its axis
  layoutStrips(); syncAxisUI();
}
function addAxis(id) {
  const c = DATA.catalog.find(x => x.id === id);
  if (!c || axisInfo.some(a => a.id === id)) return;
  pushUndo({ axis: id, added: true, flips: new Set(flipSet), hand: handMain, steps });
  const info = { id, label: c.label, actions: L0.map(a => ({ at: a.at, pos: followed(id, a) })), manual: false, added: true, orig: "" };
  axisInfo.push(info);
  const order = x => x === MAIN ? -1 : DATA.catalog.findIndex(c => c.id === x);
  axisInfo.sort((a, b) => order(a.id) - order(b.id));
  setEditing(true);
  switchAxis(id); edited(id);
}
function removeAxis(id) {  // an added axis that is undone
  const k = axisInfo.findIndex(a => a.id === id);
  if (k < 0) return;
  if (curId === id) switchAxis(MAIN);
  axisInfo.splice(k, 1); touched.delete(id); relinked.delete(id);
  layoutStrips(); syncAxisUI();
}
// The strips are the axes that are not the current one; the video gives them room (the player's height is fixed).
function wireStrip(c) {  // the strips take the same wheel zoom and click-to-seek as the timeline
  c.addEventListener("wheel", zoom, { passive: false });
  c.addEventListener("click", e => {
    const r = c.getBoundingClientRect(), t = video.currentTime * 1000, x = e.clientX - r.left, y = e.clientY - r.top;
    const k = axCanvas.indexOf(c), l = c._label;
    if (l && k >= 0 && k < stripAxes.length && x >= l[0] && x <= l[1] && y >= l[2] && y <= l[3]) { switchAxis(stripAxes[k].id); return; }
    video.currentTime = Math.max(0, (t + (x / r.width - 0.5) * windowS * 1000) / 1000);
  });
}
function layoutStrips() {
  stripAxes = axisInfo.filter(a => a.id !== curId);
  const box = $("axes");
  while (axCanvas.length > stripAxes.length) axCanvas.pop().remove();
  while (axCanvas.length < stripAxes.length) {
    const c = document.createElement("canvas");
    c.className = "axis"; c.title = axCanvas.length ? axCanvas[0].title : tl.title;
    box.append(c); axCanvas.push(c); wireStrip(c);
  }
  if (!EDITABLE) video.style.maxHeight = `calc(100vh - 380px - ${DATA.strip_px * stripAxes.length}px)`;
}
const axisSel = $("axissel");
let selSig = "";
function syncAxisUI() {  // the dropdown, and the buttons that depend on the current axis
  if (!multi) return;
  const cur = curAxis(), main = curId === MAIN, sig = curId + axisInfo.map(a => a.id);
  if (sig !== selSig) {  // rebuilt only when the axes or the current one changed
    selSig = sig; axisSel.textContent = "";
    axisInfo.forEach(a => {
      const o = document.createElement("option");
      o.value = a.id; o.textContent = axisKey(a) + axisTitle(a); o.selected = a.id === curId;
      axisSel.append(o);
    });
    const missing = DATA.catalog.filter(c => !axisInfo.some(a => a.id === c.id));
    if (missing.length) {
      const g = document.createElement("optgroup"); g.label = T("preview.js.add_axis");
      for (const c of missing) {
        const o = document.createElement("option");
        o.value = "add:" + c.id; o.textContent = c.id + " " + c.label; g.append(o);
      }
      axisSel.append(g);
    }
  }
  $("axistools").style.display = main ? "none" : "flex";
  $("relink").style.display = canRelink(cur) ? "" : "none";
}
if (multi) {
  document.body.classList.add("axes-on");
  $("axisbox").style.display = "inline";
  axisSel.addEventListener("change", () => {
    const v = axisSel.value;
    if (v.startsWith("add:")) addAxis(v.slice(4)); else switchAxis(v);
    selSig = ""; syncAxisUI(); axisSel.blur();  // the choice goes back to the current axis; keep the keys for the player
  });
  syncAxisUI();
}

// Playback speed, kept for the next player (it is rebuilt after a flip or a save).
const RATES = [0.25, 0.5, 0.75, 1, 1.25, 1.5, 2];
function setRate(r) {
  video.playbackRate = video.defaultPlaybackRate = r;
  $("irate").textContent = r + "×";
  try { localStorage.setItem("funscript-gen-rate", String(r)); } catch (_) {}
}
function stepRate(up) {
  const k = RATES.indexOf(video.playbackRate), cur = k >= 0 ? k : RATES.indexOf(1);
  setRate(RATES[Math.min(RATES.length - 1, Math.max(0, cur + (up ? 1 : -1)))]);
}
function zoom(e) {
  e.preventDefault();
  windowS = Math.min(120, Math.max(2, windowS * (e.deltaY > 0 ? 1.2 : 1 / 1.2)));
  $("iwin").textContent = windowS.toFixed(windowS < 10 ? 1 : 0);
}
tl.addEventListener("wheel", zoom, { passive: false });
for (const c of axCanvas) wireStrip(c);
ov.addEventListener("click", e => {
  const r = ov.getBoundingClientRect();
  video.currentTime = (e.clientX - r.left) / r.width * duration() / 1000;
});
document.addEventListener("keydown", e => {
  if ((e.target.tagName === "INPUT" && e.target.type !== "checkbox") || e.target.tagName === "SELECT") return;
  const t = video.currentTime * 1000;
  if (saveKeys(e)) { e.preventDefault(); return; }
  if (e.key === "e" || e.key === "E") { if (EDITABLE && !e.ctrlKey && !e.metaKey) { e.preventDefault(); setEditing(!editing); } return; }
  if (editing && editKey(e)) { e.preventDefault(); return; }
  if (multi && EDITABLE && (e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && (e.key === "c" || e.key === "v")) {
    e.preventDefault(); if (e.key === "c") copySpan(); else pasteSpan(); return;
  }
  if (multi && !e.ctrlKey && !e.metaKey && !e.altKey) {  // 1-9: the axes in order; F, C and G: the tools for other axes
    if (/^[1-9]$/.test(e.key)) { e.preventDefault(); if (axisInfo[+e.key - 1]) switchAxis(axisInfo[+e.key - 1].id); return; }
    if (EDITABLE && (e.key === "f" || e.key === "F")) { e.preventDefault(); followStroke(); return; }
    if (EDITABLE && (e.key === "c" || e.key === "C")) { e.preventDefault(); neutralize(); return; }
    if (EDITABLE && (e.key === "g" || e.key === "G")) { e.preventDefault(); fillMain(); return; }
  }
  if (e.key === " ") { e.preventDefault(); video.paused ? video.play() : video.pause(); }
  else if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
    e.preventDefault();
    const fwd = e.key === "ArrowRight";
    if (e.shiftKey) { video.currentTime = Math.max(0, video.currentTime + (fwd ? 5 : -5)); return; }
    const next = fwd ? acts.find(a => a.at > t + 1) : [...acts].reverse().find(a => a.at < t - 1);
    if (next) { video.currentTime = next.at / 1000; if (editing) select(next); }
  }
  else if (e.key === "n" || e.key === "N") { e.preventDefault(); nextCheck(); }
  else if (e.key === "PageUp" || e.key === "PageDown") { e.preventDefault(); jumpScene(e.key === "PageDown"); }
  else if (EDITABLE && (e.key === "-" || e.key === "_")) { e.preventDefault(); scaleScene(false); }
  else if (EDITABLE && (e.key === "+" || e.key === "=")) { e.preventDefault(); scaleScene(true); }
  else if (EDITABLE && (e.key === "m" || e.key === "M")) { if (!e.ctrlKey && !e.metaKey) { e.preventDefault(); mirrorScene(); } }
  else if (EDITABLE && (e.key === "v" || e.key === "V")) { if (!e.ctrlKey && !e.metaKey) { e.preventDefault(); flipScene(); } }
  else if (e.key === "[" || e.key === "]") { e.preventDefault(); stepRate(e.key === "]"); }
  else if ((e.key === "r" || e.key === "R") && hasRegions) { e.preventDefault(); roiOn.checked = !roiOn.checked; }
  else if (e.key === "." || e.key === ",") { video.pause(); video.currentTime = Math.max(0, video.currentTime + (e.key === "." ? 1 : -1) / DATA.fps); }
});
for (const [id, f] of [["scaledown", () => scaleScene(false)], ["scaleup", () => scaleScene(true)],
                       ["prevscene", () => jumpScene(false)], ["nextscene", () => jumpScene(true)],
                       ["mirror", mirrorScene], ["follow", followStroke], ["neutral", neutralize], ["fillmain", fillMain], ["copyspan", copySpan], ["pastespan", pasteSpan], ["relink", relinkAxis],
                       ["flipscene", () => flipScene()], ["undo", undoStep], ["redo", redoStep], ["save", saveEdits],
                       ["settop", () => levelScene(true)], ["setbot", () => levelScene(false)],
                       ["slower", () => stepRate(false)], ["faster", () => stepRate(true)]]) {
  const b = $(id);
  b.addEventListener("click", () => { f(); b.blur(); });  // keep the space key for play / pause
}
try { const r = parseFloat(localStorage.getItem("funscript-gen-rate")); if (RATES.includes(r)) setRate(r); } catch (_) {}
try { const id = localStorage.getItem("funscript-gen-axis"); if (id && id !== MAIN) switchAxis(id); } catch (_) {}
// Volume and mute, kept for the next player the same way (a new <video> starts at full volume).
try {
  const v = parseFloat(localStorage.getItem("funscript-gen-volume"));
  if (v >= 0 && v <= 1) video.volume = v;
  video.muted = localStorage.getItem("funscript-gen-muted") === "1";
} catch (_) {}
video.addEventListener("volumechange", () => {
  try {
    localStorage.setItem("funscript-gen-volume", String(video.volume));
    localStorage.setItem("funscript-gen-muted", video.muted ? "1" : "0");
  } catch (_) {}
});
for (const [id, key, top] of [["topval", "funscript-gen-top", true], ["botval", "funscript-gen-bottom", false]]) {
  const input = $(id);
  try { const v = localStorage.getItem(key); if (v !== null && v !== "") input.value = v; } catch (_) {}
  input.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); levelScene(top); input.blur(); } });
}
const nb = $("nextcheck");
if (checks.length) { nb.style.display = "inline-block"; nb.addEventListener("click", nextCheck); }
if (!hasRegions) $("roilabel").style.display = "none";
if (!scenes.length) $("scenenav").style.display = "none";
video.addEventListener("error", () => { $("err").style.display = "block"; });
video.addEventListener("loadedmetadata", () => {
  heat = null;
  if (DATA.start_ms > 0) video.currentTime = DATA.start_ms / 1000;  // reopened after an edit: same place
  setRate(video.defaultPlaybackRate);  // loading resets playbackRate to the default
  if (DATA.play) video.play().catch(() => {});
});
requestAnimationFrame(frame);
// The splitters: drag to resize the timeline (height) or the side panel (width); the size is remembered.
(function () {
  const root = document.documentElement, tl = document.getElementById("timeline");
  const store = (k, v) => { try { v === null ? localStorage.removeItem(k) : localStorage.setItem(k, v); } catch (e) {} };
  const load = k => { try { return localStorage.getItem(k); } catch (e) { return null; } };
  const lim = {
    tlh: () => [60, Math.max(100, window.innerHeight - 260)],
    sidew: () => [240, Math.max(300, Math.min(700, window.innerWidth - 400))],
  };
  function setSize(key, prop, px) {
    const [lo, hi] = lim[key](); px = Math.round(Math.min(hi, Math.max(lo, px)));
    root.style.setProperty(prop, px + "px"); window.dispatchEvent(new Event("resize")); return px;
  }
  function wire(id, key, prop, start, delta) {
    const el = document.getElementById(id);
    el.addEventListener("pointerdown", e => {
      if (e.button !== 0) return;
      e.preventDefault(); el.setPointerCapture(e.pointerId); el.classList.add("drag");
      const p0 = start(), x0 = e.clientX, y0 = e.clientY; let last = null;
      const move = ev => { last = setSize(key, prop, p0 + delta(ev.clientX - x0, ev.clientY - y0)); };
      const up = () => {
        el.classList.remove("drag"); el.removeEventListener("pointermove", move); el.removeEventListener("pointerup", up);
        el.removeEventListener("pointercancel", up); if (last !== null) store("fs-" + key, last);
      };
      el.addEventListener("pointermove", move); el.addEventListener("pointerup", up); el.addEventListener("pointercancel", up);
    });
    el.addEventListener("dblclick", () => { root.style.removeProperty(prop); store("fs-" + key, null); window.dispatchEvent(new Event("resize")); });
    const saved = parseFloat(load("fs-" + key)); if (EDITABLE && saved > 0) setSize(key, prop, saved);
  }
  wire("splitv", "tlh", "--tlh", () => tl.getBoundingClientRect().height, (dx, dy) => -dy);   // dragging up grows the timeline
  wire("splith", "sidew", "--sidew", () => document.getElementById("side").getBoundingClientRect().width, dx => -dx);
})();
</script>
</body>
</html>
"""


_VIEWER = r"""<!doctype html>
<html lang="__LANG__">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>multi-axis funscript</title>
<style>
:root {
  --bg: #ffffff; --panel: #f4f4f5; --text: #18181b; --muted: #71717a; --grid: #d4d4d8;
  --line: #ea580c; --axis: #2563eb; --cursor: #dc2626;
}
@media (prefers-color-scheme: dark) {
  :root { --bg: #0b0f19; --panel: #1f2937; --text: #e5e7eb; --muted: #9ca3af; --grid: #374151;
          --line: #fb923c; --axis: #60a5fa; --cursor: #f87171; }
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--text); font: 13px/1.4 system-ui, sans-serif; }
#sets { display: flex; flex-direction: column; gap: 14px; padding: 6px; }
.set { display: flex; flex-direction: column; gap: 4px; }
.head { display: flex; flex-wrap: wrap; gap: 4px 16px; align-items: baseline; }
.head .hint, .head .time { color: var(--muted); font-variant-numeric: tabular-nums; }
canvas { width: 100%; height: 58px; display: block; background: var(--panel); border-radius: 6px; cursor: crosshair; }
</style>
</head>
<body>
<div id="sets"></div>
<script>
const DATA = __DATA__;
const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
function posAt(a, t) {  // linear interpolation of position at time t (ms)
  if (!a.length) return null;
  if (t <= a[0].at) return a[0].pos;
  if (t >= a[a.length - 1].at) return a[a.length - 1].pos;
  let lo = 0, hi = a.length - 1;
  while (hi - lo > 1) { const m = (lo + hi) >> 1; if (a[m].at <= t) lo = m; else hi = m; }
  const p = a[lo], q = a[hi];
  return p.pos + (q.pos - p.pos) * (t - p.at) / Math.max(1, q.at - p.at);
}
function fmt(ms) {
  const s = Math.max(0, ms) / 1000, m = Math.floor(s / 60);
  return `${m}:${(s - m * 60).toFixed(1).padStart(4, "0")}`;
}
function setup(c) {
  const r = c.getBoundingClientRect(), d = window.devicePixelRatio || 1;
  if (c.width !== Math.round(r.width * d) || c.height !== Math.round(r.height * d)) {
    c.width = Math.round(r.width * d); c.height = Math.round(r.height * d);
  }
  const g = c.getContext("2d"); g.setTransform(d, 0, 0, d, 0, 0);
  return [g, r.width, r.height];
}
function build(set) {
  const root = document.createElement("div"); root.className = "set";
  const head = document.createElement("div"); head.className = "head";
  const title = document.createElement("b"); title.textContent = set.name;
  const time = document.createElement("span"); time.className = "time";
  const hint = document.createElement("span"); hint.className = "hint"; hint.textContent = "@@viewer.hint@@";
  head.append(title, time, hint); root.append(head);
  const dur = Math.max(1000, set.duration);
  let t0 = 0, t1 = dur, hover = null, pan = null;
  const canvases = set.axes.map((ax, k) => {
    const c = document.createElement("canvas"); root.append(c); return c;
  });
  function draw() {
    const x = (t, w) => (t - t0) / (t1 - t0) * w;
    const step = [1, 2, 5, 10, 30, 60, 120, 300, 600, 1800, 3600].find(s => s * 1000 * 8 >= t1 - t0) || 3600;
    set.axes.forEach((ax, k) => {
      const [g, w, h] = setup(canvases[k]), pad = 6, y = p => pad + (1 - p / 100) * (h - 2 * pad);
      g.clearRect(0, 0, w, h);
      g.strokeStyle = css("--grid"); g.lineWidth = 1; g.fillStyle = css("--muted"); g.font = "10px system-ui";
      for (const p of [0, 50, 100]) { g.beginPath(); g.moveTo(0, y(p)); g.lineTo(w, y(p)); g.stroke(); }
      for (let s = Math.ceil(t0 / 1000 / step) * step; s * 1000 <= t1; s += step) {
        g.beginPath(); g.moveTo(x(s * 1000, w), h - 8); g.lineTo(x(s * 1000, w), h); g.stroke();
        g.fillText(fmt(s * 1000), x(s * 1000, w) + 2, h - 1);
      }
      g.strokeStyle = css(k ? "--axis" : "--line"); g.lineWidth = 1.6; g.beginPath();
      let started = false;
      const a = ax.actions;
      let i = 0, j = a.length - 1;  // the actions that reach into the window, and one either side
      while (i < a.length - 1 && a[i + 1].at < t0) i++;
      while (j > 0 && a[j - 1].at > t1) j--;
      for (let n = i; n <= j; n++) {
        const px = x(a[n].at, w), py = y(a[n].pos);
        started ? g.lineTo(px, py) : g.moveTo(px, py); started = true;
      }
      g.stroke();
      let label = ax.id + " " + ax.label + " (" + a.length + ")";
      if (hover !== null) {
        const p = posAt(a, hover);
        g.strokeStyle = css("--cursor"); g.lineWidth = 1;
        g.beginPath(); g.moveTo(x(hover, w), 0); g.lineTo(x(hover, w), h); g.stroke();
        if (p !== null) label += "  " + Math.round(p);
      }
      g.font = "600 11px system-ui";
      g.globalAlpha = .85; g.fillStyle = css("--panel"); g.fillRect(2, 2, g.measureText(label).width + 8, 15); g.globalAlpha = 1;
      g.fillStyle = css("--text"); g.fillText(label, 6, 13);
    });
    time.textContent = hover === null ? fmt(t0) + " – " + fmt(t1) : fmt(hover);
  }
  const at = (e, c) => { const r = c.getBoundingClientRect(); return t0 + (e.clientX - r.left) / r.width * (t1 - t0); };
  canvases.forEach(c => {
    c.addEventListener("mousemove", e => {
      if (pan) {
        const r = c.getBoundingClientRect(), d = (e.clientX - pan.x) / r.width * (pan.t1 - pan.t0);
        const lo = Math.min(Math.max(0, pan.t0 - d), Math.max(0, dur - (pan.t1 - pan.t0)));
        t0 = lo; t1 = lo + (pan.t1 - pan.t0);
      }
      hover = at(e, c); draw();
    });
    c.addEventListener("mouseleave", () => { hover = null; pan = null; draw(); });
    c.addEventListener("mousedown", e => { pan = { x: e.clientX, t0, t1 }; });
    window.addEventListener("mouseup", () => { pan = null; });
    c.addEventListener("dblclick", () => { t0 = 0; t1 = dur; draw(); });
    c.addEventListener("wheel", e => {
      e.preventDefault();
      const m = at(e, c), f = e.deltaY > 0 ? 1.25 : 0.8, span = Math.min(dur, Math.max(2000, (t1 - t0) * f));
      const share = (m - t0) / (t1 - t0);
      t0 = Math.min(Math.max(0, m - share * span), dur - span); t1 = t0 + span;
      draw();
    }, { passive: false });
  });
  document.getElementById("sets").append(root);
  window.addEventListener("resize", draw);
  draw();
}
DATA.sets.forEach(build);
</script>
</body>
</html>
"""


_TOKEN = re.compile(r"@@([\w.]+)@@")
_KEYCAP = re.compile(r"&lt;k&gt;(.*?)&lt;/k&gt;")


def _markup(text: str) -> str:
    """A pack text as HTML: escaped, with [[Key]] drawn as a key cap."""
    return _KEYCAP.sub(r'<span class="key">\1</span>', html.escape(text, quote=True))


def _localize(page: str) -> str:
    """Fill the page's @@preview.*@@ texts (in the chosen language) and its script's preview.js.* texts."""
    texts = i18n.prefixed("preview.js.")
    payload = json.dumps(texts, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    return (_TOKEN.sub(lambda m: _markup(i18n.t(m.group(1))), page)
            .replace("__I18N__", payload).replace("__LANG__", html.escape(i18n.current())))


def axis_label(axis: str) -> str:
    """The name of an axis in the chosen language: "前後推移 (Surge)"."""
    return i18n.t(f"axis.{axis}")


def _plain(text: str) -> str:
    """A text of the analysis for the player's data, without what the page fills in by itself (@@key@@, __NAME__)."""
    return str(text).replace("@@", "@ @").replace("__", "_ _")


def _actions(fs: Funscript | None) -> list[dict]:
    return [{"at": a.at, "pos": a.pos} for a in fs.normalized().actions] if fs else []


def player_html(
    video_url: str,
    script: Funscript,
    reference: Funscript | None = None,
    scene_starts_ms: list[float] | None = None,
    fps: float = 30.0,
    scene_list: list[tuple[float, int, bool]] | None = None,
    start_ms: float = 0.0,
    play: bool = False,
    checks: list[int] | None = None,
    unsure: list[int] | None = None,
    regions: dict[int, dict] | None = None,
    axes: dict[str, Funscript] | None = None,
    manual_axes: set[str] | None = None,
    rest_spans: list[tuple[float, float]] | None = None,
    axis_follow: dict[str, tuple[float, str]] | None = None,
    auto_axes: list[str] | None = None,
    editable: bool = True,
    scene_info: dict[int, dict[str, str]] | None = None,
    flip_range: tuple[int, int] | None = None,
    can_rescene: bool = False,
) -> str:
    """`scene_list`: (start ms, number, flipped) per scene, shown under the player and drawn as cuts when
    `scene_starts_ms` is not given. `checks`: numbers of the scenes to check by hand (possibly upside down), `unsure`: those whose direction has no evidence, shaded
    while not flipped, with a button to jump from one to the next. `start_ms` / `play`: where to resume when the
    player is rebuilt. `regions`: per scene number, the region its motion was analysed in, drawn over the video
    (see scene_regions). `axes`: the other axes of a multi-axis script by id (L1, R1, ...), drawn as strips under the
    timeline; any of them (and the main axis) can be made the one in the timeline, where the editing tools work on it.
    `axis_follow`: per axis id (gain, "opposite" | "same") of the "follow the stroke" tool. `auto_axes`: the 產生 tab's
    axes that are derived from the stroke again at every save (None in the 預覽 tab, where every axis is the user's
    own); `manual_axes`: those of its axes that were edited by hand and so are not derived any more.

    `editable`: the 編輯 tab's player, laid out to fit the window with a side panel (the scene playing, the editing
    tools, the list of the scenes, saving); without it (the 產生 tab) the page only shows: it has none of the editing
    controls and none of their keys. `scene_info`: per scene number, label -> text for the panel's scene card.
    `flip_range`: (low, high) the positions a flipped scene is mirrored within (the player flips it at once; the page
    flips the scene itself when it saves). `can_rescene`: the page can split the scenes again (the page has the control)."""
    if scene_list and scene_starts_ms is None:
        scene_starts_ms = [s for s, _, _ in scene_list]
    follow = {a: (0.5, "opposite") for a in AXIS_IDS[1:]} | (axis_follow or {})
    data = {
        "actions": _actions(script),
        "reference": _actions(reference),
        "scenes": [round(s) for s in (scene_starts_ms or []) if s > 0],
        "scene_list": [{"at": round(s), "i": i, "flipped": bool(f), "check": i in set(checks or []), "unsure": i in set(unsure or []),
                        "region": (regions or {}).get(i)} for s, i, f in sorted(scene_list or [])],
        "axes": [{"id": a, "label": axis_label(a), "actions": _actions(fs), "manual": a in (manual_axes or ())}
                 for a, fs in (axes or {}).items()],
        "main_label": f"{MAIN_AXIS} {axis_label(MAIN_AXIS)}",
        "catalog": [{"id": a, "label": axis_label(a)} for a in AXIS_IDS[1:]],  # every axis a script can have
        "axis_follow": {a: {"gain": g, "follow": f} for a, (g, f) in follow.items()},
        "axis_auto": auto_axes is not None,
        "rest": [[round(a), round(b)] for a, b in (rest_spans or [])],  # the scenes held at 50 on the derived axes
        "auto_axes": list(auto_axes or []),
        "strip_px": AXIS_STRIP_PX,
        "fps": fps or 30.0,
        "editable": bool(editable),
        "scene_info": {str(k): {_plain(a): _plain(b) for a, b in v.items()} for k, v in (scene_info or {}).items()},
        "flip_lo": flip_range[0] if flip_range else 0,
        "flip_hi": flip_range[1] if flip_range else 100,
        "can_rescene": bool(can_rescene),
        "info_main": 2,  # the rows of a scene's info that are always shown
        "start_ms": max(0.0, float(start_ms)),
        "play": bool(play),
    }
    payload = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")  # keep </script> out of the JSON
    axisbox = _AXISBOX
    return _localize(
        _PLAYER.replace("__SIDE__", _SIDE if editable else "")
        .replace("__SCENEBAR__", "" if editable else _SCENEBAR)
        .replace("__EDITKEYS__", '<span class="editkeys">@@preview.edit_keys@@</span>' if editable else "")
        .replace("__AXISBOX__", axisbox)
        .replace("__BODYCLS__", "edit" if editable else "view")
        .replace("__VIDEO__", html.escape(video_url, quote=True))
        .replace("__COUNT__", str(len(data["actions"])))
        .replace("__AXH__", str(AXIS_STRIP_PX * len(data["axes"])))
        .replace("__AXES__", "".join('<canvas class="axis" title="@@preview.timeline_title@@"></canvas>' for _ in data["axes"]))
        .replace("__DATA__", payload)
    )


def axes_viewer_html(sets) -> str:
    """A page showing the axes of multi-axis scripts (multiaxis.ScriptSet) with no video: per script one strip per
    axis over its whole length, with a cursor that reads the position of every axis at the mouse, wheel zoom, drag to
    scroll and a double click to show everything again."""
    data = {"sets": []}
    for s in sets:
        main, axes = s.funscripts()
        strips = [(MAIN_AXIS, main), *axes.items()]
        data["sets"].append({
            "name": s.name,
            "duration": max((fs.actions[-1].at for _, fs in strips if fs.actions), default=0),
            "axes": [{"id": a, "label": axis_label(a), "actions": _actions(fs)} for a, fs in strips],
        })
    payload = json.dumps(data, separators=(",", ":"), ensure_ascii=False).replace("</", "<\\/")
    return _localize(_VIEWER.replace("__DATA__", payload))


def viewer_height(sets) -> int:
    """The iframe height that shows every strip of `sets` (axes_viewer_html)."""
    return 16 + sum(30 + 62 * (1 + len(s.axes)) + 14 for s in sets)


def scene_regions(plans) -> dict[int, dict]:
    """Per scene number (ScenePlan.scene.index), the region its optical flow was measured in, for player_html:
    `box` (x1, y1, x2, y2 in 0..1, None = the whole frame); in the hybrid focus also `alt` (the general region) and
    `dec` ([key frame ms, 1 = the genital region]): each frame uses the region of the nearest key frame. Scenes
    without flow (skipped, resting, skeleton) have none. `axis` is the scene's initial penis axis (roll.scene_axes):
    `tilt` (degrees from the picture's vertical, positive: the top leans to the right), `source`, `line` (top x, top y,
    bottom x, bottom y in 0..1: where the penis is, the line to draw) and, when the penis was not in sight at the scene's
    start, `from` (ms of the video: where it shows; the line is drawn from there on, not before). With a rotation it
    also holds `rot`: per usable window `t` (ms), `d` (degrees of rotation from the initial axis, the slow component)
    and `l` (the penis's line then: top x, top y, bottom x, bottom y in 0..1)."""
    from funscript_gen.roll import scene_axes

    out = {}
    for p in plans:
        if p.mode != "flow" or p.skip or p.rest or p.signal is None:
            continue
        box = [round(float(v), 4) for v in p.roi] if p.roi is not None else None
        if p.decisions:
            alt = [round(float(v), 4) for v in p.alt_roi] if p.alt_roi is not None else None
            out[p.scene.index] = {"hybrid": True, "box": box, "alt": alt,
                                  "dec": [[round(t), int(bool(u))] for t, u in p.decisions]}
        else:
            out[p.scene.index] = {"hybrid": False, "box": box}
        axis, rot = scene_axes(p)
        if axis is not None:
            info = out[p.scene.index]["axis"] = {"tilt": round(axis.tilt, 1), "source": axis.source}
            if axis.line is not None:
                info["line"] = [round(v, 4) for v in axis.line]
            if axis.from_ms is not None:
                info["from"] = round(axis.from_ms)
            if rot is not None:
                info["rot"] = {"t": [round(float(v)) for v in rot.t_ms], "d": [round(float(v), 1) for v in rot.delta],
                               "l": [[round(float(v), 3) for v in line] for line in rot.lines]}
    return out


_builds = itertools.count(1)


def iframe(document: str, height: int | str = 880, min_height: int | None = None) -> str:
    """Embed a full HTML document so that its script runs (gr.HTML does not execute inline scripts). `height` is a
    number of pixels or a CSS length (the editing player is as high as the window), `min_height` in pixels."""
    size = f"{height}px" if isinstance(height, int) else height
    floor = f"min-height:{min_height}px;" if min_height else ""
    document += f"\n<!-- player {next(_builds)} -->"  # a page that is the same as the one shown would not be replaced
    return (
        f'<iframe srcdoc="{html.escape(document, quote=True)}" '
        f'style="width:100%;height:{size};{floor}border:0;" allow="fullscreen"></iframe>'
    )
