"""Pure-Python SRT/VTT Subtitle Engine, Chapter Builder & Multilingual Translation Pack Validator.

Zero external dependencies:
  - Deterministic `.srt` and `.vtt` parser, formatter, converter, and script-to-SRT cue builder
  - Supports all 10 canonical TWiN languages:
      en, es, zh-Hans, hi, ar, pt, fr, ja, ko, de
  - Preserves canonical brand terms verbatim (`Augmented Intelligence`, `Captain JZ`, `Roshi`,
    `TWiN`, `KEMPO-100`, `Redress`, `Sentinel`, `PreCrisis`, `BOSS Libraries`)
  - Enforces YouTube length constraints (<= 100-char title, <= 5000-char description,
    `0:00` first chapter timestamp) and strict zero-em-dash & zero-PII hygiene
"""

from __future__ import annotations

import datetime as dt
import json
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .media import MAX_DESCRIPTION_CHARS, MAX_TITLE_CHARS, parse_chapters

TWIN_SUPPORTED_LANGUAGES: tuple[str, ...] = (
    "en",
    "es",
    "zh-Hans",
    "hi",
    "ar",
    "pt",
    "fr",
    "ja",
    "ko",
    "de",
)

LANGUAGE_META: dict[str, dict[str, Any]] = {
    "en": {"name": "English", "native_name": "English", "rtl": False},
    "es": {"name": "Spanish", "native_name": "Español", "rtl": False},
    "zh-Hans": {"name": "Chinese (Simplified)", "native_name": "简体中文", "rtl": False},
    "hi": {"name": "Hindi", "native_name": "हिन्दी", "rtl": False},
    "ar": {"name": "Arabic", "native_name": "العربية", "rtl": True},
    "pt": {"name": "Portuguese", "native_name": "Português", "rtl": False},
    "fr": {"name": "French", "native_name": "Français", "rtl": False},
    "ja": {"name": "Japanese", "native_name": "日本語", "rtl": False},
    "ko": {"name": "Korean", "native_name": "한국어", "rtl": False},
    "de": {"name": "German", "native_name": "Deutsch", "rtl": False},
}

CANONICAL_BRAND_TERMS: tuple[str, ...] = (
    "Augmented Intelligence",
    "Captain JZ",
    "Roshi",
    "TWiN",
    "KEMPO-100",
    "Redress",
    "Sentinel",
    "PreCrisis",
    "BOSS Libraries",
)

_TS_RE = re.compile(
    r"^\s*(?:(\d{1,3}):)?(\d{1,2}):(\d{2})(?:[.,](\d{1,3}))?\s*$"
)
_ARROW_RE = re.compile(
    r"^\s*((?:\d{1,3}:)?\d{1,2}:\d{2}(?:[.,]\d{1,3})?)\s*-->\s*((?:\d{1,3}:)?\d{1,2}:\d{2}(?:[.,]\d{1,3})?)(?:\s+.*)?$"
)
_CHAPTER_HEADING_RE = re.compile(
    r"^\s*#{1,3}\s+(.+?)(?:\s*\(\s*~?\s*((?:\d{1,2}:)?\d{1,2}:\d{2})\s*\))?\s*$"
)

