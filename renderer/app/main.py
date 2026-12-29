import base64
import json
import logging
import os
import secrets
import shutil
import threading
import time
from contextlib import asynccontextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path

from app import post, render
from app.render import (
    BRIEF,
    DATA,
    IMAGE_EXTS,
    JOBS,
    MAX_FILE_BYTES,
    MAX_FILES,
    OUTPUT,
    READY,
    SOUND,
    STYLE,
    TEMPLATE_NAME,
    VIDEO_EXTS,
    media_files,
    parts_of,
    safe_path,
)
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

INBOX = DATA / "inbox"
# what the bot sends: a fresh name for every send of an output
SENT = OUTPUT / "sent"
TG_FILES = DATA / "tg"
MAX_PREVIEWS = 4
MAX_LISTED_OUTPUTS = 10
MAX_BRIEF = 4000
# a beat template whose switches come from the model (the montage in /render), not from the template
AI_TEMPLATE = "ai"
# marks a job whose Reel is a finished video the owner sent, published as it is
OWN_VIDEO_FILE = "own_video"
LOG_FILE = DATA / "logs" / "renderer.log"
OWN_VIDEO_PREVIEWS = (0.1, 0.35, 0.6, 0.85)  # fractions of its length

logger = logging.getLogger(__name__)
def log_to_file():
    """Requests, rejections and errors also go to data/logs, which outlives the container and its logs."""
    LOG_FILE.parent.mkdir(exist_ok=True)
    handler = RotatingFileHandler(LOG_FILE, maxBytes=5_000_000, backupCount=3)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    for name in ("app", "uvicorn", "uvicorn.access"):
        logging.getLogger(name).addHandler(handler)
    logging.getLogger("app").setLevel(logging.INFO)


@asynccontextmanager
async def lifespan(_: FastAPI):
    log_to_file()
    yield


app = FastAPI(lifespan=lifespan)
render_lock = threading.Lock()
# files of an album arrive at once; which one becomes the sound must not race
inbox_lock = threading.Lock()
# a Publish pressed again after the bot gave up waiting must find the first one finished, not post a second time
publish_lock = threading.Lock()


class IncomingFile(BaseModel):
    message_id: int = Field(ge=0, lt=10**12)
    src: str
    ext: str
    start: float | None = Field(default=None, ge=0)
    end: float | None = Field(default=None, gt=0)
    # Telegram limits captions to 1024 characters
    brief: str | None = Field(default=None, max_length=1024)


class Ready(BaseModel):
    message_id: int = Field(ge=0, lt=10**12)


class Brief(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_BRIEF)


class JobFiles(BaseModel):
    job_id: int = Field(gt=0)
    chat_id: int


class PhotoFit(BaseModel):
    fit: post.Fit


class AudioChoice(BaseModel):
    # None goes back to the Reel's own sound
    audio_id: str | None = Field(pattern=r"^\d{1,20}$")


class Publish(BaseModel):
    caption: str = Field(min_length=1, max_length=post.MAX_CAPTION)


class RenderRequest(BaseModel):
    job_id: int = Field(gt=0)
    template: str = Field(pattern=TEMPLATE_NAME)
    montage: render.Montage | None = None
    animation: render.Animation | None = None


@app.exception_handler(render.RenderError)
def render_error(request: Request, exc: render.RenderError):
    logger.warning("%s %s: %s", request.method, request.url.path, exc)
    return JSONResponse(status_code=422, content={"detail": str(exc)})


@app.exception_handler(StarletteHTTPException)
async def http_error(request: Request, exc: StarletteHTTPException):
    # the bot shows only a short reason; this says which request was turned down and why
    logger.warning("%s %s: %s %s", request.method, request.url.path, exc.status_code, exc.detail)
    return await http_exception_handler(request, exc)


@app.exception_handler(RequestValidationError)
def validation_error(request: Request, exc: RequestValidationError):
    logger.warning("%s %s: %s", request.method, request.url.path, exc.errors())
    return JSONResponse(status_code=422, content={"detail": jsonable_encoder(exc.errors())})


def current_dir(chat_id: int):
    return INBOX / str(chat_id) / "current"


def add_brief(target: Path, text: str) -> None:
    """The owner's wishes for this Reel: what to write on it and how to edit it; captions of videos add to it."""
    path = target / BRIEF
    brief = (path.read_text() + "\n" if path.is_file() else "") + text
    if len(brief) > MAX_BRIEF:
        raise HTTPException(409, f"текст для цього відео перевищить {MAX_BRIEF} символів")
    path.write_text(brief)


