"""Helpers for keyword- and command-triggered forced TTS replies."""

from __future__ import annotations

import time
from typing import Any

from astrbot.core import logger
from astrbot.core.platform.astr_message_event import AstrMessageEvent

TTS_FORCE_TRIGGER_EXTRA_KEY = "_tts_force_trigger"
TTS_KEYWORD_CHECKED_EXTRA_KEY = "_tts_keyword_checked"
TTS_COMMAND_PREFIX_EXTRA_KEY = "_tts_consumed_command_prefix"
_TTS_FORCE_TRIGGER_SOURCES = frozenset({"command", "keyword"})

TTS_FORCE_TRIGGER_SYSTEM_REMINDER = (
    "<system_reminder>"
    "Your reply to this message will be automatically converted to speech and sent "
    "as a voice message by the system. Reply directly with natural spoken content "
    "suitable for voice playback, and do not claim that you cannot send voice "
    "messages."
    "</system_reminder>"
)

_MAX_TRACKED_SESSIONS = 1000
_STALE_COOLDOWN_SECONDS = 3600.0
_force_trigger_timestamps: dict[str, float] = {}


def get_tts_force_trigger_cooldown(tts_cfg: dict[str, Any]) -> int:
    """Parse the configured session cooldown in seconds for forced TTS triggers.

    Args:
        tts_cfg: Effective ``provider_tts_settings`` mapping.

    Returns:
        Non-negative cooldown duration in seconds.
    """
    raw = tts_cfg.get("force_trigger_cooldown", 0)
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 0


def get_tts_force_trigger_cooldown_remaining(
    umo: str,
    cooldown_seconds: int,
    *,
    is_admin: bool = False,
) -> float:
    """Return remaining cooldown seconds for a session's forced TTS trigger.

    Args:
        umo: Session unified message origin.
        cooldown_seconds: Configured cooldown duration in seconds.
        is_admin: Whether the sender is exempt as an administrator.

    Returns:
        Remaining seconds before another forced TTS trigger is allowed, or 0.0.
    """
    if is_admin or cooldown_seconds <= 0:
        return 0.0
    last_triggered = _force_trigger_timestamps.get(umo)
    if last_triggered is None:
        return 0.0
    remaining = cooldown_seconds - (time.monotonic() - last_triggered)
    if remaining <= 0:
        _force_trigger_timestamps.pop(umo, None)
        return 0.0
    return remaining


def record_tts_force_trigger(umo: str) -> None:
    """Record a forced TTS trigger timestamp for a session.

    Args:
        umo: Session unified message origin.
    """
    now = time.monotonic()
    if len(_force_trigger_timestamps) >= _MAX_TRACKED_SESSIONS:
        cutoff = now - _STALE_COOLDOWN_SECONDS
        stale = [key for key, ts in _force_trigger_timestamps.items() if ts < cutoff]
        for key in stale:
            _force_trigger_timestamps.pop(key, None)
    _force_trigger_timestamps[umo] = now


def match_tts_trigger_keyword(text: str, tts_cfg: dict[str, Any]) -> str | None:
    """Return the first configured keyword matched by ``text``.

    Args:
        text: User message text to inspect.
        tts_cfg: Effective ``provider_tts_settings`` mapping.

    Returns:
        The matched keyword string, or None when disabled or unmatched.
    """
    if not text or not tts_cfg.get("enable", False):
        return None
    if not tts_cfg.get("keyword_trigger_enable", False):
        return None
    keywords = tts_cfg.get("trigger_keywords")
    if not isinstance(keywords, list):
        return None
    lowered = text.lower()
    for raw_keyword in keywords:
        if not isinstance(raw_keyword, str):
            continue
        keyword = raw_keyword.strip()
        if keyword and keyword.lower() in lowered:
            return keyword
    return None


def is_tts_force_triggered(event: AstrMessageEvent) -> bool:
    """Return whether forced TTS was activated on ``event``.

    Args:
        event: Message event to inspect.

    Returns:
        True when forced TTS was activated by keyword or command.
    """
    return event.get_extra(TTS_FORCE_TRIGGER_EXTRA_KEY) in _TTS_FORCE_TRIGGER_SOURCES


def maybe_activate_keyword_tts_trigger(
    event: AstrMessageEvent,
    tts_cfg: dict[str, Any],
    *,
    text: str | None = None,
) -> bool:
    """Activate forced TTS on ``event`` when a trigger keyword matches.

    Args:
        event: Incoming message event.
        tts_cfg: Effective ``provider_tts_settings`` mapping.
        text: Optional override for the text matched against keywords.

    Returns:
        True when forced TTS is active on the event after evaluation.
    """
    if is_tts_force_triggered(event):
        return True
    source_text = getattr(event, "message_str", "") if text is None else text
    matched = match_tts_trigger_keyword(source_text or "", tts_cfg)
    if matched is None:
        return False

    is_admin = event.is_admin() if callable(getattr(event, "is_admin", None)) else False
    cooldown = get_tts_force_trigger_cooldown(tts_cfg)
    remaining = get_tts_force_trigger_cooldown_remaining(
        event.unified_msg_origin,
        cooldown,
        is_admin=is_admin,
    )
    if remaining > 0:
        logger.debug(
            "Skipped keyword-triggered TTS for %s due to cooldown (%.1fs remaining).",
            event.unified_msg_origin,
            remaining,
        )
        return False

    if not is_admin and cooldown > 0:
        record_tts_force_trigger(event.unified_msg_origin)

    if callable(getattr(event, "set_extra", None)):
        event.set_extra(TTS_FORCE_TRIGGER_EXTRA_KEY, "keyword")
        if event.get_extra("action_type") != "live":
            event.set_extra("enable_streaming", False)
    return True


def should_inject_tts_system_prompt(
    event: AstrMessageEvent,
    tts_cfg: dict[str, Any],
) -> bool:
    """Return whether a temporary voice-reply reminder should be injected.

    Args:
        event: Message event being prepared for an LLM request.
        tts_cfg: Effective ``provider_tts_settings`` mapping.

    Returns:
        True when forced TTS is active and the system prompt option is enabled.
    """
    return bool(
        is_tts_force_triggered(event)
        and tts_cfg.get("enable", False)
        and tts_cfg.get("force_trigger_system_prompt", True)
    )
