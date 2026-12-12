import asyncio

import pytest

from missav import bot as bot_module
from missav.bot import MediaBot


class FakeUploadClient:
    def __init__(self, *args, **kwargs):
        self.args = args
        self.kwargs = kwargs
        self.events = []
        self.send_error = None

    async def start(self):
        self.events.append("start")

    async def send_video(self, **kwargs):
        self.events.append(("send_video", kwargs))
        if self.send_error:
            raise self.send_error
        return "uploaded"

    async def stop(self):
        self.events.append("stop")


def make_bot(tmp_path):
    return MediaBot(
        bot_token="123456:test-token",
        api_id=12345,
        api_hash="test-api-hash",
        download_dir=str(tmp_path),
    )


def test_video_upload_uses_fresh_no_updates_in_memory_client(monkeypatch, tmp_path):
    bot = make_bot(tmp_path)
    clients = []

    def client_factory(*args, **kwargs):
        client = FakeUploadClient(*args, **kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr(bot_module, "Client", client_factory)

    result = asyncio.run(
        bot._send_video_with_fresh_client(
            chat_id=-100123,
            video="/tmp/video.mp4",
            caption="Test video",
        )
    )

    assert result == "uploaded"
    assert len(clients) == 1
    client = clients[0]
    assert client.kwargs["bot_token"] == "123456:test-token"
    assert client.kwargs["api_id"] == 12345
    assert client.kwargs["api_hash"] == "test-api-hash"
    assert client.kwargs["no_updates"] is True
    assert client.kwargs["in_memory"] is True
    assert client.events[0] == "start"
    assert client.events[1][0] == "send_video"
    assert client.events[-1] == "stop"


def test_fresh_upload_client_is_stopped_when_upload_fails(monkeypatch, tmp_path):
    bot = make_bot(tmp_path)
    clients = []

    def client_factory(*args, **kwargs):
        client = FakeUploadClient(*args, **kwargs)
        client.send_error = RuntimeError("simulated upload failure")
        clients.append(client)
        return client

    monkeypatch.setattr(bot_module, "Client", client_factory)

    with pytest.raises(RuntimeError, match="simulated upload failure"):
        asyncio.run(bot._send_video_with_fresh_client(video="/tmp/video.mp4"))

    assert len(clients) == 1
    assert clients[0].events[0] == "start"
    assert clients[0].events[-1] == "stop"

def test_installed_wzgram_accepts_ephemeral_upload_client_options():
    client = bot_module.Client(
        "missav-upload-client-constructor-test",
        api_id=12345,
        api_hash="0" * 32,
        bot_token="123456:TEST_TOKEN",
        workers=1,
        no_updates=True,
        in_memory=True,
    )
    assert client is not None
