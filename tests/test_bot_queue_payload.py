from missav.bot import MediaBot
from missav.core.models import Video, VideoQuality


def test_queued_video_and_quality_payload_round_trip():
    video = Video(
        site="neporn",
        video_id="sample-123",
        title="Sample title",
        url="https://neporn.com/video/sample-123",
        thumbnail="https://cdn.example/poster.jpg",
        duration_seconds=120,
        people=("Person A",),
        categories=("Category A",),
        metadata={"source": "card"},
        content_identity="shared-media-id",
    )
    quality = VideoQuality(
        label="1080p",
        url="https://cdn.example/video.mp4",
        file_size=1024,
        filename="sample.mp4",
        headers={"Referer": video.url},
    )

    payload = MediaBot._video_payload(video, quality)
    restored_video, restored_quality = MediaBot._restore_job_media(payload)

    assert restored_video.site == video.site
    assert restored_video.video_id == video.video_id
    assert restored_video.title == video.title
    assert restored_video.url == video.url
    assert restored_video.thumbnail == video.thumbnail
    assert restored_video.duration_seconds == video.duration_seconds
    assert restored_video.people == video.people
    assert restored_video.categories == video.categories
    assert restored_video.metadata == video.metadata
    assert restored_video.content_identity == video.content_identity
    assert restored_video.qualities == (quality,)
    assert restored_quality == quality