@app.post("/inbox/{chat_id}/files", status_code=201)
def add_file(chat_id: int, body: IncomingFile):
    ext = body.ext.lower()
    if ext not in IMAGE_EXTS | VIDEO_EXTS:
        raise HTTPException(422, f"цей тип файлу не підтримується: {ext}")
    src = safe_path(TG_FILES, body.src)
    if not src.is_file():
        raise HTTPException(422, "файл не знайдено")
    if src.stat().st_size > MAX_FILE_BYTES:
        raise HTTPException(413, "файл завеликий")
    target = current_dir(chat_id)
    with inbox_lock:
        parts = parts_of(target)
        ready = int((target / READY).read_text()) if (target / READY).is_file() else None
        # big files are still downloading when the button after them is handled: the order of the messages decides,
        # and a photo is material anyway, as the sound and the example are videos
        late = ready is not None and (body.message_id < ready or ext in IMAGE_EXTS)
        if ready is None or late:
            role = "material"
            if len(parts.material) >= MAX_FILES:
                raise HTTPException(409, f"уже є {MAX_FILES} файлів, це максимум")
        elif parts.sound is None:
            role = SOUND
        elif parts.style is None:
            role = STYLE
        else:
            raise HTTPException(409, "музика і приклад уже є; надішли текст або натисни Монтувати")
        trim = ext in VIDEO_EXTS and body.start is not None and body.end is not None
        if trim and body.end <= body.start:
            raise HTTPException(422, "кінець обрізки має бути більшим за початок")
        stem = f"{body.message_id:012d}" if role == "material" else role
        target.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, target / f"{stem}.{ext}")
        if trim:
            (target / f"{stem}.json").write_text(json.dumps({"start": body.start, "end": body.end}))
        if ext in VIDEO_EXTS and body.brief:
            add_brief(target, body.brief)
        seconds = render.probe_duration(target / f"{stem}.{ext}") if ext in VIDEO_EXTS else None
        count = len(parts_of(target).material)
        return {"role": role, "late": late, "seconds": seconds and round(seconds, 1), "count": count}


@app.post("/inbox/{chat_id}/ready")
def material_ready(chat_id: int, body: Ready):
    """Videos sent after this message are the one with the sound, then a Reel to take ideas from."""
    target = current_dir(chat_id)
    material = parts_of(target).material
    if not material:
        raise HTTPException(409, "матеріалу ще немає: спершу надішли фото або відео")
    if not (target / READY).is_file():
        (target / READY).write_text(str(body.message_id))
    photos = sum(render.ext(f) in IMAGE_EXTS for f in material)
    return {"photos": photos, "clips": len(material) - photos}


@app.post("/inbox/{chat_id}/brief", status_code=201)
def add_text(chat_id: int, body: Brief):
    """Wishes for what comes of the inbox: the text on a Reel, or who to tag and what to say in a post."""
    target = current_dir(chat_id)
    target.mkdir(parents=True, exist_ok=True)
    with inbox_lock:
        add_brief(target, body.text)
    return {"chat_id": chat_id}


def own_video_problem(directory: Path) -> str | None:
    """Why the files in an inbox or a job cannot be a finished Reel."""
    parts = parts_of(directory)
    if parts.sound or parts.style or (directory / READY).is_file():
        return "зараз зібраний матеріал для монтажу; спершу надішли /clear"
    if len(parts.material) != 1 or render.ext(parts.material[0]) not in VIDEO_EXTS:
        return "потрібне рівно одне відео"
    return None


@app.get("/inbox/{chat_id}")
def inbox_count(chat_id: int):
    parts = parts_of(current_dir(chat_id))
    return {
        "count": len(parts.material),
        "templates": list(render.compatible_templates(parts)),
        "post_problem": post.post_problem(current_dir(chat_id)),
        "own_video_problem": own_video_problem(current_dir(chat_id)),
    }


@app.delete("/inbox/{chat_id}", status_code=204)
def clear_inbox(chat_id: int):
    target = current_dir(chat_id)
    if target.is_dir():
        shutil.rmtree(target)


@app.post("/jobs", status_code=201)
def create_job_files(body: JobFiles):
    src = current_dir(body.chat_id)
    dst = JOBS / str(body.job_id)
    if not media_files(src):
        raise HTTPException(409, "no files in inbox")
    if dst.exists():
        raise HTTPException(409, f"job {body.job_id} already has files")
    JOBS.mkdir(exist_ok=True)
    shutil.move(src, dst)
    return {"job_id": body.job_id, "files": len(media_files(dst))}


@app.post("/render")
def render_job(body: RenderRequest):
    with render_lock:
        if body.animation:
            output, duration = render.render_animation(body.job_id, body.template, body.animation)
        else:
            output, duration = render.render(body.job_id, body.template, body.montage)
    return {"job_id": body.job_id, "output_path": str(output), "duration": round(duration, 2)}


