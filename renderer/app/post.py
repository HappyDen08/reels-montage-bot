"""Instagram: the photos of a post fitted to one aspect ratio, the music of a Reel, and publishing both."""

import json
import os
import secrets
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Literal

from app.render import (
    DATA,
    IMAGE_EXTS,
    JOBS,
    OUTPUT,
    READY,
    RenderError,
    ext,
    parts_of,
    probe_size,
    run,
)

# the bot sends the previews from here: telegram-bot-api reads /data/output
POSTS = OUTPUT / "posts"
# served to the internet: Instagram fetches the photos from here while publishing
PUBLIC = DATA / "public"
# the fit of each photo; its presence also marks the job as a post
POST_FILE = "post.json"
PUBLISHED_FILE = "published.json"
# the licensed track chosen for a Reel
AUDIO_FILE = "audio.json"
MAX_TRACKS = 5
# the Reel's own sound is the trend it was cut to: kept at the lowest level so the two never play out of step
AUDIO_VOLUME, VIDEO_VOLUME = 100, 1
# a Telegram album shows at most 10 photos
MAX_PHOTOS = 10
# the widest image Instagram keeps
WIDTH = 1440
# width / height that Instagram accepts in the feed
MIN_RATIO, MAX_RATIO = 4 / 5, 1.91
RATIO_TOLERANCE = 0.01
MAX_BYTES = 8 * 1024 * 1024
MAX_CAPTION = 2200
FITS = ("crop", "white", "blur")
DEFAULT_FIT = "blur"
Fit = Literal["crop", "white", "blur"]
GRAPH = "https://graph.facebook.com/v27.0"
GRAPH_TIMEOUT = 60
STATUS_POLL_SECONDS = 3
STATUS_WAIT_SECONDS = 300


def post_problem(directory: Path) -> str | None:
    """Why the files in an inbox or a job cannot be a post."""
    parts = parts_of(directory)
    if parts.sound or parts.style or (directory / READY).is_file():
        return "зараз зібраний матеріал для Reel; спершу надішли /clear"
    if not parts.material:
        return "фото ще немає"
    if any(ext(f) not in IMAGE_EXTS for f in parts.material):
        return "пост приймає лише фото"
    if len(parts.material) > MAX_PHOTOS:
        return f"пост приймає щонайбільше {MAX_PHOTOS} фото, а їх {len(parts.material)}"
    return None


def is_post(job_id: int) -> bool:
    return (JOBS / str(job_id) / POST_FILE).is_file()


def target_ratio(first: Path) -> float:
    """Instagram crops a carousel to its first photo, so every photo takes the first one's ratio."""
    width, height = probe_size(first)
    return min(max(width / height, MIN_RATIO), MAX_RATIO)


def fits_as_is(src: Path, ratio: float) -> bool:
    width, height = probe_size(src)
    return abs(width / height - ratio) <= ratio * RATIO_TOLERANCE


def fit_filter(fit: str | None, w: int, h: int) -> str:
    if fit is None or fit == "crop":
        return f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}"
    if fit == "white":
        return f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:white"
    return (
        f"split[a][b];[a]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},boxblur=40:3[bg];"
        f"[b]scale={w}:{h}:force_original_aspect_ratio=decrease[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2"
    )


def photo_path(job_id: int, n: int, fit: str | None) -> Path:
    # the fit is in the name, so Telegram never shows a cached older version
    return POSTS / str(job_id) / f"{n:02d}-{fit or 'full'}.jpg"


def draw(src: Path, dst: Path, fit: str | None, ratio: float) -> None:
    w = WIDTH
    h = round(w / ratio / 2) * 2
    dst.parent.mkdir(parents=True, exist_ok=True)
    run([
        "ffmpeg", "-y", "-v", "error", "-i", str(src), "-filter_complex", f"{fit_filter(fit, w, h)},format=yuvj420p",
        "-frames:v", "1", "-q:v", "2", str(dst),
    ])
    if dst.stat().st_size > MAX_BYTES:
        raise RenderError(f"photo {dst.name} is over 8 MB after fitting")


