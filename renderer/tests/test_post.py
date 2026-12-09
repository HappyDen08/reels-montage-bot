import io
import json
import os
import subprocess
import tempfile
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from unittest import mock

from app import post
from app.render import READY, RenderError, probe_size

ENV = {"IG_USER_ID": "17841", "IG_ACCESS_TOKEN": "secret-token", "PUBLIC_MEDIA_URL": "https://media.example.com/ig"}


def make_photo(path: Path, width: int, height: int) -> None:
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc=s={width}x{height}", "-frames:v", "1", str(path)],
        check=True,
    )


class PostCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        for name, value in (
            ("JOBS", self.tmp / "jobs"), ("OUTPUT", self.tmp / "output"), ("POSTS", self.tmp / "posts"),
            ("PUBLIC", self.tmp / "public"),
        ):
            patcher = mock.patch.object(post, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def job(self, *sizes: tuple[int, int], job_id: int = 1) -> int:
        job_dir = post.JOBS / str(job_id)
        job_dir.mkdir(parents=True)
        for i, (width, height) in enumerate(sizes):
            make_photo(job_dir / f"{i:012d}.jpg", width, height)
        return job_id

    def reel(self, job_id: int = 2) -> int:
        (post.JOBS / str(job_id)).mkdir(parents=True)
        post.OUTPUT.mkdir(exist_ok=True)
        (post.OUTPUT / f"{job_id}.mp4").write_bytes(b"mp4")
        return job_id


class PrepareTest(PostCase):
    def test_single_portrait_is_fitted_to_4_5(self):
        items = post.prepare(self.job((600, 900)))
        self.assertEqual([(i["n"], i["fit"], i["choices"]) for i in items], [(1, "blur", True)])
        path = Path(items[0]["path"])
        self.assertEqual(probe_size(path), (1440, 1800))
        self.assertEqual(path.read_bytes()[:2], b"\xff\xd8")
        self.assertLess(path.stat().st_size, post.MAX_BYTES)

    def test_carousel_takes_the_first_photos_ratio(self):
        items = post.prepare(self.job((800, 1000), (1600, 900)))
        self.assertEqual([i["fit"] for i in items], [None, "blur"])
        self.assertEqual({probe_size(Path(i["path"])) for i in items}, {(1440, 1800)})

    def test_landscape_first_photo_keeps_its_ratio(self):
        items = post.prepare(self.job((1600, 900), (800, 1000)))
        self.assertEqual([i["fit"] for i in items], [None, "blur"])
        self.assertEqual({probe_size(Path(i["path"])) for i in items}, {(1440, 810)})

    def test_refit_replaces_one_photo(self):
        job_id = self.job((800, 1000), (600, 900))
        before = post.prepare(job_id)
        after = post.refit(job_id, 2, "crop")
        self.assertEqual([i["fit"] for i in after], [None, "crop"])
        self.assertFalse(Path(before[1]["path"]).exists())
        self.assertEqual(probe_size(Path(after[1]["path"])), (1440, 1800))
        with self.assertRaises(RenderError):
            post.refit(job_id, 1, "white")
        with self.assertRaises(RenderError):
            post.refit(job_id, 3, "white")

    def test_what_cannot_be_a_post(self):
        job_dir = post.JOBS / str(self.job((600, 900)))
        (job_dir / READY).touch()
        self.assertIn("Reel", post.post_problem(job_dir))
        (job_dir / READY).unlink()
        (job_dir / "000000000009.mp4").write_bytes(b"")
        self.assertEqual(post.post_problem(job_dir), "пост приймає лише фото")
        many = post.JOBS / "many"
        many.mkdir()
        for i in range(post.MAX_PHOTOS + 1):
            (many / f"{i:012d}.jpg").write_bytes(b"")
        self.assertIn("щонайбільше", post.post_problem(many))


class FakeGraph:
    """Answers like the Graph API and records every call."""

    def __init__(self, statuses=None):
        self.calls = []
        self.containers = 0
        self.statuses = statuses or {}

    def __call__(self, request, timeout):
        url = urllib.parse.urlsplit(request.full_url)
        path = url.path.removeprefix("/v27.0/")
        if request.get_method() == "POST":
            params = dict(urllib.parse.parse_qsl(request.data.decode()))
            self.calls.append(("POST", path, params))
            if path.endswith("/media_publish"):
                return io.BytesIO(json.dumps({"id": "m1"}).encode())
            self.containers += 1
            return io.BytesIO(json.dumps({"id": f"c{self.containers}"}).encode())
        params = dict(urllib.parse.parse_qsl(url.query))
        self.calls.append(("GET", path, params, request.get_header("Authorization")))
        if path == "ig_audio":
            return io.BytesIO(json.dumps({"audio": [
                {"audio_id": str(i), "title": f"Song {i}", "display_artist": "Artist", "duration_in_ms": 30000,
                 "audio_type": "music", "download_url": None}
                for i in range(1, 8)
            ]}).encode())
        if "fields" not in params:
            return io.BytesIO(json.dumps({"audio_id": path, "title": "Espresso", "display_artist": "Singer"}).encode())
        if params["fields"] == "status_code":
            return io.BytesIO(json.dumps({"status_code": self.statuses.get(path, "FINISHED")}).encode())
        return io.BytesIO(json.dumps({"permalink": "https://www.instagram.com/p/abc/"}).encode())


@mock.patch.dict(os.environ, ENV)
@mock.patch.object(post.time, "sleep")
class PublishTest(PostCase):
    def publish(self, job_id, graph):
        with mock.patch.object(post.urllib.request, "urlopen", graph):
            return post.publish(job_id, "Caption @model")

    def test_single_photo(self, _sleep):
        job_id = self.job((600, 900))
        post.prepare(job_id)
        graph = FakeGraph()
        result = self.publish(job_id, graph)
        self.assertEqual(result, {"media_id": "m1", "permalink": "https://www.instagram.com/p/abc/"})
        self.assertEqual([c[:2] for c in graph.calls], [
            ("POST", "17841/media"), ("GET", "c1"), ("POST", "17841/media_publish"), ("GET", "m1"),
        ])
        create = graph.calls[0][2]
        self.assertEqual(create["caption"], "Caption @model")
        self.assertTrue(create["image_url"].startswith("https://media.example.com/ig/"))
        self.assertEqual(graph.calls[2][2]["creation_id"], "c1")

    def test_carousel(self, _sleep):
        job_id = self.job((800, 1000), (600, 900))
        post.prepare(job_id)
        graph = FakeGraph()
        self.publish(job_id, graph)
        self.assertEqual([c[:2] for c in graph.calls], [
            ("POST", "17841/media"), ("POST", "17841/media"), ("GET", "c1"), ("GET", "c2"),
            ("POST", "17841/media"), ("GET", "c3"), ("POST", "17841/media_publish"), ("GET", "m1"),
        ])
        self.assertEqual(graph.calls[0][2]["is_carousel_item"], "true")
        self.assertNotIn("caption", graph.calls[0][2])
        carousel = graph.calls[4][2]
        self.assertEqual((carousel["media_type"], carousel["children"]), ("CAROUSEL", "c1,c2"))
        self.assertEqual(carousel["caption"], "Caption @model")
        self.assertEqual(len({graph.calls[0][2]["image_url"], graph.calls[1][2]["image_url"]}), 2)

    def test_token_stays_out_of_urls_and_files_leave_the_public_folder(self, _sleep):
        job_id = self.job((800, 1000), (600, 900))
        post.prepare(job_id)
        graph = FakeGraph()
        self.publish(job_id, graph)
        for call in graph.calls:
            if call[0] == "POST":
                self.assertEqual(call[2]["access_token"], "secret-token")
            else:
                self.assertNotIn("access_token", call[2])
                self.assertEqual(call[3], "Bearer secret-token")
        self.assertEqual(list(post.PUBLIC.iterdir()), [])

    def test_publishes_once(self, _sleep):
        job_id = self.job((600, 900))
        post.prepare(job_id)
        self.publish(job_id, FakeGraph())
        graph = FakeGraph()
        with self.assertRaisesRegex(RenderError, "already published"):
            self.publish(job_id, graph)
        self.assertEqual(graph.calls, [])

    def test_graph_error_is_reported_and_files_are_removed(self, _sleep):
        job_id = self.job((600, 900))
        post.prepare(job_id)
        body = io.BytesIO(json.dumps({"error": {"message": "Invalid image URL"}}).encode())

        def failing(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 400, "Bad Request", {}, body)

        with self.assertRaisesRegex(RenderError, "Instagram: Invalid image URL"):
            self.publish(job_id, failing)
        self.assertEqual(list(post.PUBLIC.iterdir()), [])
        self.assertFalse((post.JOBS / str(job_id) / post.PUBLISHED_FILE).exists())

    def test_container_error_stops_publishing(self, _sleep):
        job_id = self.job((600, 900))
        post.prepare(job_id)
        graph = FakeGraph(statuses={"c1": "ERROR"})
        with self.assertRaisesRegex(RenderError, "ERROR"):
            self.publish(job_id, graph)
        self.assertNotIn("17841/media_publish", [c[1] for c in graph.calls])

    def test_needs_settings(self, _sleep):
        job_id = self.job((600, 900))
        post.prepare(job_id)
        with mock.patch.dict(os.environ, {"IG_ACCESS_TOKEN": ""}), self.assertRaisesRegex(RenderError, "not set up"):
            self.publish(job_id, FakeGraph())



@mock.patch.dict(os.environ, ENV)
@mock.patch.object(post.time, "sleep")
class ReelTest(PostCase):
    def call(self, graph, fn, *args):
        with mock.patch.object(post.urllib.request, "urlopen", graph):
            return fn(*args)

    def test_search_returns_five_tracks(self, _sleep):
        graph = FakeGraph()
        tracks = self.call(graph, post.search_audio, "espresso")
        self.assertEqual(len(tracks), post.MAX_TRACKS)
        self.assertEqual(tracks[0], {"id": "1", "title": "Song 1", "artist": "Artist", "duration_ms": 30000})
        self.assertEqual(graph.calls[0][2], {"audio_type": "music", "user_id": "17841", "search_query": "espresso"})
        self.call(graph, post.search_audio, None)
        self.assertNotIn("search_query", graph.calls[1][2])

    def test_choose_and_clear_a_track(self, _sleep):
        job_id = self.reel()
        chosen = self.call(FakeGraph(), post.choose_audio, job_id, "587784541076604")
        self.assertEqual(chosen, {"id": "587784541076604", "title": "Espresso", "artist": "Singer"})
        self.assertEqual(post.selected_audio(job_id), chosen)
        self.assertIsNone(self.call(FakeGraph(), post.choose_audio, job_id, None))
        self.assertIsNone(post.selected_audio(job_id))

    def test_a_post_has_no_music(self, _sleep):
        job_id = self.job((600, 900))
        post.prepare(job_id)
        with self.assertRaisesRegex(RenderError, "has no Reel"):
            self.call(FakeGraph(), post.choose_audio, job_id, "1")

    def test_reel_with_a_track(self, _sleep):
        job_id = self.reel()
        self.call(FakeGraph(), post.choose_audio, job_id, "587784541076604")
        graph = FakeGraph()
        result = self.call(graph, post.publish, job_id, "Caption")
        self.assertEqual(result["media_id"], "m1")
        self.assertEqual([c[:2] for c in graph.calls], [
            ("POST", "17841/media"), ("GET", "c1"), ("POST", "17841/media_publish"), ("GET", "m1"),
        ])
        create = graph.calls[0][2]
        self.assertEqual((create["media_type"], create["caption"]), ("REELS", "Caption"))
        self.assertTrue(create["video_url"].endswith(".mp4"))
        self.assertEqual(json.loads(create["audio_configuration"]),
                         {"audio_id": "587784541076604", "audio_volume": 100, "video_volume": 1})
        self.assertEqual(list(post.PUBLIC.iterdir()), [])

    def test_reel_with_its_own_sound(self, _sleep):
        job_id = self.reel()
        graph = FakeGraph()
        self.call(graph, post.publish, job_id, "Caption")
        self.assertNotIn("audio_configuration", graph.calls[0][2])


if __name__ == "__main__":
    unittest.main()
