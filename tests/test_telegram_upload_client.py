import asyncio

import pytest

from missav.bot import MediaBot


class FakeBotClient:
    is_connected = True

    def __init__(self, error=None):
        self.error = error
        self.calls = []

    async def send_video(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return "uploaded"


def make_bot(tmp_path):
    return MediaBot(
        bot_token="123456:test-token",
        api_id=12345,
        api_hash="test-api-hash",
        download_dir=str(tmp_path),
    )


def test_video_upload_reuses_running_bot_client(tmp_path):
    bot = make_bot(tmp_path)
    client = FakeBotClient()
    bot.app = client

    result = asyncio.run(
        bot._send_video_with_bot_client(
            chat_id=-100123,
            video="/tmp/video.mp4",
            caption="Test video",
        )
    )

    assert result == "uploaded"
    assert client.calls == [{
        "chat_id": -100123,
        "video": "/tmp/video.mp4",
        "caption": "Test video",
    }]


def test_video_upload_does_not_create_new_authorization_when_disconnected(tmp_path):
    bot = make_bot(tmp_path)
    client = FakeBotClient()
    client.is_connected = False
    bot.app = client

    with pytest.raises(RuntimeError, match="not connected; refusing to create a new authorization"):
        asyncio.run(bot._send_video_with_bot_client(video="/tmp/video.mp4"))
    assert client.calls == []


def test_upload_error_is_propagated_from_running_bot_client(tmp_path):
    bot = make_bot(tmp_path)
    client = FakeBotClient(RuntimeError("simulated upload failure"))
    bot.app = client

    with pytest.raises(RuntimeError, match="simulated upload failure"):
        asyncio.run(bot._send_video_with_bot_client(video="/tmp/video.mp4"))
    assert len(client.calls) == 1
