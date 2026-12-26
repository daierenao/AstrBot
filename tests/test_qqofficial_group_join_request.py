import asyncio
import json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from botpy import ConnectionSession

from astrbot.api.event import MessageChain
from astrbot.api.message_components import At, Plain
from astrbot.api.platform import MessageType
from astrbot.core.platform.sources.qqofficial.qqofficial_message_event import (
    GroupJoinRequestEvent,
    QQOfficialMessageEvent,
)
from astrbot.core.platform.sources.qqofficial.qqofficial_platform_adapter import (
    GROUP_MEMBER_EVENT_INTENT,
    ManagedBotWebSocket,
    QQOfficialPlatformAdapter,
)
from astrbot.core.platform.sources.qqofficial_webhook.qo_webhook_adapter import (
    QQOfficialWebhookPlatformAdapter,
)
from astrbot.core.platform.sources.qqofficial_webhook.qo_webhook_server import (
    _SIGNATURE_HEADER,
    _SIGNATURE_TIMESTAMP_HEADER,
    QQOfficialWebhook,
    _sign_qq_webhook_payload,
)
from astrbot.core.star.filter.event_message_type import (
    EventMessageType,
    EventMessageTypeFilter,
)


def _make_config(*, enable_group_member_event: bool | None = None) -> dict:
    config: dict = {
        "id": "qq-test",
        "appid": "123",
        "secret": "secret",
        "enable_group_c2c": True,
        "enable_guild_direct_message": False,
    }
    if enable_group_member_event is not None:
        config["enable_group_member_event"] = enable_group_member_event
    return config