_PII_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("email_address", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    ("ssn", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
    ("google_oauth_token", re.compile(r"\bya29\.[A-Za-z0-9._\-]{20,}\b")),
    ("google_refresh_token", re.compile(r"\b1//[A-Za-z0-9._\-]{20,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}\b")),
    ("google_client_secret", re.compile(r"\bGOCSPX-[A-Za-z0-9_\-]{18,}\b")),
    ("google_cookie", re.compile(r"(?i)\b(?:__Secure-[13]P)?SAPISID=[^;\s]+")),
    ("us_phone", re.compile(r"(?<!\d)(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}(?!\d)")),
)


def normalize_language_code(lang: str) -> str:
    """Normalize common YouTube locale aliases to canonical TWiN language codes when applicable."""
    raw = str(lang or "").strip().replace("_", "-")
    if not raw:
        return ""
    low = raw.lower()
    if low in ("zh", "zh-cn", "zh-hans", "zh-sg"):
        return "zh-Hans"
    for code in TWIN_SUPPORTED_LANGUAGES:
        if code.lower() == low:
            return code
    base = low.split("-", 1)[0]
    for code in TWIN_SUPPORTED_LANGUAGES:
        if code.lower() == base:
            return code
    return raw


def parse_timestamp_ms(ts: str) -> int:
    """Parse an SRT/VTT/chapter timestamp string into integer milliseconds."""
    m = _TS_RE.match(str(ts or "").strip())
    if not m:
        raise ValueError(f"Invalid subtitle timestamp: {ts!r}")
    g1, g2, g3, ms_raw = m.groups()
    if g1 is not None:
        hours, mins, secs = int(g1), int(g2), int(g3)
    else:
        hours, mins, secs = 0, int(g2), int(g3)
    ms_str = (ms_raw or "0").ljust(3, "0")[:3]
    return ((hours * 3600) + (mins * 60) + secs) * 1000 + int(ms_str)


def format_srt_timestamp(ms: int) -> str:
    """Format milliseconds as `HH:MM:SS,mmm`."""
    total = max(0, int(ms))
    hours, rem = divmod(total, 3_600_000)
    mins, rem = divmod(rem, 60_000)
    secs, millis = divmod(rem, 1000)
    return f"{hours:02d}:{mins:02d}:{secs:02d},{millis:03d}"


def format_vtt_timestamp(ms: int) -> str:
    """Format milliseconds as `HH:MM:SS.mmm`."""
    total = max(0, int(ms))
    hours, rem = divmod(total, 3_600_000)
    mins, rem = divmod(rem, 60_000)
    secs, millis = divmod(rem, 1000)
    return f"{hours:02d}:{mins:02d}:{secs:02d}.{millis:03d}"


def format_chapter_timestamp(seconds: int) -> str:
    """Format non-negative integer seconds as YouTube chapter timestamp (`0:00` or `1:02:03`)."""
    sec = max(0, int(seconds))
    hours, rem = divmod(sec, 3600)
    mins, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{mins:02d}:{secs:02d}"
    return f"{mins}:{secs:02d}"


def parse_srt(content: str) -> list[dict[str, Any]]:
    """Parse `.srt` subtitle content into normalized cue dicts (`index`, `start_ms`, `end_ms`, `text`)."""
    clean = str(content or "").lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n{2,}", clean.strip())
    cues: list[dict[str, Any]] = []
    for block in blocks:
        lines = [ln for ln in block.split("\n") if ln.strip() != ""]
        if not lines:
            continue
        arrow_idx = -1
        for i, ln in enumerate(lines[:2]):
            if "-->" in ln:
                arrow_idx = i
                break
        if arrow_idx < 0:
            continue
        m = _ARROW_RE.match(lines[arrow_idx])
        if not m:
            continue
        start_ms = parse_timestamp_ms(m.group(1))
        end_ms = max(start_ms + 1, parse_timestamp_ms(m.group(2)))
        text = "\n".join(lines[arrow_idx + 1 :]).strip()
        if not text:
            continue
        cues.append(
            {
                "index": len(cues) + 1,
                "start_ms": start_ms,
                "end_ms": end_ms,
                "text": text,
            }
        )
    return cues


def parse_vtt(content: str) -> list[dict[str, Any]]:
    """Parse WebVTT (`.vtt`) subtitle content into normalized cue dicts."""
    clean = str(content or "").lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    lines = clean.split("\n")
    if lines and lines[0].strip().upper().startswith("WEBVTT"):
        lines = lines[1:]
    body = "\n".join(lines).strip()
    blocks = re.split(r"\n{2,}", body)
    cues: list[dict[str, Any]] = []
    for block in blocks:
        blines = [ln for ln in block.split("\n") if ln.strip() != ""]
        if not blines:
            continue
        head = blines[0].strip().upper()
        if head.startswith(("NOTE", "STYLE", "REGION")):
            continue
        arrow_idx = -1
        for i, ln in enumerate(blines[:2]):
            if "-->" in ln:
                arrow_idx = i
                break
        if arrow_idx < 0:
            continue
        m = _ARROW_RE.match(blines[arrow_idx])
        if not m:
            continue
        start_ms = parse_timestamp_ms(m.group(1))
        end_ms = max(start_ms + 1, parse_timestamp_ms(m.group(2)))
        text = "\n".join(blines[arrow_idx + 1 :]).strip()
        if not text:
            continue
        cues.append(
            {
                "index": len(cues) + 1,
                "start_ms": start_ms,
                "end_ms": end_ms,
                "text": text,
            }
        )
    return cues


def parse_subtitles(content: str, fmt: str = "auto") -> list[dict[str, Any]]:
    """Parse `.srt` or `.vtt` subtitle content into normalized cues."""
    clean = str(content or "").lstrip("\ufeff")
    chosen = str(fmt or "auto").strip().lower()
    if chosen == "vtt" or (chosen == "auto" and clean.lstrip().upper().startswith("WEBVTT")):
        return parse_vtt(clean)
    return parse_srt(clean)


def format_srt(cues: list[dict[str, Any]]) -> str:
    """Serialize normalized subtitle cues to standard UTF-8 `.srt` format."""
    blocks: list[str] = []
    for i, cue in enumerate(cues, start=1):
        start_ms = int(cue["start_ms"])
        end_ms = max(start_ms + 250, int(cue["end_ms"]))
        text = str(cue.get("text") or "").strip()
        if not text:
            continue
        blocks.append(f"{i}\n{format_srt_timestamp(start_ms)} --> {format_srt_timestamp(end_ms)}\n{text}")
    return ("\n\n".join(blocks) + "\n") if blocks else ""


def format_vtt(cues: list[dict[str, Any]]) -> str:
    """Serialize normalized subtitle cues to standard UTF-8 WebVTT (`.vtt`) format."""
    blocks: list[str] = ["WEBVTT"]
    for cue in cues:
        start_ms = int(cue["start_ms"])
        end_ms = max(start_ms + 250, int(cue["end_ms"]))
        text = str(cue.get("text") or "").strip()
        if not text:
            continue
        blocks.append(f"{format_vtt_timestamp(start_ms)} --> {format_vtt_timestamp(end_ms)}\n{text}")
    return ("\n\n".join(blocks) + "\n") if len(blocks) > 1 else "WEBVTT\n"


def convert_subtitles(content: str, *, source_format: str = "auto", target_format: str = "srt") -> str:
    """Convert subtitle content cleanly between `.srt` and `.vtt`."""
    cues = parse_subtitles(content, fmt=source_format)
    tgt = str(target_format or "srt").strip().lower()
    if tgt == "vtt":
        return format_vtt(cues)
    return format_srt(cues)


def cues_to_plain_text(cues: list[dict[str, Any]]) -> str:
    """Flatten subtitle cues into searchable plain transcript text."""
    return " ".join(
        " ".join(str(c.get("text") or "").split())
        for c in cues
        if str(c.get("text") or "").strip()
    ).strip()


def _wrap_cue_chunks(text: str, *, max_cue_chars: int = 84, max_lines: int = 2) -> list[str]:
    """Split narration text cleanly at sentence/clause/word boundaries into <= 2-line subtitle chunks."""
    clean = " ".join(str(text or "").split())
    if not clean:
        return []
    line_limit = max(24, max_cue_chars // max(1, max_lines))
    # Split long paragraphs by sentence punctuation first (Latin, CJK, Hindi danda)
    sentences = [s.strip() for s in re.split(r"(?<=[.!?。！？।])\s+", clean) if s.strip()]
    if not sentences:
        sentences = [clean]

    chunks: list[str] = []
    for sent in sentences:
        if len(sent) <= max_cue_chars:
            chunks.append(_wrap_two_lines(sent, line_limit, max_lines))
            continue
        words = sent.split(" ")
        if len(words) == 1 and len(sent) > max_cue_chars:
            # CJK / unspaced script: slice by characters
            for idx in range(0, len(sent), max_cue_chars):
                seg = sent[idx : idx + max_cue_chars].strip()
                if seg:
                    chunks.append(_wrap_two_lines(seg, line_limit, max_lines))
            continue
        buf: list[str] = []
        buf_len = 0
        for w in words:
            add = len(w) + (1 if buf else 0)
            if buf and buf_len + add > max_cue_chars:
                chunks.append(_wrap_two_lines(" ".join(buf), line_limit, max_lines))
                buf = [w]
                buf_len = len(w)
            else:
                buf.append(w)
                buf_len += add
        if buf:
            chunks.append(_wrap_two_lines(" ".join(buf), line_limit, max_lines))
    return chunks


def _wrap_two_lines(text: str, line_limit: int, max_lines: int) -> str:
    if max_lines <= 1 or len(text) <= line_limit:
        return text
    if " " not in text:
        mid = len(text) // 2
        return f"{text[:mid].strip()}\n{text[mid:].strip()}"
    words = text.split(" ")
    best_idx = len(words) // 2
    half = len(text) / 2.0
    running = 0
    best_diff = 10**9
    for idx in range(1, len(words)):
        running += len(words[idx - 1]) + (1 if idx > 1 else 0)
        diff = abs(running - half)
        if diff < best_diff:
            best_diff = diff
            best_idx = idx
    top = " ".join(words[:best_idx]).strip()
    bot = " ".join(words[best_idx:]).strip()
    return f"{top}\n{bot}" if bot else top


def _estimate_duration_ms(text: str, *, words_per_minute: float = 145.0) -> int:
    clean = " ".join(str(text or "").split())
    if not clean:
        return 1500
    words = clean.split(" ")
    # Handle CJK/Japanese/Korean scripts that don't separate every word with ASCII spaces
    if len(words) <= 3 and len(clean) > 20:
        chars_per_sec = max(4.0, (words_per_minute / 60.0) * 3.0)
        return max(1800, int(round((len(clean) / chars_per_sec) * 1000.0)))
    wpm = max(80.0, float(words_per_minute))
    return max(1800, int(round((len(words) / (wpm / 60.0)) * 1000.0)))


def _split_script_markdown(script_text: str) -> list[dict[str, Any]]:
    lines = str(script_text or "").replace("\r\n", "\n").split("\n")
    sections: list[dict[str, Any]] = []
    cur_title = ""
    cur_start_ms: int | None = None
    cur_lines: list[str] = []

    def _flush() -> None:
        nonlocal cur_title, cur_start_ms, cur_lines
        body = " ".join(ln.strip() for ln in cur_lines if ln.strip() and not ln.strip().startswith("*Generated")).strip()
        if body:
            sec: dict[str, Any] = {"title": cur_title or f"Section {len(sections) + 1}", "text": body}
            if cur_start_ms is not None:
                sec["start_ms"] = cur_start_ms
            sections.append(sec)
        cur_lines = []

    for ln in lines:
        m = _CHAPTER_HEADING_RE.match(ln)
        if m:
            _flush()
            cur_title = m.group(1).strip()
            ts = m.group(2)
            cur_start_ms = parse_timestamp_ms(ts) if ts else None
            continue
        if ln.lstrip().startswith("# "):
            continue
        cur_lines.append(ln)
    _flush()
    if not sections and str(script_text or "").strip():
        sections.append({"title": "Narration", "text": str(script_text).strip()})
    return sections


def build_cues_from_script(
    script_or_sections: str | list[dict[str, Any]],
    *,
    start_sec: float = 0.0,
    words_per_minute: float = 145.0,
    max_cue_chars: int = 84,
    max_cue_lines: int = 2,
) -> list[dict[str, Any]]:
    """Build deterministic timed subtitle cues from chapter/section dicts or a Markdown/plain script."""
    if isinstance(script_or_sections, str):
        sections = _split_script_markdown(script_or_sections)
    else:
        sections = list(script_or_sections or [])

    cues: list[dict[str, Any]] = []
    cursor_ms = max(0, int(round(start_sec * 1000.0)))

    for idx, sec in enumerate(sections):
        text = str(sec.get("text") or sec.get("body") or sec.get("narration") or "").strip()
        if not text:
            continue
        if sec.get("start_ms") is not None:
            sec_start_ms = max(cursor_ms, int(sec["start_ms"]))
        elif sec.get("start_sec") is not None:
            sec_start_ms = max(cursor_ms, int(round(float(sec["start_sec"]) * 1000.0)))
        else:
            sec_start_ms = cursor_ms

        if sec.get("end_ms") is not None:
            sec_end_ms = max(sec_start_ms + 1000, int(sec["end_ms"]))
        elif sec.get("duration_ms") is not None:
            sec_end_ms = max(sec_start_ms + 1000, sec_start_ms + int(sec["duration_ms"]))
        elif sec.get("duration_sec") is not None:
            sec_end_ms = max(sec_start_ms + 1000, sec_start_ms + int(round(float(sec["duration_sec"]) * 1000.0)))
        elif idx + 1 < len(sections) and (
            sections[idx + 1].get("start_ms") is not None or sections[idx + 1].get("start_sec") is not None
        ):
            nxt = sections[idx + 1]
            nxt_ms = (
                int(nxt["start_ms"])
                if nxt.get("start_ms") is not None
                else int(round(float(nxt["start_sec"]) * 1000.0))
            )
            sec_end_ms = max(sec_start_ms + 1500, nxt_ms)
        else:
            sec_end_ms = sec_start_ms + _estimate_duration_ms(text, words_per_minute=words_per_minute)

        chunks = _wrap_cue_chunks(text, max_cue_chars=max_cue_chars, max_lines=max_cue_lines)
        if not chunks:
            continue
        weights = [max(1, len(c.replace("\n", ""))) for c in chunks]
        total_w = float(sum(weights))
        total_dur = max(len(chunks) * 700, sec_end_ms - sec_start_ms)

        pos = sec_start_ms
        for c_idx, (chunk_txt, w) in enumerate(zip(chunks, weights)):
            if c_idx == len(chunks) - 1:
                end = sec_start_ms + total_dur
            else:
                slice_ms = max(700, int(round(total_dur * (w / total_w))))
                end = min(sec_start_ms + total_dur, pos + slice_ms)
            cues.append(
                {
                    "index": len(cues) + 1,
                    "start_ms": pos,
                    "end_ms": max(pos + 500, end),
                    "text": chunk_txt,
                }
            )
            pos = max(pos + 500, end)
        cursor_ms = max(cursor_ms, pos)

    return cues


def format_chapters_block(chapters: list[dict[str, Any]]) -> str:
    """Format chapter entries (`start_sec` / `timestamp` + `title`) cleanly for a YouTube description."""
    lines: list[str] = []
    for ch in chapters:
        title = str(ch.get("title") or "").replace("\u2014", "-").strip()
        if not title:
            continue
        if ch.get("timestamp"):
            ts = str(ch["timestamp"]).strip()
        else:
            ts = format_chapter_timestamp(int(ch.get("start_sec") or ch.get("seconds") or 0))
        lines.append(f"{ts} {title}")
    return "\n".join(lines)


def build_localized_description(
    base_description: str,
    *,
    chapters: list[dict[str, Any]] | None = None,
    chapters_heading: str = "Chapters:",
) -> str:
    """Combine localized description text with a clean `0:00` chapters block within YouTube's 5000-char limit."""
    desc = str(base_description or "").strip()
    if chapters:
        ch_block = format_chapters_block(chapters)
        if ch_block:
            if desc:
                desc = f"{desc}\n\n{chapters_heading}\n{ch_block}"
            else:
                desc = f"{chapters_heading}\n{ch_block}"
    if len(desc) > MAX_DESCRIPTION_CHARS:
        desc = desc[: MAX_DESCRIPTION_CHARS - 3].rstrip() + "..."
    return desc


def validate_translation_text(
    text: str,
    *,
    check_em_dash: bool = True,
    check_pii: bool = True,
    required_brands: Iterable[str] = (),
) -> dict[str, Any]:
    """Validate translated text for zero em dashes, zero PII, and preserved canonical brand terms."""
    val = str(text or "")
    errors: list[str] = []
    if check_em_dash and "\u2014" in val:
        errors.append("Contains forbidden em dash (U+2014).")
    if check_pii:
        for label, pat in _PII_PATTERNS:
            if pat.search(val):
                errors.append(f"Detected potential PII or secret ({label}).")
    missing_brands = [b for b in required_brands if b and b not in val]
    if missing_brands:
        errors.append(f"Missing canonical brand term(s): {', '.join(missing_brands)}")
    return {"valid": not errors, "errors": errors, "missing_brands": missing_brands}


def validate_multilingual_pack(
    *,
    localizations: dict[str, dict[str, Any]] | None = None,
    captions: dict[str, Any] | None = None,
    required_languages: Iterable[str] = TWIN_SUPPORTED_LANGUAGES,
    required_brands: Iterable[str] = (),
    check_em_dash: bool = True,
    check_pii: bool = True,
) -> dict[str, Any]:
    """Validate a complete multilingual YouTube localization + SRT/VTT caption pack."""
    locs = localizations or {}
    caps = captions or {}
    req_langs = [normalize_language_code(l) for l in required_languages if l]
    req_brands = [str(b) for b in required_brands if b]

    errors: list[str] = []
    warnings: list[str] = []
    per_locale: dict[str, dict[str, Any]] = {}

    norm_locs = {normalize_language_code(k): v for k, v in locs.items() if str(k).strip()}
    norm_caps = {normalize_language_code(k): v for k, v in caps.items() if str(k).strip()}

    all_langs = list(dict.fromkeys([*req_langs, *norm_locs.keys(), *norm_caps.keys()]))
    missing_loc_langs: list[str] = []
    missing_cap_langs: list[str] = []

    for lang in all_langs:
        loc_entry = norm_locs.get(lang)
        cap_entry = norm_caps.get(lang)
        loc_issues: list[str] = []
        cap_issues: list[str] = []

        if lang in req_langs and not isinstance(loc_entry, dict):
            missing_loc_langs.append(lang)
        if lang in req_langs and cap_entry is None:
            missing_cap_langs.append(lang)

        title = ""
        description = ""
        if isinstance(loc_entry, dict):
            title = str(loc_entry.get("title") or "").strip()
            description = str(loc_entry.get("description") or "").strip()
            if not title:
                loc_issues.append("Missing localized title.")
            elif len(title) > MAX_TITLE_CHARS:
                loc_issues.append(f"Localized title exceeds {MAX_TITLE_CHARS} chars ({len(title)}).")
            if not description:
                loc_issues.append("Missing localized description.")
            elif len(description) > MAX_DESCRIPTION_CHARS:
                loc_issues.append(f"Localized description exceeds {MAX_DESCRIPTION_CHARS} chars ({len(description)}).")
            if check_em_dash and ("\u2014" in title or "\u2014" in description):
                loc_issues.append("Localized metadata contains forbidden em dash (U+2014).")
            if check_pii:
                for label, pat in _PII_PATTERNS:
                    if pat.search(title) or pat.search(description):
                        loc_issues.append(f"Localized metadata contains potential PII/secret ({label}).")
            if req_brands:
                combined_meta = f"{title}\n{description}"
                miss_b = [b for b in req_brands if b not in combined_meta]
                if miss_b:
                    loc_issues.append(f"Localized metadata missing canonical brand(s): {', '.join(miss_b)}")
            chapters = parse_chapters(description)
            if chapters and chapters[0]["seconds"] != 0:
                loc_issues.append("Localized chapters must begin at 0:00.")

        cue_count = 0
        if cap_entry is not None:
            cap_text = ""
            if isinstance(cap_entry, str):
                cap_text = cap_entry
            elif isinstance(cap_entry, dict):
                cap_text = str(cap_entry.get("srt") or cap_entry.get("vtt") or cap_entry.get("content") or "")
                if not cap_text and isinstance(cap_entry.get("cues"), list):
                    cap_text = format_srt(cap_entry["cues"])
            cues = parse_subtitles(cap_text)
            cue_count = len(cues)
            if cue_count == 0:
                cap_issues.append("Caption track parsed 0 valid subtitle cues.")
            plain = cues_to_plain_text(cues)
            if check_em_dash and "\u2014" in plain:
                cap_issues.append("Caption cues contain forbidden em dash (U+2014).")
            if check_pii:
                for label, pat in _PII_PATTERNS:
                    if pat.search(plain):
                        cap_issues.append(f"Caption cues contain potential PII/secret ({label}).")

        for msg in loc_issues:
            errors.append(f"[{lang}] {msg}")
        for msg in cap_issues:
            errors.append(f"[{lang}] {msg}")

        per_locale[lang] = {
            "has_localization": isinstance(loc_entry, dict),
            "has_captions": cap_entry is not None,
            "title_chars": len(title),
            "description_chars": len(description),
            "cue_count": cue_count,
            "issues": [*loc_issues, *cap_issues],
        }

    if missing_loc_langs:
        warnings.append(f"Missing metadata localizations for: {', '.join(missing_loc_langs)}")
    if missing_cap_langs:
        warnings.append(f"Missing caption tracks for: {', '.join(missing_cap_langs)}")

    return {
        "valid": not errors,
        "complete_10_locales": not errors and not missing_loc_langs and not missing_cap_langs,
        "errors": errors,
        "warnings": warnings,
        "missing_localization_languages": missing_loc_langs,
        "missing_caption_languages": missing_cap_langs,
        "per_locale": per_locale,
    }


def prepare_multilingual_video_package(
    *,
    video_id: str = "",
    localizations: dict[str, dict[str, Any]] | None = None,
    captions: dict[str, Any] | None = None,
    script_sections: list[dict[str, Any]] | None = None,
    script_text: str = "",
    default_language: str = "en",
    required_brands: Iterable[str] = (),
    output_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Build, normalize, and validate a complete YouTube multilingual localization + `.srt`/`.vtt` pack.

    Supports both pre-translated per-language inputs AND automatic cue timing from `script_sections`
    or `script_text` for the default language (or per-language cue lists).
    """
    norm_default = normalize_language_code(default_language or "en") or "en"
    norm_locs: dict[str, dict[str, Any]] = {}
    for raw_lang, entry in (localizations or {}).items():
        if not isinstance(entry, dict):
            continue
        lang = normalize_language_code(raw_lang)
        if not lang:
            continue
        title = str(entry.get("title") or "").strip()
        chapters = entry.get("chapters") if isinstance(entry.get("chapters"), list) else None
        desc = build_localized_description(
            str(entry.get("description") or ""),
            chapters=chapters,
            chapters_heading=str(entry.get("chapters_heading") or "Chapters:"),
        )
        norm_locs[lang] = {
            "title": title,
            "description": desc,
            "chapters": chapters if chapters is not None else parse_chapters(desc),
        }

    norm_caps: dict[str, dict[str, Any]] = {}
    for raw_lang, raw_cap in (captions or {}).items():
        lang = normalize_language_code(raw_lang)
        if not lang:
            continue
        cues: list[dict[str, Any]] = []
        track_name = LANGUAGE_META.get(lang, {}).get("native_name") or lang
        if isinstance(raw_cap, str):
            cues = parse_subtitles(raw_cap)
        elif isinstance(raw_cap, list):
            cues = build_cues_from_script(raw_cap)
        elif isinstance(raw_cap, dict):
            track_name = str(raw_cap.get("name") or track_name)
            if isinstance(raw_cap.get("cues"), list):
                cues = raw_cap["cues"]
            elif isinstance(raw_cap.get("sections"), list):
                cues = build_cues_from_script(raw_cap["sections"])
            elif raw_cap.get("srt"):
                cues = parse_srt(str(raw_cap["srt"]))
            elif raw_cap.get("vtt"):
                cues = parse_vtt(str(raw_cap["vtt"]))
            elif raw_cap.get("content"):
                cues = parse_subtitles(str(raw_cap["content"]))
            elif raw_cap.get("script_text"):
                cues = build_cues_from_script(str(raw_cap["script_text"]))
        if cues:
            srt_txt = format_srt(cues)
            vtt_txt = format_vtt(cues)
            norm_caps[lang] = {
                "language": lang,
                "name": track_name,
                "cue_count": len(cues),
                "cues": cues,
                "srt": srt_txt,
                "vtt": vtt_txt,
                "transcript_text": cues_to_plain_text(cues),
            }

    if (script_sections or script_text.strip()) and norm_default not in norm_caps:
        source_cues = build_cues_from_script(script_sections if script_sections else script_text)
        if source_cues:
            norm_caps[norm_default] = {
                "language": norm_default,
                "name": LANGUAGE_META.get(norm_default, {}).get("native_name") or norm_default,
                "cue_count": len(source_cues),
                "cues": source_cues,
                "srt": format_srt(source_cues),
                "vtt": format_vtt(source_cues),
                "transcript_text": cues_to_plain_text(source_cues),
            }

    validation = validate_multilingual_pack(
        localizations=norm_locs,
        captions=norm_caps,
        required_brands=required_brands,
    )

    written_files: list[str] = []
    if output_dir:
        out_root = Path(output_dir).expanduser().resolve()
        cap_dir = out_root / "captions"
        cap_dir.mkdir(parents=True, exist_ok=True)
        loc_payload = {
            "video_id": video_id,
            "default_language": norm_default,
            "supported_languages": list(TWIN_SUPPORTED_LANGUAGES),
            "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "localizations": {
                lang: {"title": v["title"], "description": v["description"]}
                for lang, v in norm_locs.items()
            },
        }
        loc_path = out_root / "localizations.json"
        loc_path.write_text(json.dumps(loc_payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        written_files.append(str(loc_path))
        for lang, cinfo in norm_caps.items():
            srt_p = cap_dir / f"{lang}.srt"
            vtt_p = cap_dir / f"{lang}.vtt"
            srt_p.write_text(cinfo["srt"], encoding="utf-8")
            vtt_p.write_text(cinfo["vtt"], encoding="utf-8")
            written_files.extend([str(srt_p), str(vtt_p)])
        manifest_path = out_root / "manifest.json"
        manifest_path.write_text(
            json.dumps(
                {
                    "video_id": video_id,
                    "default_language": norm_default,
                    "localization_languages": list(norm_locs.keys()),
                    "caption_languages": list(norm_caps.keys()),
                    "validation": validation,
                },
                indent=2,
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        written_files.append(str(manifest_path))

    return {
        "status": "valid" if validation["valid"] else "validation_failed",
        "video_id": video_id,
        "default_language": norm_default,
        "supported_languages": list(TWIN_SUPPORTED_LANGUAGES),
        "localizations": norm_locs,
        "captions": norm_caps,
        "validation": validation,
        "written_files": written_files,
    }
