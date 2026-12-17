"""TWiN's Bridge MV3 live browser controller for YouTube & YouTube Studio.

Uses TWiN's Bridge MV3 first (`ensure_twin_bridge_session(..., raise_if_installed=True)`) so
Roshi's YouTube MCP attaches cleanly to the user's real signed-in Chrome/Edge/Firefox profiles:
  - Supports **multiple Google users** via `profile_directory` / `account_hint` (email)
  - Supports **multiple YouTube channels & Brand Accounts** per Google user via
    `youtube.com/channel_switcher` discovery and direct `studio.youtube.com/channel/<UC...>/...` routing
  - Zero Chrome remote-debugging popups, zero frozen tabs, luminous gold/cyan indicator
  - Strict cookie hygiene (NEVER logs, prints, or returns Google `SAPISID`/`SID`/`OSID` values)
  - Dry-run preview gate (`dry_run=True` default; requires `dry_run=False, confirm=True`)
  - Active-tab Polymer `tp-yt-iron-list` playlist selection & `oEmbed 200 OK` post-publish verification
"""

from __future__ import annotations

import datetime as dt
import hashlib
import time
from pathlib import Path
from typing import Any

from . import SERVICE_ID, SERVICE_NAME, SUPPORTED_SURFACES, SURFACE_META
from .browser_profiles import list_all_browser_profiles_summary as _raw_browser_diagnostics
from .media import extract_video_id, parse_chapters, prepare_thumbnail, validate_video_package, verify_video_oembed
from .policy import load_policy
from .twin_bridge_client import (
    TwinBridgeClient,
    ensure_twin_bridge_session,
    get_twin_bridge_status,
)
from .vault import YouTubeVault


def get_browser_diagnostics() -> dict[str, Any]:
    """Return safe Chrome/Edge profile + TWiN's Bridge diagnostics (zero secrets)."""
    diag = _raw_browser_diagnostics()
    tb = get_twin_bridge_status(mcp_id=SERVICE_ID)
    diag["twin_bridge"] = {
        "server_manager_online": bool(tb.get("server_manager_online")),
        "extension_installed": bool(tb.get("extension_installed")),
        "connected": bool(tb.get("connected")),
        "active_session_count": len(tb.get("sessions") or []),
    }
    return diag


def _discover_channels_js() -> str:
    return """() => {
      const results = [];
      const seen = new Set();
      // YouTube channel_switcher page & Studio channel links
      const items = document.querySelectorAll('ytd-account-item-renderer, a[href*="/channel/UC"], a[href*="studio.youtube.com/channel/UC"]');
      for (const el of items) {
        const text = (el.innerText || '').trim();
        const link = el.tagName === 'A' ? el : el.querySelector('a[href*="/channel/UC"]');
        const href = link ? (link.getAttribute('href') || '') : '';
        const m = href.match(/\\/channel\\/(UC[A-Za-z0-9_-]{20,})/);
        const cid = m ? m[1] : '';
        const lines = text.split('\\n').map(s => s.trim()).filter(Boolean);
        const title = lines[0] || '';
        const handleLine = lines.find(l => l.startsWith('@')) || '';
        const subsLine = lines.find(l => /subscriber/i.test(l)) || '';
        const key = cid || (title + '|' + handleLine);
        if (!key || seen.has(key)) continue;
        seen.add(key);
        results.push({
          channel_id: cid,
          title,
          handle: handleLine,
          subscribers_text: subsLine,
          studio_url: cid ? ('https://studio.youtube.com/channel/' + cid) : ''
        });
      }
      // Also inspect current Studio URL if already on studio.youtube.com/channel/UC...
      const curMatch = window.location.href.match(/studio\\.youtube\\.com\\/channel\\/(UC[A-Za-z0-9_-]{20,})/);
      if (curMatch && !seen.has(curMatch[1])) {
        const nameEl = document.querySelector('#entity-name, .entity-name, #channel-title');
        results.unshift({
          channel_id: curMatch[1],
          title: nameEl ? nameEl.innerText.trim() : curMatch[1],
          handle: '',
          subscribers_text: '',
          studio_url: 'https://studio.youtube.com/channel/' + curMatch[1]
        });
      }
      return { url: window.location.href, title: document.title, channels: results };
    }"""