def test_group_member_event_intent_is_opt_in() -> None:
    default_adapter = QQOfficialPlatformAdapter(_make_config(), {}, asyncio.Queue())
    disabled_adapter = QQOfficialPlatformAdapter(
        _make_config(enable_group_member_event=False), {}, asyncio.Queue()
    )
    enabled_adapter = QQOfficialPlatformAdapter(
        _make_config(enable_group_member_event=True), {}, asyncio.Queue()
    )

    assert not (default_adapter.client.intents & GROUP_MEMBER_EVENT_INTENT)
    assert not (disabled_adapter.client.intents & GROUP_MEMBER_EVENT_INTENT)
    assert enabled_adapter.client.intents & GROUP_MEMBER_EVENT_INTENT


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["websocket", "webhook"])
@pytest.mark.parametrize(
    ("data", "expected_source", "expected_invited_by", "expected_method"),
    [
        (
            {
                "group_openid": "group-1",
                "join_request_id": "req-1",
                "member_openid": "applicant-1",
                "username": "Alice",
                "apply_at": "2026-08-05T16:21:40+08:00",
                "apply_source": "self_apply",
                "verify_info": {
                    "method": "verify_message",
                    "verify_message": "/help please approve",
                },
            },
            "self_apply",
            None,
            "verify_message",
        ),
        (
            {
                "group_openid": "group-2",
                "join_request_id": "req-2",
                "member_openid": "applicant-2",
                "username": "Bob",
                "apply_at": "2026-08-05T16:21:40Z",
                "apply_source": "invited",
                "invited_by": "inviter-1",
                "bot": False,
                "risk_tips": "top_tips",
                "verify_info": {
                    "method": "admin_review_qa",
                    "review_qa_list": [
                        {"question": "Why join?", "answer": "Testing AstrBot"}
                    ],
                },
                "auto_approved": {"strategy_id": "strategy-1"},
            },
            "invited",
            "inviter-1",
            "admin_review_qa",
        ),
    ],
)
async def test_group_join_request_dispatches_to_plugins_on_ws_and_webhook(
    transport: str,
    data: dict,
    expected_source: str,
    expected_invited_by: str | None,
    expected_method: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {
        "op": 0,
        "s": 1,
        "t": "GROUP_JOIN_REQUEST",
        "id": "gateway-event-1",
        "d": data,
    }
    body = json.dumps(payload)
    config = _make_config(enable_group_member_event=True)
    queue: asyncio.Queue = asyncio.Queue()
    request = AsyncMock(return_value={"group_name": "Admin Group", "group_member_num": 9})

    if transport == "webhook":
        adapter = QQOfficialWebhookPlatformAdapter(config, {}, queue)
        webhook = QQOfficialWebhook(config, queue, adapter.client)
        adapter.webhook_helper = webhook
        monkeypatch.setattr(webhook.http, "request", request)
        timestamp = "1710000000"
        body_bytes = body.encode("utf-8")
        callback = SimpleNamespace(
            headers={
                _SIGNATURE_TIMESTAMP_HEADER: timestamp,
                _SIGNATURE_HEADER: _sign_qq_webhook_payload(
                    config["secret"], timestamp, body_bytes
                ),
            },
            get_data=AsyncMock(return_value=body_bytes),
        )
        assert await adapter.webhook_callback(callback) == {"opcode": 12}
    else:
        adapter = QQOfficialPlatformAdapter(config, {}, queue)
        monkeypatch.setattr(adapter.client.http, "request", request)
        connection = ConnectionSession(
            max_async=1,
            connect=adapter.client.bot_connect,
            dispatch=adapter.client.ws_dispatch,
            loop=asyncio.get_running_loop(),
            api=adapter.client.api,
        )
        websocket = ManagedBotWebSocket({}, connection, adapter.client)
        await websocket.on_message(None, body)

    event: QQOfficialMessageEvent = await asyncio.wait_for(queue.get(), timeout=2)
    assert event.get_message_type() == MessageType.OTHER_MESSAGE
    assert EventMessageTypeFilter(EventMessageType.OTHER_MESSAGE).filter(event, {})
    assert EventMessageTypeFilter(EventMessageType.ALL).filter(event, {})
    assert not EventMessageTypeFilter(EventMessageType.GROUP_MESSAGE).filter(event, {})

    assert event.get_group_id() == data["group_openid"]
    assert event.get_session_id() == data["group_openid"]
    assert event.get_sender_id() == data["member_openid"]
    assert event.get_sender_name() == data["username"]
    assert event.get_message_str() == ""
    assert event.get_messages() == []
    assert event.message_obj.message_id == data["join_request_id"]
    assert event.message_obj.timestamp == int(
        datetime.fromisoformat(data["apply_at"]).timestamp()
    )
    assert event.message_obj.group is not None
    assert event.message_obj.group.group_name == "Admin Group"
    assert event.message_obj.group.member_count == 9
    assert data["group_openid"] not in adapter._session_last_message_id
    assert adapter._session_scene[data["group_openid"]] == "group"

    join_req = event.get_group_join_request()
    assert isinstance(join_req, GroupJoinRequestEvent)
    assert join_req.event_id == "gateway-event-1"
    assert join_req.join_request_id == data["join_request_id"]
    assert join_req.apply_source == expected_source
    assert join_req.invited_by == expected_invited_by
    assert join_req.verify_info.get("method") == expected_method
    assert join_req.raw_data == data
    assert event.get_extra("qq_event_type") == "GROUP_JOIN_REQUEST"
    assert event.get_extra("group_join_request") == join_req.to_dict()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_data",
    [
        {"member_openid": "applicant-1", "join_request_id": "req-1"},
        {"group_openid": "group-1", "join_request_id": "req-1"},
        {},
    ],
)
async def test_group_join_request_ignores_unroutable_payloads(bad_data: dict) -> None:
    queue: asyncio.Queue = asyncio.Queue()
    adapter = QQOfficialPlatformAdapter(_make_config(), {}, queue)

    await adapter.client.on_group_join_request(
        GroupJoinRequestEvent(adapter.client.api, "gateway-event-bad", bad_data)
    )

    assert queue.empty()


@pytest.mark.asyncio
async def test_group_join_request_handles_invalid_apply_at_and_replies_via_event_id() -> (
    None
):
    queue: asyncio.Queue = asyncio.Queue()
    adapter = QQOfficialPlatformAdapter(_make_config(), {}, queue)
    adapter.client.api = SimpleNamespace(
        _http=SimpleNamespace(request=AsyncMock(return_value={})),
        post_group_message=AsyncMock(return_value={"id": "sent-1"}),
    )

    await adapter.client.on_group_join_request(
        GroupJoinRequestEvent(
            adapter.client.api,
            "gateway-event-9",
            {
                "group_openid": "group-9",
                "join_request_id": "req-9",
                "member_openid": "applicant-9",
                "username": "Charlie",
                "apply_at": "not-a-timestamp",
                "apply_source": "self_apply",
            },
        )
    )

    event: QQOfficialMessageEvent = await asyncio.wait_for(queue.get(), timeout=2)
    assert isinstance(event.message_obj.timestamp, int)
    assert event.message_obj.timestamp > 0

    await event.send(
        MessageChain(
            chain=[At(qq="all"), Plain(" New join request")],
            use_markdown_=False,
        )
    )

    adapter.client.api.post_group_message.assert_awaited_once()
    kwargs = adapter.client.api.post_group_message.await_args.kwargs
    assert kwargs["group_openid"] == "group-9"
    assert kwargs["event_id"] == "gateway-event-9"
    assert "msg_id" not in kwargs
    assert kwargs["content"] == "<qqbot-at-everyone /> New join request"
