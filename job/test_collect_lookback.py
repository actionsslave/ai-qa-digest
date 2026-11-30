import json, sys, tempfile, unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import collect
from common import item_id

SINCE = datetime(2026, 11, 29, 13, 29, 16, tzinfo=timezone.utc)

def feed(entries):
    items = "".join(
        f"<item><title>{t}</title><link>{u}</link><pubDate>{d.strftime('%a, %d %b %Y %H:%M:%S +0000')}</pubDate>"
        f"<description>{'x' * 50}</description></item>" for t, u, d in entries)
    return f"<rss><channel>{items}</channel></rss>".encode()

class LookbackTest(unittest.TestCase):
    def run_collect(self, entries, known_urls=()):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "sources.json").write_text(json.dumps(
                dict(sources=[dict(name="S", group="g", url="https://example.com/feed")])))
            (tmp / "known.json").write_text(json.dumps(
                dict(items=[dict(id=item_id(u)) for u in known_urls])))
            out = tmp / "out.json"
            argv = ["collect.py", "--since", SINCE.isoformat(), "--known", str(tmp / "known.json"),
                    "--out", str(out), "--sources", str(tmp / "sources.json")]
            with mock.patch.object(collect, "fetch", return_value=feed(entries)), \
                 mock.patch.object(collect.time, "sleep"), mock.patch.object(sys, "argv", argv):
                collect.main()
            return [c["url"] for c in json.loads(out.read_text())["candidates"]]

    def test_3_days_before_since_is_candidate(self):
        u = "https://arxiv.org/abs/1"
        self.assertEqual(self.run_collect([("a", u, SINCE - timedelta(days=3))]), [u])

    def test_5_days_before_since_is_not(self):
        self.assertEqual(self.run_collect([("a", "https://arxiv.org/abs/2", SINCE - timedelta(days=5))]), [])

    def test_known_url_excluded_despite_window(self):
        u = "https://www.example.com/post/?utm_source=x"
        self.assertEqual(self.run_collect([("a", u, SINCE - timedelta(days=1))],
                                          known_urls=["https://example.com/post"]), [])

    def test_after_since_is_candidate(self):
        u = "https://arxiv.org/abs/4"
        self.assertEqual(self.run_collect([("a", u, SINCE + timedelta(hours=2))]), [u])

if __name__ == "__main__":
    unittest.main()