def _extract_studio_videos_js(limit: int = 25) -> str:
    return f"""() => {{
      const rows = Array.from(document.querySelectorAll('ytcp-video-row')).slice(0, {int(max(1, min(100, limit)))});
      return rows.map(row => {{
        const titleEl = row.querySelector('#video-title');
        const href = titleEl ? (titleEl.getAttribute('href') || '') : '';
        const m = href.match(/\\/video\\/([A-Za-z0-9_-]{{11}})/);
        const videoId = m ? m[1] : '';
        const title = titleEl ? titleEl.innerText.trim() : '';
        const descEl = row.querySelector('#description');
        const visEl = row.querySelector('.visibility-cell, [id*="visibility"]');
        const dateEl = row.querySelector('.tablecell-date');
        const viewsEl = row.querySelector('.tablecell-views');
        const commentsEl = row.querySelector('.tablecell-comments');
        const num = (el) => {{
          const raw = el ? (el.innerText || '').replace(/,/g, '') : '';
          const nm = raw.match(/(\\d+)/);
          return nm ? parseInt(nm[1], 10) : 0;
        }};
        const visText = (visEl ? visEl.innerText : '').toLowerCase();
        let privacy = 'public';
        if (visText.includes('draft')) privacy = 'draft';
        else if (visText.includes('private')) privacy = 'private';
        else if (visText.includes('unlisted')) privacy = 'unlisted';
        else if (visText.includes('scheduled')) privacy = 'scheduled';
        return {{
          video_id: videoId,
          title,
          description: descEl ? descEl.innerText.trim() : '',
          privacy_status: privacy,
          published_at: dateEl ? dateEl.innerText.trim() : '',
          view_count: num(viewsEl),
          comment_count: num(commentsEl),
        }};
      }}).filter(v => v.video_id || v.title);
    }}"""


def _extract_studio_comments_js(limit: int = 30) -> str:
    return f"""() => {{
      const threads = Array.from(document.querySelectorAll('ytcp-comment-thread')).slice(0, {int(max(1, min(100, limit)))});
      return threads.map((t, idx) => {{
        const authorEl = t.querySelector('#author-text, .author-text');
        const bodyEl = t.querySelector('#content-text, yt-formatted-string#content-text');
        const videoLink = t.querySelector('a[href*="/video/"]');
        const href = videoLink ? (videoLink.getAttribute('href') || '') : '';
        const m = href.match(/\\/video\\/([A-Za-z0-9_-]{{11}})/);
        const timeEl = t.querySelector('.published-time-text');
        return {{
          index: idx,
          video_id: m ? m[1] : '',
          author_name: authorEl ? authorEl.innerText.trim() : '',
          body: bodyEl ? bodyEl.innerText.trim() : '',
          published_at: timeEl ? timeEl.innerText.trim() : '',
        }};
      }}).filter(c => c.body);
    }}"""


