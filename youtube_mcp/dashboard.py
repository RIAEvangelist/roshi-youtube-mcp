"""Roshi's YouTube Studio — Local-First HTTP Dashboard & REST API (`https://roshi.youtube.local/`).

Implements the unified Roshi Studio UX standard:
  - Deep midnight-navy (#08101c), metallic gold (#d4a853), sky-cyan (#38bdf8)
  - Resizable & collapsible side rails, Theater Mode (T), and Immersive Fullscreen (F)
  - Multi-User & Multi-Channel (Brand Account) switcher across all Studio views
  - Animated Zen Mokugyo & Mallet loader (`/assets/mokugyo.png`, `/assets/mokugyo-mallet.png`)
  - Videos & Dry-Run Uploader, Comments & Moderation, Playlists, Analytics + API Quota Meter,
    Series Cadence Planner, and Vault FTS5 Search
  - Strict Local-Only default (`127.0.0.1`) + opt-in Intranet (LAN) offline QR sharing (`lan_share.py`)
  - Origin-guarded PWA manifest, `/sw.js`, and Install Local Desktop App modal
"""

from __future__ import annotations

import json
import mimetypes
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import CANONICAL_HOSTNAME, CANONICAL_URL, DEFAULT_DASHBOARD_PORT, SERVICE_ID, SERVICE_NAME, SUPPORTED_SURFACES, __version__
from .cadence import plan_and_enqueue_cadence
from .desktop_app import (
    SERVICE_WORKER_JS,
    build_web_manifest,
    get_app_install_status,
    mark_app_install_state,
    open_dashboard_window,
)
from .hosting import (
    authorize_request,
    disable_intranet,
    enable_intranet,
    get_hosting_status,
    is_loopback_request,
    load_hosting_config,
    rotate_token,
)
from .lan_share import bind_http_server_with_fallback, wrap_handler_with_lan_share
from .live_browser import YouTubeBrowserController, get_browser_diagnostics
from .media import verify_video_oembed
from .policy import load_policy
from .roshi_ecosystem import get_ecosystem_status, register_with_server_manager
from .vault import YouTubeVault

ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"

