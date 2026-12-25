<!-- mcp-name: io.github.RIAEvangelist/roshi-youtube-mcp -->

<p align="center">
  <a href="https://riaevangelist.github.io/roshi-youtube-mcp/">
    <img src="assets/roshi-youtube-mcp-header.png" alt="Roshi's YouTube MCP — Multi-User & Multi-Channel Local YouTube Studio" width="100%" />
  </a>
</p>

<h1 align="center">Roshi's YouTube MCP</h1>

<p align="center">
  <strong>100% Local-First Multi-User &amp; Multi-Channel YouTube Studio MCP</strong><br/>
  Resumable Video &amp; Shorts Uploads · &le;2 MB Thumbnail Prep · Playlists &amp; Captions · oEmbed 200 OK Draft Guard · Comments &amp; Moderation · YouTube Data &amp; Analytics API · TWiN's Bridge Studio Automation · Daily Quota Ledger · Series Cadences · Google Takeout Importer · SHA-256 FTS5 Vault
</p>

<p align="center">
  <a href="https://riaevangelist.github.io/roshi-youtube-mcp/"><strong>Documentation Site</strong></a> ·
  <a href="https://riaevangelist.github.io/roshi-youtube-mcp/surfaces.html">Multi-Channel &amp; Uploads</a> ·
  <a href="https://riaevangelist.github.io/roshi-youtube-mcp/tools.html">MCP Tools &amp; CLI</a> ·
  <a href="https://riaevangelist.github.io/roshi-youtube-mcp/security.html">Privacy &amp; Safety</a> ·
  <a href="https://roshi.thewizardnexus.com/"><strong>Roshi Storefront</strong></a> &middot;
  <a href="https://thewizardnexus.com/"><strong>The Wizard Nexus</strong></a> &middot;
  <a href="https://github.com/RIAEvangelist/roshi-youtube-mcp"><strong>GitHub Repository</strong></a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/version-0.1.0-d4a853?style=flat-square" alt="Version 0.1.0" />
  <img src="https://img.shields.io/badge/python-%3E%3D3.10-38bdf8?style=flat-square" alt="Python >=3.10" />
  <img src="https://img.shields.io/badge/MCP-2.x-d4a853?style=flat-square" alt="MCP 2.x" />
  <img src="https://img.shields.io/badge/AI%20Hosts-Hermes%20%7C%20Antigravity%20%7C%20Claude%20%7C%20Codex%20%7C%20OpenClaw%20%7C%20VS%20Code-0e192c?style=flat-square" alt="Multi-AI Hosts" />
  <img src="https://img.shields.io/badge/platforms-Windows%20%7C%20macOS%20%7C%20Linux-34d399?style=flat-square" alt="Windows | macOS | Linux" />
  <img src="https://img.shields.io/badge/license-MIT-94a3b8?style=flat-square" alt="MIT License" />
</p>

<p align="center">
  <strong>Available On:</strong>
  <a href="https://github.com/RIAEvangelist/roshi-youtube-mcp">GitHub</a> ·
  <a href="https://pypi.org/project/roshi-youtube-mcp/">PyPI</a> ·
  <a href="https://registry.modelcontextprotocol.io/v0.1/servers?search=io.github.RIAEvangelist/roshi-youtube-mcp">Official MCP Registry</a> ·
  <a href="https://glama.ai/mcp/servers/@RIAEvangelist/roshi-youtube-mcp">Glama Directory</a>
</p>


<p align="center">
  <a href="https://glama.ai/mcp/servers/@RIAEvangelist/roshi-youtube-mcp">
    <img width="380" height="200" src="https://glama.ai/mcp/servers/@RIAEvangelist/roshi-youtube-mcp/badge" alt="Roshi's YouTube MCP on Glama" />
  </a>
</p>