def state(job_id: int) -> dict:
    path = JOBS / str(job_id) / POST_FILE
    if not path.is_file():
        raise RenderError(f"job {job_id} is not a post")
    return json.loads(path.read_text())


def items(job_id: int) -> list[dict]:
    """Each photo as the bot shows it: its file, its fit, and whether it needs one at all."""
    fits = state(job_id)["fits"]
    return [
        {"n": n, "path": str(photo_path(job_id, n, fit)), "fit": fit, "choices": fit is not None}
        for n, fit in enumerate(fits, start=1)
    ]


def prepare(job_id: int) -> list[dict]:
    job_dir = JOBS / str(job_id)
    if problem := post_problem(job_dir):
        raise RenderError(problem)
    photos = parts_of(job_dir).material
    ratio = target_ratio(photos[0])
    fits = [None if fits_as_is(src, ratio) else DEFAULT_FIT for src in photos]
    shutil.rmtree(POSTS / str(job_id), ignore_errors=True)
    for n, (src, fit) in enumerate(zip(photos, fits), start=1):
        draw(src, photo_path(job_id, n, fit), fit, ratio)
    (job_dir / POST_FILE).write_text(json.dumps({"ratio": ratio, "fits": fits}))
    return items(job_id)


def refit(job_id: int, n: int, fit: Fit) -> list[dict]:
    current = state(job_id)
    fits = current["fits"]
    if not 1 <= n <= len(fits):
        raise RenderError(f"the post has no photo {n}")
    if fits[n - 1] is None:
        raise RenderError(f"photo {n} already has the post's aspect ratio")
    photo_path(job_id, n, fits[n - 1]).unlink(missing_ok=True)
    fits[n - 1] = fit
    draw(parts_of(JOBS / str(job_id)).material[n - 1], photo_path(job_id, n, fit), fit, current["ratio"])
    (JOBS / str(job_id) / POST_FILE).write_text(json.dumps(current))
    return items(job_id)


def graph(method: str, path: str, token: str, **params: str) -> dict:
    """One Graph API call. The token goes in the body of a POST, never in a URL that could be logged."""
    if method == "POST":
        request = urllib.request.Request(
            f"{GRAPH}/{path}", urllib.parse.urlencode({**params, "access_token": token}).encode(), method="POST"
        )
    else:
        request = urllib.request.Request(
            f"{GRAPH}/{path}?{urllib.parse.urlencode(params)}", headers={"Authorization": f"Bearer {token}"}
        )
    try:
        with urllib.request.urlopen(request, timeout=GRAPH_TIMEOUT) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as e:
        error = json.loads(e.read() or b"{}").get("error", {})
        raise RenderError(f"Instagram: {error.get('message', f'HTTP {e.code}')}") from e


def account() -> tuple[str, str]:
    user, token = os.environ.get("IG_USER_ID", ""), os.environ.get("IG_ACCESS_TOKEN", "")
    if not (user and token):
        raise RenderError("Instagram is not set up: IG_USER_ID and IG_ACCESS_TOKEN are needed in .env")
    return user, token


def reel_dir(job_id: int) -> Path:
    job_dir = JOBS / str(job_id)
    if not (OUTPUT / f"{job_id}.mp4").is_file() or is_post(job_id):
        raise RenderError(f"job {job_id} has no Reel")
    return job_dir


def search_audio(query: str | None) -> list[dict]:
    """Licensed music Instagram allows for third-party publishing; without a query, what is trending."""
    user, token = account()
    params = {"audio_type": "music", "user_id": user} | ({"search_query": query} if query else {})
    return [
        {"id": a["audio_id"], "title": a["title"], "artist": a["display_artist"], "duration_ms": a["duration_in_ms"]}
        for a in graph("GET", "ig_audio", token, **params)["audio"][:MAX_TRACKS]
    ]