@app.get("/jobs/{job_id}/beats")
def job_beats(job_id: int):
    if parts_of(JOBS / str(job_id)).sound is None:
        raise HTTPException(409, "job has no video with the sound")
    return {"job_id": job_id, **render.beat_candidates(JOBS / str(job_id))}


@app.get("/jobs/{job_id}/material")
def job_material(job_id: int):
    """What the model builds a montage from: previews of the material, and frame sheets of its clips and the example."""
    parts, items = parts_of(JOBS / str(job_id)), []
    for i, f in enumerate(parts.material[: render.MAX_MATERIAL], start=1):
        if render.ext(f) in IMAGE_EXTS:
            items.append({"item": i, "kind": "photo", "image": base64.b64encode(render.preview_jpeg(f)).decode()})
        else:
            sheet, fps = render.clip_sheet(f)
            seconds = render.trim_range(f)[1]
            items.append({
                "item": i, "kind": "clip", "seconds": round(seconds, 2), "sheet_fps": round(fps, 3),
                "image": base64.b64encode(sheet).decode(),
            })
    if not items:
        raise HTTPException(404, f"job {job_id} has no material")
    sheets, cuts = render.style_sheets(parts.style) if parts.style else ([], [])
    return {"job_id": job_id, "items": items, "example": [base64.b64encode(s).decode() for s in sheets], "cuts": cuts}


class StyleTransition(BaseModel):
    # the model sees only the first STYLE_MAX_SECONDS, but may still place a change a little past them
    time: float = Field(ge=0, le=render.MAX_TOTAL_SECONDS)
    looks_like: str = Field(max_length=1000)


class Style(BaseModel):
    """The model's reading of the Reel whose editing to copy; stored so each next variant reuses it."""

    idea: str = Field(max_length=4000)
    # absent in the analyses saved before it was asked for
    layout: str = Field(default="", max_length=4000)
    pacing: str = Field(max_length=2000)
    transitions: list[StyleTransition] = Field(max_length=100)
    not_reproducible: str = Field(max_length=2000)


@app.get("/jobs/{job_id}/style")
def job_style(job_id: int):
    """Frame sheets of the video to copy the editing of, while it still needs to be analysed."""
    job_dir = JOBS / str(job_id)
    video = parts_of(job_dir).style
    if video is None or (job_dir / render.STYLE_FILE).is_file():
        return {"job_id": job_id, "needed": False}
    sheets, cuts = render.style_sheets(video)
    return {
        "job_id": job_id,
        "needed": True,
        "sheets": [base64.b64encode(sheet).decode() for sheet in sheets],
        "cuts": cuts,
        "brief": render.brief_of(job_dir),
    }


@app.put("/jobs/{job_id}/style")
def save_style(job_id: int, body: Style):
    job_dir = JOBS / str(job_id)
    if not job_dir.is_dir():
        raise HTTPException(404, f"job {job_id} not found")
    (job_dir / render.STYLE_FILE).write_text(body.model_dump_json())
    return {"job_id": job_id}


@app.get("/jobs/{job_id}/templates/next")
def next_template(job_id: int, after: str = Query(pattern=TEMPLATE_NAME)):
    # the next variant of a montage by the model is a new montage by the model
    if after == AI_TEMPLATE:
        return {"template": AI_TEMPLATE}
    kind = render.load_template(after).kind
    fitting = render.compatible_templates(parts_of(JOBS / str(job_id)))
    names = [name for name, k in fitting.items() if k == kind and name != AI_TEMPLATE]
    if not names:
        raise HTTPException(409, "no variant fits this job")
    return {"template": ([name for name in names if name > after] or names)[0]}


@app.post("/reels/{job_id}/prepare")
def prepare_own_video(job_id: int):
    """The owner's finished video becomes the job's Reel as it is."""
    job_dir = JOBS / str(job_id)
    if problem := own_video_problem(job_dir):
        raise HTTPException(409, problem)
    OUTPUT.mkdir(exist_ok=True)
    # the streams as they are, in the mp4 the bot and Instagram take: a phone sends .mov as often as .mp4
    render.run([
        "ffmpeg", "-y", "-v", "error", "-i", str(parts_of(job_dir).material[0]), "-map", "0:v:0", "-map", "0:a:0?",
        "-c", "copy", "-movflags", "+faststart", str(OUTPUT / f"{job_id}.mp4"),
    ])
    (job_dir / OWN_VIDEO_FILE).touch()
    return {"job_id": job_id}