STUDIO_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Roshi's YouTube Studio — Multi-Channel Local YouTube MCP</title>
<link rel="manifest" href="/manifest.webmanifest" />
<link rel="icon" href="/assets/logo.png" type="image/png" />
<meta name="theme-color" content="#08101c" />
<style>
  :root {
    --bg: #08101c;
    --panel: #0e192c;
    --panel-alt: #13223b;
    --border: rgba(212, 168, 83, 0.24);
    --gold: #d4a853;
    --cyan: #38bdf8;
    --green: #34d399;
    --amber: #f59e0b;
    --red: #f87171;
    --text: #e2e8f0;
    --muted: #94a3b8;
    --left-w: 265px;
    --right-w: 315px;
  }
  * { box-sizing: border-box; }
  html, body { margin: 0; padding: 0; background: var(--bg); color: var(--text); font-family: 'Segoe UI', system-ui, -apple-system, sans-serif; height: 100%; overflow: hidden; }
  .topbar {
    height: 58px; display: flex; align-items: center; justify-content: space-between;
    padding: 0 18px; background: rgba(14, 25, 44, 0.96); border-bottom: 1px solid var(--border); gap: 12px;
  }
  .brand { display: flex; align-items: center; gap: 12px; font-weight: 700; letter-spacing: 0.02em; flex-shrink: 0; }
  .brand img { width: 34px; height: 34px; object-fit: contain; }
  .brand .title { font-size: 16px; color: #f8fafc; }
  .brand .sub { font-size: 11px; color: var(--gold); text-transform: uppercase; letter-spacing: 0.08em; }
  .channel-bar { display: flex; align-items: center; gap: 8px; min-width: 220px; max-width: 380px; flex: 1; }
  .channel-bar select { padding: 6px 10px; font-size: 12px; }
  .top-actions { display: flex; align-items: center; gap: 8px; flex-shrink: 0; }
  .pill {
    display: inline-flex; align-items: center; gap: 6px; padding: 5px 11px; border-radius: 999px;
    font-size: 12px; font-weight: 600; border: 1px solid var(--border); background: var(--panel-alt);
    color: var(--text); cursor: pointer; transition: all 0.15s ease;
  }
  .pill:hover { border-color: var(--gold); color: #fff; }
  .pill.gold { border-color: rgba(212,168,83,0.55); color: var(--gold); }
  .pill.cyan { border-color: rgba(56,189,248,0.55); color: var(--cyan); }
  .pill.green { border-color: rgba(52,211,153,0.55); color: var(--green); }

  .shell {
    display: grid;
    grid-template-columns: var(--left-w) 4px 1fr 4px var(--right-w);
    height: calc(100vh - 58px);
  }
  body.hide-left .shell { grid-template-columns: 0px 0px 1fr 4px var(--right-w); }
  body.hide-right .shell { grid-template-columns: var(--left-w) 4px 1fr 0px 0px; }
  body.theater .shell, body.hide-left.hide-right .shell { grid-template-columns: 0px 0px 1fr 0px 0px; }
  .rail { background: var(--panel); overflow-y: auto; padding: 14px; border-right: 1px solid var(--border); }
  .rail.right { border-right: none; border-left: 1px solid var(--border); }
  .resizer { background: transparent; cursor: col-resize; transition: background 0.15s; }
  .resizer:hover { background: rgba(212,168,83,0.4); }
  .main { overflow-y: auto; padding: 18px 22px; background: radial-gradient(circle at top right, rgba(56,189,248,0.07), transparent 45%), var(--bg); }

  .nav-btn {
    width: 100%; text-align: left; padding: 9px 12px; margin-bottom: 5px; border-radius: 10px;
    border: 1px solid transparent; background: transparent; color: var(--text); cursor: pointer;
    font-size: 13px; display: flex; justify-content: space-between; align-items: center;
  }
  .nav-btn:hover { background: rgba(56,189,248,0.09); border-color: rgba(56,189,248,0.25); }
  .nav-btn.active { background: rgba(212,168,83,0.14); border-color: var(--gold); color: #fff; font-weight: 600; }

  .hero-banner {
    width: 100%; border-radius: 14px; border: 1px solid var(--border); overflow: hidden; margin-bottom: 18px;
    background: #060c16;
  }
  .hero-banner img { width: 100%; height: auto; display: block; object-fit: contain; }

  .card {
    background: var(--panel); border: 1px solid var(--border); border-radius: 12px;
    padding: 15px 16px; margin-bottom: 14px;
  }
  .card h3 { margin: 0 0 10px 0; font-size: 13px; color: var(--gold); letter-spacing: 0.04em; text-transform: uppercase; }
  .grid-4 { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 12px; margin-bottom: 14px; }
  .stat { background: var(--panel-alt); border: 1px solid var(--border); border-radius: 10px; padding: 12px; }
  .stat .num { font-size: 23px; font-weight: 700; color: var(--cyan); }
  .stat .lbl { font-size: 11px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.06em; margin-top: 2px; }

  input, textarea, select {
    width: 100%; background: #070e19; color: var(--text); border: 1px solid var(--border);
    border-radius: 8px; padding: 8px 10px; font-size: 13px; font-family: inherit;
  }
  textarea { min-height: 86px; resize: vertical; }
  .btn {
    padding: 8px 14px; border-radius: 8px; border: 1px solid var(--gold); background: rgba(212,168,83,0.16);
    color: #fff; font-weight: 600; font-size: 13px; cursor: pointer;
  }
  .btn:hover { background: rgba(212,168,83,0.28); }
  .btn.cyan { border-color: var(--cyan); background: rgba(56,189,248,0.15); }
  .btn.sm { padding: 5px 10px; font-size: 12px; }
  .item { padding: 10px 12px; border: 1px solid rgba(148,163,184,0.18); border-radius: 9px; margin-bottom: 8px; background: rgba(8,16,28,0.55); }
  .item-title { font-weight: 600; color: #f8fafc; margin-bottom: 4px; }
  .meta { font-size: 12px; color: var(--muted); }
  .tag { display: inline-block; padding: 2px 7px; border-radius: 999px; font-size: 11px; border: 1px solid var(--border); color: var(--gold); margin-right: 5px; }
  .tag.ok { border-color: rgba(52,211,153,0.5); color: var(--green); }
  .tag.warn { border-color: rgba(245,158,11,0.5); color: var(--amber); }
  .quota-bar { height: 8px; border-radius: 999px; background: #070e19; overflow: hidden; margin: 8px 0; border: 1px solid var(--border); }
  .quota-fill { height: 100%; background: linear-gradient(90deg, var(--cyan), var(--gold)); width: 0%; transition: width 0.3s ease; }

  /* Zen Mokugyo Loader */
  .mokugyo-loader { display: none; align-items: center; gap: 14px; padding: 12px 16px; border-radius: 12px; background: rgba(14,25,44,0.92); border: 1px solid var(--gold); margin-bottom: 14px; }
  .mokugyo-loader.active { display: flex; }
  .mokugyo-stage { position: relative; width: 54px; height: 48px; flex-shrink: 0; }
  .mokugyo-body { width: 46px; height: 46px; object-fit: contain; position: absolute; bottom: 0; left: 2px; animation: mokuPulse 1.1s ease-in-out infinite; }
  .mokugyo-mallet { width: 32px; height: 32px; object-fit: contain; position: absolute; top: -4px; right: 0; transform-origin: 85% 75%; animation: malletTap 1.1s ease-in-out infinite; }
  @keyframes malletTap { 0%, 100% { transform: rotate(-18deg); } 45% { transform: rotate(8deg); } 60% { transform: rotate(-14deg); } }
  @keyframes mokuPulse { 0%, 100% { transform: scale(1); } 45% { transform: scale(0.95); filter: drop-shadow(0 0 8px rgba(212,168,83,0.65)); } }

  .modal-backdrop { position: fixed; inset: 0; background: rgba(4,8,16,0.78); display: none; align-items: center; justify-content: center; z-index: 99; }
  .modal-backdrop.open { display: flex; }
  .modal { background: var(--panel); border: 1px solid var(--gold); border-radius: 14px; padding: 22px; max-width: 440px; width: 92%; }
</style>
</head>
<body>
<div class="topbar">
  <div class="brand">
    <img src="/assets/logo.png" alt="Roshi YouTube Logo" />
    <div>
      <div class="title">Roshi's YouTube Studio</div>
      <div class="sub">Multi-User · Multi-Channel · Local-First MCP</div>
    </div>
  </div>
  <div class="channel-bar">
    <select id="channelSelect" onchange="onChannelChange()">
      <option value="">All Channels &amp; Brand Accounts</option>
    </select>
  </div>
  <div class="top-actions">
    <span class="pill green" id="hostingBadge" onclick="showTab('hosting')">LOCAL ONLY</span>
    <button class="pill" onclick="toggleLeft()">Rails L</button>
    <button class="pill" onclick="toggleTheater()" title="Theater Mode (T)">Theater</button>
    <button class="pill" onclick="toggleFullscreen()" title="Fullscreen (F)">Fullscreen</button>
    <button class="pill gold" id="installAppBtn" style="display:none" onclick="openInstallModal()">Install App</button>
  </div>
</div>

<div class="shell">
  <aside class="rail left">
    <button class="nav-btn active" data-tab="overview" onclick="showTab('overview')">Overview <span class="meta" id="navVideos">0</span></button>
    <button class="nav-btn" data-tab="accounts" onclick="showTab('accounts')">Users &amp; Channels <span class="meta" id="navChannels">0</span></button>
    <button class="nav-btn" data-tab="videos" onclick="showTab('videos')">Videos &amp; Uploader <span class="meta" id="navUploads">0</span></button>
    <button class="nav-btn" data-tab="comments" onclick="showTab('comments')">Comments &amp; Mod <span class="meta" id="navComments">0</span></button>
    <button class="nav-btn" data-tab="playlists" onclick="showTab('playlists')">Playlists <span class="meta" id="navPlaylists">0</span></button>
    <button class="nav-btn" data-tab="analytics" onclick="showTab('analytics')">Analytics &amp; Quota</button>
    <button class="nav-btn" data-tab="cadence" onclick="showTab('cadence')">Series Cadence <span class="meta" id="navCadences">0</span></button>
    <button class="nav-btn" data-tab="search" onclick="showTab('search')">Vault FTS5 Search</button>
    <button class="nav-btn" data-tab="hosting" onclick="showTab('hosting')">Connect &amp; Hosting</button>
  </aside>
  <div class="resizer" id="resizerLeft"></div>

  <main class="main">
    <div class="mokugyo-loader" id="mokugyoLoader">
      <div class="mokugyo-stage">
        <img class="mokugyo-body" src="/assets/mokugyo.png" alt="Mokugyo" />
        <img class="mokugyo-mallet" src="/assets/mokugyo-mallet.png" alt="Mallet" />
      </div>
      <div>
        <div style="font-weight:700;color:var(--gold)" id="loaderTitle">Working quietly in your local vault...</div>
        <div class="meta" id="loaderSub">Roshi's YouTube MCP — Zero cloud lock-in</div>
      </div>
    </div>

    <section id="tab-overview">
      <div class="hero-banner">
        <img src="/assets/roshi-youtube-mcp-header.png" alt="Roshi's YouTube MCP Sanctuary" onerror="this.parentElement.style.display='none'" />
      </div>
      <div class="grid-4" id="statsGrid"></div>
      <div class="card">
        <h3>Recent Vaulted Videos</h3>
        <div id="overviewVideos" class="meta">Loading...</div>
      </div>
      <div class="card">
        <h3>Latest Comments</h3>
        <div id="overviewComments" class="meta">Loading...</div>
      </div>
    </section>

    <section id="tab-accounts" style="display:none">
      <div class="card">
        <h3>Connected Google Users (Multi-User)</h3>
        <div id="accountsList" class="meta">No users connected yet.</div>
      </div>
      <div class="card">
        <h3>YouTube Channels &amp; Brand Accounts (Multi-Channel)</h3>
        <div id="channelsList" class="meta">No channels discovered yet.</div>
      </div>
    </section>

    <section id="tab-videos" style="display:none">
      <div class="card">
        <h3>Stage Dry-Run Video Upload Draft</h3>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-bottom:10px;">
          <input id="draftTitle" placeholder="Video Title (<= 100 chars)" />
          <input id="draftVideoPath" placeholder="Local Video Path (.mp4 / .mov)" />
          <input id="draftThumbPath" placeholder="Thumbnail Path (<= 2 MB JPEG/PNG)" />
          <select id="draftPrivacy">
            <option value="private">Private</option>
            <option value="unlisted">Unlisted</option>
            <option value="public">Public</option>
            <option value="scheduled">Scheduled</option>
          </select>
        </div>
        <textarea id="draftDesc" placeholder="Description &amp; 0:00 chapter timestamps..."></textarea>
        <div style="margin-top:10px;display:flex;gap:8px;">
          <button class="btn" onclick="saveUploadDraft()">Save Upload Draft</button>
        </div>
      </div>
      <div class="card">
        <h3>oEmbed Live Public Check</h3>
        <div style="display:flex;gap:8px;">
          <input id="oembedInput" placeholder="Video ID or https://youtu.be/..." />
          <button class="btn cyan" onclick="checkOembed()">Verify 200 OK</button>
        </div>
        <pre id="oembedResult" class="meta" style="white-space:pre-wrap;margin-top:8px;"></pre>
      </div>
      <div class="card">
        <h3>Channel Videos</h3>
        <div id="videosList"></div>
      </div>
    </section>

    <section id="tab-comments" style="display:none">
      <div class="card">
        <h3>Comments &amp; Moderation Queue</h3>
        <div style="margin-bottom:10px;">
          <label class="meta"><input type="checkbox" id="unansweredOnly" style="width:auto;margin-right:6px;" onchange="loadComments()" /> Unanswered top-level comments only</label>
        </div>
        <div id="commentsList"></div>
      </div>
    </section>

    <section id="tab-playlists" style="display:none">
      <div class="card">
        <h3>Playlists &amp; Series</h3>
        <div id="playlistsList"></div>
      </div>
    </section>

    <section id="tab-analytics" style="display:none">
      <div class="card">
        <h3>Channel &amp; Video Analytics Snapshots</h3>
        <div id="analyticsList"></div>
      </div>
    </section>

    <section id="tab-cadence" style="display:none">
      <div class="card">
        <h3>Recurring Video Cadence Series</h3>
        <div id="cadencesList"></div>
      </div>
      <div class="card">
        <h3>Scheduled Upload Queue</h3>
        <div id="scheduledList"></div>
      </div>
    </section>

    <section id="tab-search" style="display:none">
      <div class="card">
        <h3>SQLite FTS5 Search (Videos, Comments, Playlists, Captions, Channels)</h3>
        <div style="display:flex;gap:8px;margin-bottom:12px;">
          <input id="searchQuery" placeholder="Search across all channels &amp; comments..." onkeydown="if(event.key==='Enter')runSearch()" />
          <button class="btn cyan" onclick="runSearch()">Search</button>
        </div>
        <div id="searchResults"></div>
      </div>
    </section>

    <section id="tab-hosting" style="display:none">
      <div class="card">
        <h3>Local-Only &amp; Opt-In Intranet (LAN) Hosting</h3>
        <div id="hostingPanel" class="meta">Loading hosting status...</div>
        <div style="margin-top:12px;display:flex;gap:8px;flex-wrap:wrap;">
          <button class="btn" onclick="toggleIntranet(true)">Enable Intranet (LAN)</button>
          <button class="btn cyan" onclick="toggleIntranet(false)">Return to Local Only</button>
          <button class="btn" onclick="rotateLanToken()">Rotate Bearer Token</button>
        </div>
      </div>
      <div class="card">
        <h3>Connect Any AI Host (Hermes · Antigravity · Claude · Codex · OpenClaw · VS Code)</h3>
        <pre class="meta" style="white-space:pre-wrap;background:#070e19;padding:12px;border-radius:8px;border:1px solid var(--border);">{
  "mcpServers": {
    "roshi-youtube-mcp": {
      "command": "python",
      "args": ["/path/to/roshi-youtube-mcp/bootstrap_mcp.py"]
    }
  }
}</pre>
      </div>
    </section>
  </main>

  <div class="resizer" id="resizerRight"></div>
  <aside class="rail right">
    <div class="card">
      <h3>API Quota (Pacific Day)</h3>
      <div id="quotaSummary" class="meta">0 / 9,000 units</div>
      <div class="quota-bar"><div class="quota-fill" id="quotaFill"></div></div>
      <div class="meta">Uploads = 1,600 units · Lists = 1 unit · Bridge Studio = 0 units</div>
    </div>
    <div class="card">
      <h3>Safety &amp; Policy</h3>
      <div id="policyCard" class="meta">Loading...</div>
    </div>
    <div class="card">
      <h3>Roshi Ecosystem</h3>
      <div id="ecosystemCard" class="meta">Checking siblings...</div>
    </div>
  </aside>
</div>

<div class="modal-backdrop" id="installModal">
  <div class="modal">
    <h3 style="margin-top:0;color:var(--gold);">Install Roshi's YouTube Studio</h3>
    <p class="meta">Install as a native desktop app on <strong>https://roshi.youtube.local/</strong> for one-click access to all your Google accounts &amp; YouTube channels.</p>
    <div style="display:flex;gap:8px;justify-content:flex-end;margin-top:16px;">
      <button class="pill" onclick="dismissInstall()">Not now</button>
      <button class="btn" onclick="confirmInstall()">Install App</button>
    </div>
  </div>
</div>

<script>
let selectedChannel = '';
let deferredPrompt = null;

function setLoading(active, title='Working quietly in your local vault...') {
  const el = document.getElementById('mokugyoLoader');
  document.getElementById('loaderTitle').textContent = title;
  el.classList.toggle('active', !!active);
}

async function api(path, opts={}) {
  const res = await fetch(path, opts);
  return await res.json();
}

function showTab(name) {
  document.querySelectorAll('main section').forEach(s => s.style.display = 'none');
  const sec = document.getElementById('tab-' + name);
  if (sec) sec.style.display = 'block';
  document.querySelectorAll('.nav-btn').forEach(b => b.classList.toggle('active', b.dataset.tab === name));
  if (name === 'comments') loadComments();
  if (name === 'videos') loadVideos();
  if (name === 'playlists') loadPlaylists();
  if (name === 'analytics') loadAnalytics();
  if (name === 'cadence') loadCadences();
}

function toggleLeft() { document.body.classList.toggle('hide-left'); }
function toggleTheater() { document.body.classList.toggle('theater'); }
function toggleFullscreen() {
  if (!document.fullscreenElement) document.documentElement.requestFullscreen().catch(()=>{});
  else document.exitFullscreen().catch(()=>{});
}
document.addEventListener('keydown', e => {
  if (['INPUT','TEXTAREA','SELECT'].includes((e.target||{}).tagName)) return;
  if (e.key === 't' || e.key === 'T') toggleTheater();
  if (e.key === 'f' || e.key === 'F') toggleFullscreen();
});

function onChannelChange() {
  selectedChannel = document.getElementById('channelSelect').value;
  refreshAll();
}

function esc(s) {
  return String(s||'').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
}

async function refreshAll() {
  setLoading(true, 'Refreshing multi-channel YouTube vault...');
  try {
    const st = await api('/api/v1/status');
    const c = (st.vault && st.vault.counts) || {};
    document.getElementById('navVideos').textContent = c.videos || 0;
    document.getElementById('navChannels').textContent = c.channels || 0;
    document.getElementById('navUploads').textContent = c.drafts || 0;
    document.getElementById('navComments').textContent = c.comments || 0;
    document.getElementById('navPlaylists').textContent = c.playlists || 0;
    document.getElementById('navCadences').textContent = c.cadence_series || 0;

    document.getElementById('statsGrid').innerHTML = [
      ['Google Users', c.accounts||0],
      ['Channels', c.channels||0],
      ['Videos', c.videos||0],
      ['Comments', c.comments||0],
      ['Playlists', c.playlists||0],
      ['Scheduled', c.scheduled_uploads||0],
    ].map(([l,n]) => `<div class="stat"><div class="num">${n}</div><div class="lbl">${l}</div></div>`).join('');

    const q = (st.vault && st.vault.quota_today) || {units_used:0, policy_budget:9000};
    const pct = Math.min(100, Math.round((q.units_used / Math.max(1, q.policy_budget)) * 100));
    document.getElementById('quotaSummary').textContent = `${q.units_used.toLocaleString()} / ${q.policy_budget.toLocaleString()} units (${pct}%)`;
    document.getElementById('quotaFill').style.width = pct + '%';

    const p = st.policy || {};
    document.getElementById('policyCard').innerHTML = `
      <div><span class="tag ${p.locked?'warn':'ok'}">${p.locked?'CLI LOCKED':'UNLOCKED'}</span>
      <span class="tag ${p.read_only_mode?'warn':'ok'}">${p.read_only_mode?'READ-ONLY':'DRY-RUN GATED'}</span></div>
      <div style="margin-top:6px;">Explicit channel for writes: <strong>${p.require_explicit_channel_for_writes?'Yes':'No'}</strong></div>`;

    const eco = st.ecosystem || {};
    document.getElementById('ecosystemCard').innerHTML = [
      ['Server Manager', eco.server_manager_online],
      ['Environment', eco.environment_online],
      ['Model Manager', eco.model_manager_online],
      ['Agent Board', eco.agent_board_online],
      ['Speech', eco.speech_daemon_online],
    ].map(([k,v]) => `<div>${k}: <strong style="color:${v?'var(--green)':'var(--muted)'}">${v?'Online':'Offline'}</strong></div>`).join('');

    const h = st.hosting || {};
    const hb = document.getElementById('hostingBadge');
    hb.textContent = h.mode === 'intranet' ? 'INTRANET (LAN)' : 'LOCAL ONLY';
    document.getElementById('hostingPanel').innerHTML = `
      <div>Mode: <strong>${esc(h.mode)}</strong> · URL: <strong>${esc(h.canonical_url)}</strong></div>
      <div>Bind: <code>${esc(h.bind_host)}:${esc(h.port)}</code> · Auth: <strong>${h.require_auth?'Bearer Required':'Open'}</strong></div>
      <div>Token preview: <code>${esc(h.token_preview||'—')}</code></div>`;

    const [accs, chs] = await Promise.all([api('/api/v1/accounts'), api('/api/v1/channels')]);
    const sel = document.getElementById('channelSelect');
    const prev = selectedChannel;
    sel.innerHTML = '<option value="">All Channels &amp; Brand Accounts</option>' +
      (chs.channels||[]).map(ch => `<option value="${esc(ch.channel_id)}">${esc(ch.title)} ${ch.handle?('('+esc(ch.handle)+')'):''}</option>`).join('');
    sel.value = prev;

    document.getElementById('accountsList').innerHTML = (accs.accounts||[]).map(a => `
      <div class="item">
        <div class="item-title">${esc(a.display_name||a.account_id)} ${a.is_default?'<span class="tag ok">Default</span>':''}</div>
        <div class="meta">ID: ${esc(a.account_id)} · Mode: ${esc(a.auth_mode)} · Email: ${esc(a.email||'—')} · Channels: ${a.channel_count||0}</div>
      </div>`).join('') || '<div class="meta">No Google users connected yet. Run <code>connect_youtube_browser</code> or <code>store_youtube_api_credentials</code>.</div>';

    document.getElementById('channelsList').innerHTML = (chs.channels||[]).map(ch => `
      <div class="item">
        <div class="item-title">${esc(ch.title)} ${ch.handle?('<span class="tag">'+esc(ch.handle)+'</span>'):''} ${ch.is_global_default?'<span class="tag ok">Global Default</span>':''}</div>
        <div class="meta">${esc(ch.channel_id)} · Account: ${esc(ch.account_id||'—')} · Type: ${esc(ch.channel_type)} · Subs: ${(ch.subscriber_count||0).toLocaleString()} · Videos: ${(ch.video_count||0).toLocaleString()}</div>
      </div>`).join('') || '<div class="meta">No YouTube channels discovered yet.</div>';

    await Promise.all([loadVideos(), loadComments()]);
  } finally {
    setLoading(false);
  }
}

async function loadVideos() {
  const qs = selectedChannel ? ('?channel_id=' + encodeURIComponent(selectedChannel)) : '';
  const data = await api('/api/v1/videos' + qs);
  const html = (data.videos||[]).map(v => `
    <div class="item">
      <div class="item-title">${esc(v.title)} <span class="tag">${esc(v.privacy_status)}</span> ${v.oembed_verified?'<span class="tag ok">oEmbed 200 OK</span>':''}</div>
      <div class="meta">${esc(v.video_id)} · Channel: ${esc(v.channel_id||'—')} · Views: ${(v.view_count||0).toLocaleString()} · Comments: ${(v.comment_count||0).toLocaleString()}</div>
    </div>`).join('') || '<div class="meta">No videos vaulted yet.</div>';
  document.getElementById('videosList').innerHTML = html;
  document.getElementById('overviewVideos').innerHTML = html;
}

async function loadComments() {
  const p = new URLSearchParams();
  if (selectedChannel) p.set('channel_id', selectedChannel);
  if (document.getElementById('unansweredOnly').checked) p.set('unanswered_only', '1');
  const data = await api('/api/v1/comments?' + p.toString());
  const html = (data.comments||[]).map(c => `
    <div class="item">
      <div class="item-title">${esc(c.author_name||'Viewer')} <span class="tag">${esc(c.moderation_status)}</span> ${c.replied_by_owner?'<span class="tag ok">Replied</span>':''}</div>
      <div>${esc(c.body)}</div>
      <div class="meta">Video: ${esc(c.video_id)} · Likes: ${c.like_count||0} · ${esc(c.published_at||'')}</div>
    </div>`).join('') || '<div class="meta">No comments vaulted yet.</div>';
  document.getElementById('commentsList').innerHTML = html;
  document.getElementById('overviewComments').innerHTML = html;
}

async function loadPlaylists() {
  const qs = selectedChannel ? ('?channel_id=' + encodeURIComponent(selectedChannel)) : '';
  const data = await api('/api/v1/playlists' + qs);
  document.getElementById('playlistsList').innerHTML = (data.playlists||[]).map(p => `
    <div class="item">
      <div class="item-title">${esc(p.title)} <span class="tag">${esc(p.privacy_status)}</span></div>
      <div class="meta">${esc(p.playlist_id)} · Channel: ${esc(p.channel_id||'—')} · Items: ${p.item_count||0}</div>
    </div>`).join('') || '<div class="meta">No playlists synced yet.</div>';
}

async function loadAnalytics() {
  const qs = selectedChannel ? ('?channel_id=' + encodeURIComponent(selectedChannel)) : '';
  const data = await api('/api/v1/analytics' + qs);
  document.getElementById('analyticsList').innerHTML = (data.snapshots||[]).map(s => `
    <div class="item">
      <div class="item-title">Period ${esc(s.period)} · Channel ${esc(s.channel_id||'—')}</div>
      <div class="meta">Views: ${(s.views||0).toLocaleString()} · Watch min: ${(s.estimated_minutes_watched||0).toFixed(1)} · Subs: +${s.subscribers_gained||0} / -${s.subscribers_lost||0} · Likes: ${s.likes||0}</div>
    </div>`).join('') || '<div class="meta">No analytics snapshots captured yet.</div>';
}

async function loadCadences() {
  const data = await api('/api/v1/cadences');
  document.getElementById('cadencesList').innerHTML = (data.cadences||[]).map(c => `
    <div class="item">
      <div class="item-title">${esc(c.name)} <span class="tag">${esc(c.slug)}</span></div>
      <div class="meta">Channel: ${esc(c.channel_id||'default')} · Days: ${(c.weekdays||[]).join(', ')} @ ${esc(c.post_time_local)} (${esc(c.timezone)})</div>
    </div>`).join('') || '<div class="meta">No cadence series configured yet.</div>';
  document.getElementById('scheduledList').innerHTML = (data.scheduled||[]).map(s => `
    <div class="item">
      <div class="item-title">${esc(s.title)} <span class="tag">${esc(s.status)}</span></div>
      <div class="meta">${esc(s.schedule_at)} · Channel: ${esc(s.channel_id||'default')} · ${esc(s.video_path)}</div>
    </div>`).join('') || '<div class="meta">No scheduled uploads queued.</div>';
}

async function runSearch() {
  const q = document.getElementById('searchQuery').value.trim();
  if (!q) return;
  const p = new URLSearchParams({q});
  if (selectedChannel) p.set('channel_id', selectedChannel);
  const data = await api('/api/v1/search?' + p.toString());
  document.getElementById('searchResults').innerHTML = (data.results||[]).map(r => `
    <div class="item">
      <div class="item-title"><span class="tag">${esc(r.item_type)}</span> ${esc(r.title)}</div>
      <div class="meta">${esc(r.snippet)}</div>
    </div>`).join('') || '<div class="meta">No matches found.</div>';
}

async function saveUploadDraft() {
  const body = {
    title: document.getElementById('draftTitle').value,
    video_path: document.getElementById('draftVideoPath').value,
    thumbnail_path: document.getElementById('draftThumbPath').value,
    privacy_status: document.getElementById('draftPrivacy').value,
    body: document.getElementById('draftDesc').value,
    channel_id: selectedChannel,
  };
  await api('/api/v1/drafts', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body)});
  refreshAll();
}

async function checkOembed() {
  const v = document.getElementById('oembedInput').value.trim();
  if (!v) return;
  const data = await api('/api/v1/oembed?video=' + encodeURIComponent(v));
  document.getElementById('oembedResult').textContent = JSON.stringify(data, null, 2);
}

async function toggleIntranet(enable) {
  await api('/api/v1/hosting', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({action: enable?'enable_intranet':'disable_intranet'})});
  refreshAll();
}
async function rotateLanToken() {
  await api('/api/v1/hosting', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({action: 'rotate_token'})});
  refreshAll();
}

function isCanonicalOrigin() {
  return window.location.protocol === 'https:' && window.location.hostname.toLowerCase() === 'roshi.youtube.local';
}
window.addEventListener('beforeinstallprompt', (e) => {
  if (!isCanonicalOrigin()) return;
  e.preventDefault();
  deferredPrompt = e;
  document.getElementById('installAppBtn').style.display = 'inline-flex';
});
function openInstallModal() { if (isCanonicalOrigin()) document.getElementById('installModal').classList.add('open'); }
async function dismissInstall() {
  document.getElementById('installModal').classList.remove('open');
  await api('/api/v1/app/dismiss-install', {method:'POST'});
}
async function confirmInstall() {
  if (deferredPrompt) { deferredPrompt.prompt(); await deferredPrompt.userChoice; deferredPrompt = null; }
  await api('/api/v1/app/install', {method:'POST'});
  document.getElementById('installModal').classList.remove('open');
  document.getElementById('installAppBtn').style.display = 'none';
}

if ('serviceWorker' in navigator && isCanonicalOrigin()) {
  navigator.serviceWorker.register('/sw.js').catch(()=>{});
}
refreshAll();
</script>
</body>
</html>
"""


def create_dashboard_server(
    *,
    vault: YouTubeVault | None = None,
    port: int = DEFAULT_DASHBOARD_PORT,
    state_dir: Path | None = None,
) -> ThreadingHTTPServer:
    v = vault or YouTubeVault()
    cfg_dir = state_dir or v.config_dir
    hosting_cfg = load_hosting_config(cfg_dir)
    bind_host = "0.0.0.0" if hosting_cfg.get("mode") == "intranet" else "127.0.0.1"

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, data: Any, status: int = 200) -> None:
            raw = json.dumps(data, indent=2, default=str).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _send_bytes(self, content: bytes, content_type: str, status: int = 200) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return {}
            raw = self.rfile.read(min(length, 2_000_000))
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}

        def _check_auth(self) -> bool:
            ok, reason = authorize_request(self.client_address[0], self.headers, state_dir=cfg_dir)
            if not ok:
                self._send_json({"error": reason}, status=HTTPStatus.UNAUTHORIZED)
                return False
            return True

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)

            if path == "/api/v1/health":
                self._send_json({"status": "ok", "service_id": SERVICE_ID, "version": __version__, "canonical_url": f"{CANONICAL_URL}/"})
                return
            if path == "/manifest.webmanifest":
                self._send_bytes(json.dumps(build_web_manifest()).encode("utf-8"), "application/manifest+json; charset=utf-8")
                return
            if path == "/sw.js":
                self._send_bytes(SERVICE_WORKER_JS.encode("utf-8"), "application/javascript; charset=utf-8")
                return
            if path.startswith("/assets/"):
                rel = Path(path[len("/assets/"):]).name
                fp = ASSETS_DIR / rel
                if fp.is_file():
                    mime = mimetypes.guess_type(str(fp))[0] or "application/octet-stream"
                    self._send_bytes(fp.read_bytes(), mime)
                    return
                self._send_json({"error": "asset not found"}, status=404)
                return

            if not self._check_auth():
                return

            if path in ("/", "/index.html"):
                self._send_bytes(STUDIO_HTML.encode("utf-8"), "text/html; charset=utf-8")
                return
            if path == "/api/v1/status":
                self._send_json(
                    {
                        "service_id": SERVICE_ID,
                        "service_name": SERVICE_NAME,
                        "version": __version__,
                        "canonical_url": f"{CANONICAL_URL}/",
                        "vault": v.get_stats(),
                        "hosting": get_hosting_status(cfg_dir, port=port),
                        "policy": load_policy(cfg_dir).to_dict(),
                        "ecosystem": get_ecosystem_status(),
                        "browser": get_browser_diagnostics(),
                    }
                )
                return
            if path == "/api/v1/accounts":
                self._send_json({"accounts": v.list_accounts()})
                return
            if path == "/api/v1/channels":
                acc = (qs.get("account_id") or [None])[0]
                self._send_json({"channels": v.list_channels(account_id=acc)})
                return
            if path == "/api/v1/videos":
                cid = (qs.get("channel_id") or [None])[0]
                self._send_json({"videos": v.list_videos(channel_id=cid, limit=100)})
                return
            if path == "/api/v1/comments":
                cid = (qs.get("channel_id") or [None])[0]
                vid = (qs.get("video_id") or [None])[0]
                unans = (qs.get("unanswered_only") or ["0"])[0] in ("1", "true", "yes")
                self._send_json({"comments": v.list_comments(channel_id=cid, video_id=vid, unanswered_only=unans, limit=100)})
                return
            if path == "/api/v1/playlists":
                cid = (qs.get("channel_id") or [None])[0]
                self._send_json({"playlists": v.list_playlists(channel_id=cid, limit=100)})
                return
            if path == "/api/v1/analytics":
                cid = (qs.get("channel_id") or [None])[0]
                self._send_json({"snapshots": v.list_analytics_snapshots(channel_id=cid, limit=50)})
                return
            if path == "/api/v1/quota":
                acc = (qs.get("account_id") or [None])[0]
                self._send_json(v.get_quota_summary(account_id=acc))
                return
            if path == "/api/v1/cadences":
                self._send_json({"cadences": v.list_cadence_series(), "scheduled": v.list_scheduled_uploads(limit=100)})
                return
            if path == "/api/v1/search":
                q = (qs.get("q") or [""])[0]
                cid = (qs.get("channel_id") or [None])[0]
                self._send_json({"query": q, "results": v.search(q, channel_id=cid, limit=40)})
                return
            if path == "/api/v1/oembed":
                vid = (qs.get("video") or [""])[0]
                self._send_json(verify_video_oembed(vid))
                return
            if path == "/api/v1/hosting":
                self._send_json(get_hosting_status(cfg_dir, port=port))
                return
            if path == "/api/v1/app/status":
                self._send_json(get_app_install_status(cfg_dir))
                return
            self._send_json({"error": f"Unknown endpoint: {path}"}, status=404)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            if not is_loopback_request(self.client_address[0], self.headers):
                self._send_json({"error": "Mutations are restricted to loopback host."}, status=HTTPStatus.FORBIDDEN)
                return
            body = self._read_json()

            if path == "/api/v1/hosting":
                act = str(body.get("action") or "status").strip().lower()
                if act == "enable_intranet":
                    self._send_json(enable_intranet(cfg_dir, port=port))
                elif act == "disable_intranet":
                    self._send_json(disable_intranet(cfg_dir, port=port))
                elif act == "rotate_token":
                    self._send_json(rotate_token(cfg_dir, port=port))
                else:
                    self._send_json(get_hosting_status(cfg_dir, port=port))
                return
            if path == "/api/v1/drafts":
                draft = v.save_draft(
                    title=str(body.get("title") or ""),
                    body=str(body.get("body") or ""),
                    channel_id=str(body.get("channel_id") or ""),
                    video_path=str(body.get("video_path") or ""),
                    thumbnail_path=str(body.get("thumbnail_path") or ""),
                    privacy_status=str(body.get("privacy_status") or "private"),
                )
                self._send_json({"status": "saved", "draft": draft})
                return
            if path == "/api/v1/channels/default":
                ch = v.set_default_channel(str(body.get("channel_id") or ""))
                self._send_json({"status": "updated", "channel": ch})
                return
            if path == "/api/v1/cadences/plan":
                res = plan_and_enqueue_cadence(v, slug=str(body.get("slug") or ""), dry_run=True)
                self._send_json(res)
                return
            if path == "/api/v1/app/install":
                self._send_json(mark_app_install_state(installed=True, dismissed=False, state_dir=cfg_dir))
                return
            if path == "/api/v1/app/dismiss-install":
                self._send_json(mark_app_install_state(dismissed=True, state_dir=cfg_dir))
                return
            if path == "/api/v1/app/open":
                self._send_json(open_dashboard_window(port=port))
                return
            self._send_json({"error": f"Unknown POST endpoint: {path}"}, status=404)

    def _get_lan_state() -> dict[str, Any]:
        cfg = load_hosting_config(cfg_dir)
        st = get_hosting_status(cfg_dir, port=port)
        return {
            "mode": st.get("mode", "local_only"),
            "port": port,
            "require_auth": bool(st.get("require_auth", True)),
            "bearer_token": str(cfg.get("bearer_token") or ""),
            "lan_ips": st.get("lan_ips") or [],
        }

    wrapped = wrap_handler_with_lan_share(
        Handler,
        service_name=SERVICE_NAME,
        local_hostname=CANONICAL_HOSTNAME,
        get_state_fn=_get_lan_state,
    )
    server, actual_port, _fell_back = bind_http_server_with_fallback(
        ThreadingHTTPServer,
        bind_host,
        int(port),
        wrapped,
    )
    if port != 0:
        register_with_server_manager(
            port=actual_port,
            expected_exposure="intranet" if hosting_cfg.get("mode") == "intranet" else "local_only",
        )
    return server


def serve_dashboard(*, port: int = DEFAULT_DASHBOARD_PORT) -> None:
    srv = create_dashboard_server(port=port)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