class YouTubeBrowserController:
    """Live YouTube & YouTube Studio controller powered by TWiN's Bridge MV3."""

    def __init__(self, vault: YouTubeVault, *, config_dir: Path | None = None) -> None:
        self.vault = vault
        self.config_dir = config_dir or vault.config_dir

    def _acquire_client(
        self,
        url: str = "https://studio.youtube.com/",
        *,
        browser_id: str | None = None,
        profile_directory: str | None = None,
        account_hint: str | None = None,
    ) -> tuple[TwinBridgeClient, dict[str, Any]]:
        session = ensure_twin_bridge_session(
            url,
            browser_id=browser_id,
            profile_directory=profile_directory,
            account_hint=account_hint,
            mcp_id=SERVICE_ID,
            raise_if_installed=True,
        )
        if session is None:
            raise RuntimeError(
                "TWiN's Bridge MV3 is not currently connected. Ensure Roshi Server Manager "
                "(https://roshi.servers.local/) is running and TWiN's Bridge extension is active in Chrome/Edge."
            )
        client = TwinBridgeClient(
            mcp_id=SERVICE_ID,
            session_id=session["session_id"],
            browser_id=session.get("browser", ""),
            profile_directory=session.get("profile_directory", ""),
        )
        return client, session

    def _account_id_from_session(self, session: dict[str, Any], account_hint: str | None = None) -> str:
        email = str(session.get("profile_email") or account_hint or "").strip().lower()
        if email and "@" in email:
            return f"yt_bridge_{email.replace('@', '_at_')}"
        browser = str(session.get("browser") or "chrome")
        pdir = str(session.get("profile_directory") or "default").lower().replace(" ", "_")
        return f"yt_bridge_{browser}_{pdir}"

    def connect_session(
        self,
        *,
        surface: str = "studio",
        browser_id: str | None = None,
        profile_directory: str | None = None,
        account_hint: str | None = None,
        discover_channels: bool = True,
    ) -> dict[str, Any]:
        """Attach to a signed-in Google/YouTube browser profile via TWiN's Bridge and discover channels."""
        meta = SURFACE_META.get(surface, SURFACE_META["studio"])
        target_url = meta["web_url"]
        client, session = self._acquire_client(
            target_url,
            browser_id=browser_id,
            profile_directory=profile_directory,
            account_hint=account_hint,
        )
        account_id = self._account_id_from_session(session, account_hint)
        email = str(session.get("profile_email") or account_hint or "").strip()

        discovered: list[dict[str, Any]] = []
        opened_tab = None
        try:
            opened_tab = client.new_tab(target_url, active=False)
            opened_tab.show_indicator(f"{SERVICE_NAME} — Checking YouTube session")
            time.sleep(2.5)
            cur_url = str(opened_tab.evaluate("() => window.location.href") or "")
            signed_in = "accounts.google.com/v3/signin" not in cur_url and "ServiceLogin" not in cur_url

            if signed_in and discover_channels:
                info = opened_tab.evaluate(_discover_channels_js()) or {}
                for ch in (info.get("channels") or []):
                    cid = str(ch.get("channel_id") or "").strip()
                    if cid:
                        discovered.append(
                            self.vault.upsert_channel(
                                channel_id=cid,
                                account_id=account_id,
                                title=str(ch.get("title") or cid),
                                handle=str(ch.get("handle") or ""),
                                studio_url=str(ch.get("studio_url") or ""),
                                meta={"source": "twin_bridge_studio"},
                            )
                        )
                # Also check channel_switcher for Brand Accounts
                opened_tab.goto("https://www.youtube.com/channel_switcher")
                time.sleep(2.0)
                sw_info = opened_tab.evaluate(_discover_channels_js()) or {}
                seen_ids = {c["channel_id"] for c in discovered}
                for ch in (sw_info.get("channels") or []):
                    cid = str(ch.get("channel_id") or "").strip()
                    if cid and cid not in seen_ids:
                        seen_ids.add(cid)
                        discovered.append(
                            self.vault.upsert_channel(
                                channel_id=cid,
                                account_id=account_id,
                                title=str(ch.get("title") or cid),
                                handle=str(ch.get("handle") or ""),
                                channel_type="brand_account" if len(seen_ids) > 1 else "personal",
                                studio_url=str(ch.get("studio_url") or ""),
                                meta={"source": "twin_bridge_channel_switcher"},
                            )
                        )
            acc = self.vault.upsert_account(
                account_id=account_id,
                auth_mode="twin_bridge",
                email=email,
                display_name=email or f"{session.get('browser', 'chrome')} ({session.get('profile_directory', 'Default')})",
                browser=str(session.get("browser") or ""),
                profile_directory=str(session.get("profile_directory") or ""),
                status="connected" if signed_in else "needs_login",
            )
            return {
                "status": "connected" if signed_in else "needs_login",
                "transport": "twin_bridge",
                "account": acc,
                "channels_discovered": len(discovered),
                "channels": discovered,
                "current_url": cur_url,
            }
        finally:
            if opened_tab is not None:
                try:
                    opened_tab.clear_indicator()
                    opened_tab.close()
                except Exception:
                    pass

    def sync_surface(
        self,
        *,
        surface: str = "videos",
        channel_id: str = "",
        account_id: str = "",
        limit: int = 25,
        browser_id: str | None = None,
        profile_directory: str | None = None,
        account_hint: str | None = None,
    ) -> dict[str, Any]:
        """Sync live YouTube Studio videos or comments via TWiN's Bridge into `YouTubeVault`."""
        pol = load_policy(self.config_dir)
        pol.assert_surface_allowed(surface)
        ch = self.vault.resolve_channel(channel_id=channel_id or None, account_id=account_id or None)
        cid = ch["channel_id"] if ch else channel_id
        acc_id = account_id or (ch["account_id"] if ch else "")
        acc = self.vault.get_account(acc_id) if acc_id else None
        pdir = profile_directory or (acc.get("profile_directory") if acc else None)
        bid = browser_id or (acc.get("browser") if acc else None)
        hint = account_hint or (acc.get("email") if acc else None)

        if surface == "videos" and cid:
            target_url = f"https://studio.youtube.com/channel/{cid}/videos/upload"
        elif surface == "comments" and cid:
            target_url = f"https://studio.youtube.com/channel/{cid}/comments/inbox"
        elif surface == "analytics" and cid:
            target_url = f"https://studio.youtube.com/channel/{cid}/analytics/tab-overview/period-default"
        else:
            target_url = SURFACE_META.get(surface, SURFACE_META["studio"])["web_url"]

        client, session = self._acquire_client(
            target_url,
            browser_id=bid,
            profile_directory=pdir,
            account_hint=hint,
        )
        effective_acc = acc_id or self._account_id_from_session(session, hint)
        tab = None
        try:
            tab = client.new_tab(target_url, active=False)
            tab.show_indicator(f"{SERVICE_NAME} — Syncing {surface}")
            time.sleep(3.2)
            if surface == "videos":
                raw_items = tab.evaluate(_extract_studio_videos_js(limit)) or []
                saved = []
                for it in raw_items:
                    if not it.get("video_id"):
                        continue
                    saved.append(
                        self.vault.upsert_video(
                            video_id=it["video_id"],
                            channel_id=cid,
                            account_id=effective_acc,
                            title=it.get("title") or it["video_id"],
                            description=it.get("description") or "",
                            privacy_status=it.get("privacy_status") or "public",
                            published_at=it.get("published_at") or "",
                            view_count=int(it.get("view_count") or 0),
                            comment_count=int(it.get("comment_count") or 0),
                            meta={"source": "twin_bridge_studio"},
                        )
                    )
                return {"status": "synced", "surface": surface, "channel_id": cid, "count": len(saved), "items": saved}
            if surface == "comments":
                raw_comments = tab.evaluate(_extract_studio_comments_js(limit)) or []
                saved = []
                for c in raw_comments:
                    synth_id = "ytb_" + hashlib.sha256(
                        f"{cid}|{c.get('video_id')}|{c.get('author_name')}|{c.get('body')}".encode("utf-8")
                    ).hexdigest()[:16]
                    saved.append(
                        self.vault.upsert_comment(
                            comment_id=synth_id,
                            video_id=c.get("video_id") or "",
                            channel_id=cid,
                            account_id=effective_acc,
                            author_name=c.get("author_name") or "",
                            body=c.get("body") or "",
                            published_at=c.get("published_at") or "",
                            meta={"source": "twin_bridge_studio"},
                        )
                    )
                return {"status": "synced", "surface": surface, "channel_id": cid, "count": len(saved), "items": saved}
            # Fallback: capture channel discovery on studio/channels
            info = tab.evaluate(_discover_channels_js()) or {}
            return {"status": "synced", "surface": surface, "channel_id": cid, "page": info}
        finally:
            if tab is not None:
                try:
                    tab.clear_indicator()
                    tab.close()
                except Exception:
                    pass

    def upload_video_studio(
        self,
        *,
        video_path: str,
        title: str,
        description: str = "",
        channel_id: str = "",
        account_id: str = "",
        thumbnail_path: str = "",
        auto_compress_thumbnail: bool = True,
        playlist_title: str = "",
        privacy_status: str = "private",
        publish_at: str = "",
        made_for_kids: bool = False,
        verify_oembed: bool = True,
        browser_id: str | None = None,
        profile_directory: str | None = None,
        account_hint: str | None = None,
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict[str, Any]:
        """Dry-run-gated YouTube Studio upload via TWiN's Bridge MV3 with active-tab playlist & oEmbed guard."""
        pol = load_policy(self.config_dir)
        ch = self.vault.resolve_channel(channel_id=channel_id or None, account_id=account_id or None, for_write=not dry_run)
        cid = ch["channel_id"] if ch else channel_id
        acc_id = account_id or (ch["account_id"] if ch else "")
        pol.assert_mutation_allowed(
            "upload_video_studio",
            surface="uploads",
            dry_run=dry_run,
            confirm=confirm,
            account_id=acc_id,
            channel_id=cid,
        )
        check = validate_video_package(
            video_path=video_path,
            title=title,
            description=description,
            thumbnail_path=thumbnail_path,
            privacy_status=privacy_status,
            publish_at=publish_at,
        )
        if not check["valid"]:
            return {"status": "validation_failed", "dry_run": dry_run, "validation": check}

        if dry_run:
            return {
                "status": "dry_run_preview",
                "transport": "twin_bridge_studio",
                "account_id": acc_id,
                "channel_id": cid,
                "channel_title": ch["title"] if ch else "",
                "studio_upload_url": (
                    f"https://studio.youtube.com/channel/{cid}/videos/upload?d=ud"
                    if cid
                    else "https://studio.youtube.com/?d=ud"
                ),
                "title": title,
                "privacy_status": privacy_status,
                "publish_at": publish_at,
                "made_for_kids": bool(made_for_kids),
                "playlist_title": playlist_title,
                "thumbnail_path": thumbnail_path,
                "validation": check,
                "next_step": "Pass dry_run=False, confirm=True after reviewing all fields to start the Studio upload.",
            }

        final_thumb = thumbnail_path
        if thumbnail_path and auto_compress_thumbnail and check.get("thumbnail_needs_compress"):
            final_thumb = prepare_thumbnail(thumbnail_path)["path"]

        acc = self.vault.get_account(acc_id) if acc_id else None
        pdir = profile_directory or (acc.get("profile_directory") if acc else None)
        bid = browser_id or (acc.get("browser") if acc else None)
        hint = account_hint or (acc.get("email") if acc else None)
        upload_url = (
            f"https://studio.youtube.com/channel/{cid}/videos/upload?d=ud"
            if cid
            else "https://studio.youtube.com/?d=ud"
        )
        client, _session = self._acquire_client(
            upload_url,
            browser_id=bid,
            profile_directory=pdir,
            account_hint=hint,
        )
        tab = None
        try:
            # Active tab is required for YouTube Studio Polymer `tp-yt-iron-list` playlist dropdowns!
            tab = client.new_tab(upload_url, active=True)
            tab.show_indicator(f"{SERVICE_NAME} — Uploading to YouTube Studio")
            time.sleep(3.0)
            vpath = str(Path(video_path).expanduser().resolve())
            tab.set_input_files('input[type="file"][name="Filedata"], input[type="file"]', vpath)
            time.sleep(4.0)

            # Set Title & Description via Studio contenteditable boxes
            tab.evaluate(
                """([title, desc]) => {
                  const boxes = document.querySelectorAll('#textbox[contenteditable="true"]');
                  if (boxes[0]) {
                    boxes[0].focus();
                    document.execCommand('selectAll', false, null);
                    document.execCommand('insertText', false, title);
                  }
                  if (boxes[1] && desc) {
                    boxes[1].focus();
                    document.execCommand('selectAll', false, null);
                    document.execCommand('insertText', false, desc);
                  }
                }""",
                [title.strip(), description],
            )
            if final_thumb:
                try:
                    tab.set_input_files('#file-loader[type="file"], input[accept*="image"]', str(Path(final_thumb).resolve()))
                    time.sleep(1.5)
                except Exception:
                    pass

            # Audience: Not made for kids / Made for kids
            kids_selector = (
                'tp-yt-paper-radio-button[name="VIDEO_MADE_FOR_KIDS_MFK"]'
                if made_for_kids
                else 'tp-yt-paper-radio-button[name="VIDEO_MADE_FOR_KIDS_NOT_MFK"]'
            )
            tab.evaluate(f"() => {{ const el = document.querySelector('{kids_selector}'); if (el) el.click(); }}")

            # Optional Playlist selection (tab kept active for Polymer iron-list rendering)
            if playlist_title:
                tab.evaluate(
                    """(plTitle) => {
                      const trigger = document.querySelector('ytcp-video-metadata-playlists .dropdown-trigger, ytcp-text-dropdown-trigger');
                      if (trigger) trigger.click();
                    }""",
                    playlist_title,
                )
                time.sleep(1.2)
                tab.evaluate(
                    """(plTitle) => {
                      const items = Array.from(document.querySelectorAll('ytcp-playlist-dialog ytcp-checkbox-group li, tp-yt-iron-list ytcp-ve'));
                      const match = items.find(i => (i.innerText || '').trim().toLowerCase() === plTitle.trim().toLowerCase());
                      if (match) {
                        const cb = match.querySelector('ytcp-checkbox-lit, #checkbox');
                        if (cb) cb.click();
                      }
                      const done = document.querySelector('ytcp-playlist-dialog .done-button');
                      if (done) done.click();
                    }""",
                    playlist_title,
                )

            # Advance through Next -> Next -> Next to Visibility step
            for _ in range(3):
                tab.evaluate("() => { const b = document.querySelector('#next-button'); if (b) b.click(); }")
                time.sleep(1.0)

            vis_map = {"private": "PRIVATE", "unlisted": "UNLISTED", "public": "PUBLIC"}
            vis_name = vis_map.get(privacy_status.lower(), "PRIVATE")
            tab.evaluate(
                f"() => {{ const r = document.querySelector('tp-yt-paper-radio-button[name=\"{vis_name}\"]'); if (r) r.click(); }}"
            )
            time.sleep(0.8)

            # Capture the generated video link before clicking Done/Publish
            vid_href = str(
                tab.evaluate(
                    "() => { const a = document.querySelector('a.style-scope.ytcp-video-info, a[href*=\"youtu.be/\"]'); return a ? a.href : ''; }"
                )
                or ""
            )
            video_id = extract_video_id(vid_href) if vid_href else ""

            tab.evaluate("() => { const b = document.querySelector('#done-button'); if (b && !b.disabled) b.click(); }")
            time.sleep(3.5)

            oe_res = verify_video_oembed(video_id) if (video_id and verify_oembed and privacy_status == "public") else None
            vaulted = (
                self.vault.upsert_video(
                    video_id=video_id,
                    channel_id=cid,
                    account_id=acc_id,
                    title=title,
                    description=description,
                    privacy_status=privacy_status,
                    publish_at=publish_at,
                    published_at=dt.datetime.now(dt.timezone.utc).isoformat(),
                    made_for_kids=made_for_kids,
                    chapters=parse_chapters(description),
                    oembed_verified=bool(oe_res and oe_res.get("verified")) if oe_res else None,
                    oembed_checked_at=oe_res.get("checked_at", "") if oe_res else "",
                    meta={"source": "twin_bridge_studio_upload"},
                )
                if video_id
                else None
            )
            return {
                "status": "uploaded_studio",
                "transport": "twin_bridge_studio",
                "video_id": video_id,
                "video_url": f"https://youtu.be/{video_id}" if video_id else vid_href,
                "video": vaulted,
                "oembed": oe_res,
            }
        finally:
            if tab is not None:
                try:
                    tab.clear_indicator()
                except Exception:
                    pass
