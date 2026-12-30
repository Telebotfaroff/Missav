import unittest

from missav.core.transfer_dashboard import render_transfer_center


class DashboardTests(unittest.TestCase):
    def render(self, **kwargs):
        defaults = dict(counts={"queued": 2, "running": 1, "completed": 5, "failed": 0},
                        transfers=[], queued=[], worker_online=True)
        defaults.update(kwargs)
        return render_transfer_center(**defaults)

    def test_new_submission_shows_job_and_refresh_instructions(self):
        text = self.render(notice="Added to queue · #42 · sample", queued=[{"id": 42, "title": "sample"}])
        self.assertIn("Added to queue · #42 · sample", text)
        self.assertIn("Manual refresh only", text)
        self.assertIn("Queued: **2**", text)
        self.assertIn("#42 · sample", text)

    def test_download_and_upload_are_visible_at_same_time(self):
        mib = 1048576
        text = self.render(transfers=[
            {"job_id": 41, "title": "upload sample", "quality": "1080p",
             "download": {"stage": "Ready for upload"},
             "uploads": {"Telegram": {"stage": "Uploading", "current": 50*mib, "total": 100*mib, "speed": 10*mib}}},
            {"job_id": 42, "title": "download sample", "quality": "720p",
             "download": {"stage": "Downloading", "current": 25*mib, "total": 100*mib, "speed": 5*mib},
             "uploads": {}},
        ])
        for phrase in ("download sample", "upload sample", "25.0%", "50.0%", "5.00 MiB/s", "10.00 MiB/s", "00:15", "00:05"):
            self.assertIn(phrase, text)
        self.assertLess(text.index("download sample"), text.index("upload sample"))

    def test_unknown_size_and_zero_speed_are_safe(self):
        text = self.render(transfers=[{"job_id": 1, "title": "sample", "quality": "720p",
                    "download": {"stage": "Downloading", "current": 100, "total": 0, "speed": 0}}])
        self.assertIn("total unknown", text)
        self.assertIn("0.00 MiB/s", text)

    def test_markup_and_long_titles_are_bounded(self):
        text = self.render(queued=[{"id": 1, "title": "<b>abc</b>_*" + "x"*1000}])
        self.assertNotIn("<b>", text)
        self.assertIn("&lt;b&gt;", text)
        self.assertLess(len(text), 1000)


if __name__ == "__main__":
    unittest.main()