> **100% Local-First Notice:** `roshi-youtube-mcp` is designed to be **installed and run locally on your own machine, device, or private server** — never a cloud SaaS. All encrypted Google OAuth2 tokens, SQLite FTS5 vaults, cadence schedules, watch rules, and SHA-256 archive bundles stay strictly on hardware you control (`%LOCALAPPDATA%\TWiN\Roshi-MCP\youtube\` on Windows, `~/Library/Application Support/TWiN/Roshi-MCP/youtube/` on macOS, `~/.local/share/TWiN/Roshi-MCP/youtube/` on Linux). Optional Intranet (LAN) Studio access is strictly opt-in with Bearer authentication and offline QR pairing.

---

## Dual-Transport Multi-User & Multi-Channel Coverage

| Surface / Capability | Official YouTube Data &amp; Analytics API (DPAPI OAuth2) | TWiN's Bridge MV3 (`studio.youtube.com`) | Offline Takeout Importer | Dry-Run-Safe Outbound |
|---|---|---|---|---|
| **Multi-User &amp; Brand Accounts** | Per-account / per-Brand-Account encrypted OAuth2 tokens | Multi-profile Chrome/Edge switching &amp; `channel_switcher` discovery | Multi-archive tagging | Explicit `account_id` + `channel_id` targeting |
| **Video &amp; Shorts Uploads** | Resumable 8 MiB chunked upload, `thumbnails.set`, `playlistItems.insert` | Live Studio uploader, active-tab Polymer playlist selection, zero quota cost | `videos/*.json` | Dry-run preflight validation + `oEmbed 200 OK` guard |
| **Comments &amp; Moderation** | `commentThreads.list`, replies, top-level comments, hold/publish/reject/ban/delete | Studio inbox sync (`ytcp-comment-thread`) | `my-comments/*.csv` | Non-destructive chain-of-custody + dry-run gate |
| **Playlists &amp; Captions** | Create playlists, localize titles/descriptions (`videos.update` / `playlists.update`), `.srt`/`.vtt` captions (`captions.list`/`insert`/`update`/`download`) | Studio playlists, Translations editor &amp; subtitle upload | `playlists/*.csv` | Dry-run gated mutations + 10-locale validator |
| **Data, Analytics &amp; Quota** | YouTube Analytics API v2 reports + Pacific-day quota unit ledger | Studio analytics &amp; video stats | `watch-history.json`, `subscriptions.csv` | Local SQLite FTS5 search &amp; SHA-256 exports |
| **Series Cadence Engine** | Multi-channel collision-free release scheduler (`America/Chicago` / any IANA TZ) | Studio scheduling support | Exportable bundles | Dry-run `plan` before `enqueue` |

---

## Quick Start

### 1. Install Locally
```bash
git clone https://github.com/RIAEvangelist/roshi-youtube-mcp.git
cd roshi-youtube-mcp
pip install -e .
```

### 2. Connect to Any AI Host (Hermes, Antigravity, Claude Code, Codex, OpenClaw, VS Code)
```json
{
  "mcpServers": {
    "roshi-youtube-mcp": {
      "command": "python",
      "args": ["/path/to/roshi-youtube-mcp/bootstrap_mcp.py"]
    }
  }
}
```

### 3. Standalone CLI & Studio Dashboard
```bash
roshi-youtube-cli doctor
roshi-youtube-cli connect --email creator@example.com
roshi-youtube-cli channels list
roshi-youtube-cli sync videos --channel-id UC...
roshi-youtube-cli upload ./episode.mp4 --title "Episode 1" --thumbnail ./thumb.png --privacy public
roshi-youtube-cli oembed https://youtu.be/VIDEO_ID
roshi-youtube-cli import ~/Downloads/takeout-youtube.zip
roshi-youtube-cli search "chapter"
roshi-youtube-cli quota
roshi-youtube-cli hosting open-dashboard
roshi-youtube-cli policy lock
```

## Accessibility & Internationalization (WAI-ARIA 1.2 + 10 Locales)

The documentation site and local status/intranet UI ([`site/i18n.js`](site/i18n.js), [`youtube_mcp/dashboard.py`](youtube_mcp/dashboard.py), [`youtube_mcp/hosting.py`](youtube_mcp/hosting.py), [`youtube_mcp/lan_share.py`](youtube_mcp/lan_share.py)) provide accessible, localized interfaces:
- **WAI-ARIA 1.2 & Keyboard Ergonomics:** Semantic landmarks, skip-to-content navigation, accessible labels/status announcements, responsive mobile layouts, and keyboard focus management.
- **10 Languages with RTL Support (`Intl.Locale`):** Browser auto-detection and switcher support for `en`, `es`, `fr`, `de`, `ja`, `ko`, `zh`, `ar` (RTL `dir="rtl"`), `pt`, `hi`.

## The Wizard Nexus & Roshi Ecosystem

**Roshi's YouTube MCP** (`v0.1.0`) is built by **RIAEvangelist (Roshi)** as part of **The Wizard Nexus (TWiN)** local-first multi-user YouTube Studio archive and workflow ecosystem:
- **The Wizard Nexus:** [https://thewizardnexus.com/](https://thewizardnexus.com/) | **Technology & Architecture:** [https://thewizardnexus.com/technology.html](https://thewizardnexus.com/technology.html)
- **Roshi MCP Environment & Storefront:** [https://roshi.thewizardnexus.com/](https://roshi.thewizardnexus.com/)
- **Companion TWiN Platforms:** **Redress** ([https://redress.thewizardnexus.com/](https://redress.thewizardnexus.com/)) | **Sentinel** ([https://sentinel.thewizardnexus.com/](https://sentinel.thewizardnexus.com/)) | **PreCrisis** ([https://precrisis.ai/](https://precrisis.ai/))
- **Documentation Site:** [https://riaevangelist.github.io/roshi-youtube-mcp/](https://riaevangelist.github.io/roshi-youtube-mcp/)

## License

MIT License. See [LICENSE](LICENSE). Commercial storefront and ecosystem information: [https://roshi.thewizardnexus.com/](https://roshi.thewizardnexus.com/).
