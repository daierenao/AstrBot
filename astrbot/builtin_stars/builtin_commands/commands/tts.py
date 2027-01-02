"""Built-in /tts command for forcing a voice reply."""

from __future__ import annotations

import math

from astrbot.api import star
from astrbot.api.event import AstrMessageEvent, MessageEventResult, filter
from astrbot.core.config import AstrBotConfig
from astrbot.core.tts_trigger import (
    TTS_COMMAND_PREFIX_EXTRA_KEY,
    TTS_FORCE_TRIGGER_EXTRA_KEY,
    TTS_KEYWORD_CHECKED_EXTRA_KEY,
    get_tts_force_trigger_cooldown,
    get_tts_force_trigger_cooldown_remaining,
    record_tts_force_trigger,
)

from ..i18n import translate


class TTSCommandTriggerFilter(filter.CustomFilter):
    """Enable the built-in /tts command only when TTS command triggering is on."""

    def filter(self, event: AstrMessageEvent, cfg: AstrBotConfig) -> bool:
        """Check whether TTS and command-triggered TTS are both enabled."""
        tts_cfg = cfg.get("provider_tts_settings", {})
        return bool(
            tts_cfg.get("enable", False)
            and tts_cfg.get("command_trigger_enable", False)
        )


class TTSCommand:
    """Built-in /tts (alias /语音) command to force TTS output for one reply."""

    def __init__(self, context: star.Context) -> None:
        self.context = context

    async def tts(self, event: AstrMessageEvent, content: str = "") -> None:
        """Force the LLM reply for ``content`` to be converted to speech.

        Args:
            event: Message event that invoked the command.
            content: Prompt text following the command name.
        """
        umo = event.unified_msg_origin
        locale = await self.context.get_locale(umo)
        cfg = self.context.get_config(umo=umo)
        tts_cfg = cfg.get("provider_tts_settings", {})

        if not tts_cfg.get("enable", False) or not tts_cfg.get(
            "command_trigger_enable", False
        ):
            event.set_result(
                MessageEventResult()
                .message(translate("tts_command_not_enabled", locale))
                .use_t2i(False)
            )
            event.stop_event()
            return

        prompt = str(content or "").strip()
        if not prompt:
            event.set_result(
                MessageEventResult()
                .message(translate("tts_command_usage", locale))
                .use_t2i(False)
            )
            event.stop_event()
            return

        tts_provider = await self.context.get_using_tts_provider_async(umo)
        if not tts_provider:
            event.set_result(
                MessageEventResult()
                .message(translate("tts_no_provider", locale))
                .use_t2i(False)
            )
            event.stop_event()
            return

        is_admin = event.is_admin()
        cooldown = get_tts_force_trigger_cooldown(tts_cfg)
        remaining = get_tts_force_trigger_cooldown_remaining(
            umo,
            cooldown,
            is_admin=is_admin,
        )
        if remaining > 0:
            event.set_result(
                MessageEventResult()
                .message(
                    translate(
                        "tts_cooldown",
                        locale,
                        seconds=max(1, math.ceil(remaining)),
                    )
                )
                .use_t2i(False)
            )
            event.stop_event()
            return

        if not is_admin and cooldown > 0:
            record_tts_force_trigger(umo)

        raw_message = (event.message_str or "").strip()
        if raw_message:
            command_token = raw_message.split(None, 1)[0]
            event.set_extra(TTS_COMMAND_PREFIX_EXTRA_KEY, command_token)

        event.message_str = prompt
        event.set_extra(TTS_FORCE_TRIGGER_EXTRA_KEY, "command")
        event.set_extra(TTS_KEYWORD_CHECKED_EXTRA_KEY, True)
        if event.get_extra("action_type") != "live":
            event.set_extra("enable_streaming", False)