def selected_audio(job_id: int) -> dict | None:
    path = reel_dir(job_id) / AUDIO_FILE
    return json.loads(path.read_text()) if path.is_file() else None


def choose_audio(job_id: int, audio_id: str | None) -> dict | None:
    path = reel_dir(job_id) / AUDIO_FILE
    if audio_id is None:
        path.unlink(missing_ok=True)
        return None
    user, token = account()
    # the id comes from a button: Instagram confirms the track exists and gives its name for the bot
    track = graph("GET", audio_id, token, user_id=user)
    chosen = {"id": audio_id, "title": track["title"], "artist": track["display_artist"]}
    path.write_text(json.dumps(chosen))
    return chosen


def wait_ready(container: str, token: str, deadline: float) -> None:
    """Instagram fetches and checks the media in the background; a container is published only when FINISHED."""
    while True:
        status = graph("GET", container, token, fields="status_code")["status_code"]
        if status == "FINISHED":
            return
        if status in ("ERROR", "EXPIRED"):
            raise RenderError(f"Instagram could not take the media: {status}")
        if time.monotonic() > deadline:
            raise RenderError("Instagram did not finish processing the media in 5 minutes")
        time.sleep(STATUS_POLL_SECONDS)


def publish(job_id: int, caption: str) -> dict:
    """A post's photos, or the job's Reel with its chosen track."""
    user, token = account()
    public_url = os.environ.get("PUBLIC_MEDIA_URL", "")
    if not public_url:
        raise RenderError("Instagram is not set up: PUBLIC_MEDIA_URL is needed in .env")
    published = JOBS / str(job_id) / PUBLISHED_FILE
    # a retried approval must not post the same photos twice
    if published.is_file():
        raise RenderError(f"job {job_id} is already published: {json.loads(published.read_text())['permalink']}")
    reel = not is_post(job_id)
    paths = [OUTPUT / f"{job_id}.mp4"] if reel else [Path(item["path"]) for item in items(job_id)]
    audio = selected_audio(job_id) if reel else None
    # one deadline for the whole post, so it ends before the bot stops waiting for the answer
    deadline = time.monotonic() + STATUS_WAIT_SECONDS
    PUBLIC.mkdir(exist_ok=True)
    names = []
    try:
        for path in paths:
            # unguessable and short-lived: the file is public only while Instagram fetches it
            names.append(secrets.token_urlsafe(24) + path.suffix)
            shutil.copyfile(path, PUBLIC / names[-1])
        urls = [f"{public_url.rstrip('/')}/{name}" for name in names]
        if reel:
            music = {"audio_configuration": json.dumps(
                {"audio_id": audio["id"], "audio_volume": AUDIO_VOLUME, "video_volume": VIDEO_VOLUME}
            )} if audio else {}
            container = graph(
                "POST", f"{user}/media", token, media_type="REELS", video_url=urls[0], caption=caption, **music
            )["id"]
        elif len(urls) == 1:
            container = graph("POST", f"{user}/media", token, image_url=urls[0], caption=caption)["id"]
        else:
            children = [graph("POST", f"{user}/media", token, image_url=url, is_carousel_item="true")["id"] for url in urls]
            for child in children:
                wait_ready(child, token, deadline)
            container = graph(
                "POST", f"{user}/media", token, media_type="CAROUSEL", children=",".join(children), caption=caption
            )["id"]
        wait_ready(container, token, deadline)
        media = graph("POST", f"{user}/media_publish", token, creation_id=container)["id"]
    finally:
        for name in names:
            (PUBLIC / name).unlink(missing_ok=True)
    published.write_text(json.dumps({"media_id": media, "permalink": None}))
    permalink = graph("GET", media, token, fields="permalink")["permalink"]
    published.write_text(json.dumps({"media_id": media, "permalink": permalink}))
    return {"media_id": media, "permalink": permalink}