@app.get("/jobs/{job_id}/previews")
def job_previews(job_id: int):
    job_dir = JOBS / str(job_id)
    files = parts_of(job_dir).material
    if not files:
        raise HTTPException(404, f"job {job_id} has no material")
    if (job_dir / OWN_VIDEO_FILE).is_file():
        seconds = render.probe_duration(files[0])
        frames = [render.preview_jpeg(files[0], seconds * k) for k in OWN_VIDEO_PREVIEWS]
        return {
            "job_id": job_id, "images": [base64.b64encode(f).decode() for f in frames], "post": False,
            "own_video": True, "brief": render.brief_of(job_dir),
        }
    images = [f for f in files if render.ext(f) in IMAGE_EXTS] or files
    encoded = [base64.b64encode(render.preview_jpeg(f)).decode() for f in images[:MAX_PREVIEWS]]
    if not post.is_post(job_id):
        return {"job_id": job_id, "images": encoded, "post": False}
    return {
        "job_id": job_id, "images": encoded, "post": True,
        "brief": render.brief_of(JOBS / str(job_id)), "items": post.items(job_id),
    }


@app.post("/posts/{job_id}/prepare")
def prepare_post(job_id: int):
    with render_lock:
        return {"job_id": job_id, "items": post.prepare(job_id)}


@app.put("/posts/{job_id}/photos/{n}")
def fit_photo(job_id: int, n: int, body: PhotoFit):
    with render_lock:
        return {"job_id": job_id, "items": post.refit(job_id, n, body.fit)}


@app.get("/jobs/{job_id}/audio")
def reel_audio(job_id: int, q: str | None = Query(None, min_length=1, max_length=100)):
    """The track chosen for the Reel and up to five to choose from: found by q, or trending."""
    return {"job_id": job_id, "selected": post.selected_audio(job_id), "tracks": post.search_audio(q)}


@app.put("/jobs/{job_id}/audio")
def choose_reel_audio(job_id: int, body: AudioChoice):
    return {"job_id": job_id, "selected": post.choose_audio(job_id, body.audio_id)}


@app.post("/jobs/{job_id}/publish")
def publish_job(job_id: int, body: Publish):
    with publish_lock:
        return {"job_id": job_id, **post.publish(job_id, body.caption)}


@app.get("/outputs")
def list_outputs():
    job_ids = sorted((int(p.stem) for p in OUTPUT.glob("*.mp4") if p.stem.isdigit()), reverse=True)
    return {
        "outputs": [
            {"job_id": i, "size_mb": round((OUTPUT / f"{i}.mp4").stat().st_size / 1e6, 1)}
            for i in job_ids[:MAX_LISTED_OUTPUTS]
        ]
    }


def remove_copies(job_id: int) -> None:
    for copy in SENT.glob(f"{job_id}-*.mp4"):
        copy.unlink()


@app.post("/outputs/{job_id}/copies", status_code=201)
def copy_output(job_id: int):
    """The video under a name it never had: given a path it sent before, the local Bot API can send the old upload,
    so a new variant would arrive as the previous one."""
    path = OUTPUT / f"{job_id}.mp4"
    if not path.is_file():
        raise HTTPException(404, f"video {job_id} not found")
    SENT.mkdir(exist_ok=True)
    remove_copies(job_id)
    copy = SENT / f"{job_id}-{secrets.token_hex(6)}.mp4"
    # a hard link: no second copy of the bytes, and it keeps this version even after the next render replaces the output
    os.link(path, copy)
    return {"job_id": job_id, "path": str(copy)}


@app.delete("/outputs/{job_id}", status_code=204)
def delete_output(job_id: int):
    path = OUTPUT / f"{job_id}.mp4"
    if not path.is_file():
        raise HTTPException(404, f"video {job_id} not found")
    path.unlink()
    remove_copies(job_id)


@app.delete("/jobs")
def delete_inactive_jobs(inactive_days: int = Query(ge=1, le=365)):
    """Jobs whose files nobody touched for inactive_days, with their videos; their ids, to mark them expired."""
    limit = time.time() - inactive_days * 86400
    removed = []
    for job_dir in JOBS.iterdir() if JOBS.is_dir() else []:
        if not job_dir.name.isdigit():
            continue
        job_id = int(job_dir.name)
        output = OUTPUT / f"{job_id}.mp4"
        # a render or a choice of music writes into the job or its output, so a job in use is never old
        touched = [job_dir, *job_dir.iterdir(), *([output] if output.is_file() else [])]
        if max(p.stat().st_mtime for p in touched) > limit:
            continue
        shutil.rmtree(job_dir)
        output.unlink(missing_ok=True)
        remove_copies(job_id)
        photos = post.POSTS / str(job_id)
        if photos.is_dir():
            shutil.rmtree(photos)
        removed.append(job_id)
    logger.info("deleted jobs inactive for %s days: %s", inactive_days, removed)
    return {"removed": sorted(removed)}
