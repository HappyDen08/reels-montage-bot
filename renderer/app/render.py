import bisect
import functools
import itertools
import json
import logging
import re
import shutil
import statistics
import subprocess
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Annotated, Literal, NamedTuple

import yaml
from pydantic import AfterValidator, BaseModel, Field, ValidationError, model_validator

logger = logging.getLogger(__name__)

DATA = Path("/data")
JOBS = DATA / "jobs"
OUTPUT = DATA / "output"
TEMPLATES = DATA / "templates"

IMAGE_EXTS = {"jpg", "jpeg", "png", "webp"}
VIDEO_EXTS = {"mp4", "mov", "m4v", "webm"}

MAX_FILES = 30
MAX_FILE_BYTES = 500 * 1024 * 1024
MAX_CLIP_SECONDS = 60
MAX_TOTAL_SECONDS = 180
FFMPEG_TIMEOUT = 600

TEMPLATE_NAME = r"^[a-z0-9_-]{1,32}$"
BEAT_MIN_SECONDS = 3
BEAT_MAX_SECONDS = 15
BEAT_INTRO = 0.4
BEAT_OUTRO = 1.5
FINAL_TRANSITION = 0.5
SILENCE_DB = -45.0
SCENE_THRESHOLD = 0.05
ONSET_RISE_DB = 6

# segments are all-keyframe (-g 1) so they can be cut at any frame when joined
SEGMENT = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-g", "1", "-pix_fmt", "yuv420p"]
FINAL = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p"]
CUT_MARGIN = 0.001
ZOOM = 0.15
MOTIONS = {
    "static": ("1", "0", "0"),
    "zoom_in": (f"1+{ZOOM}*on/{{n}}", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"),
    "zoom_out": (f"1+{ZOOM}-{ZOOM}*on/{{n}}", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"),
    "pan": (f"1+{ZOOM}", "(iw-iw/zoom)*on/{n}", "(ih-ih/zoom)/2"),
}
XFADE = {
    "fade": "fade",
    "slide": "slideleft",
    "wipe": "diagbr",
    "reveal": "wiperight",
    "flash": "fadewhite",
    "blur": "hblur",
    "zoom": "zoomin",
    "circle": "circleopen",
}
BASES = {*XFADE, "cut", "whip", "flip", "split", "slider"}
OVERLAYS = ("leak", "glitch", "punch", "shake")  # applied in this order, on top of the base
# the model's montages are drawn by remotion, which has more effects than the ffmpeg joins of templates
MONTAGE_BASES = BASES | {"dip", "spin"}
MONTAGE_OVERLAYS = (*OVERLAYS, "flash", "rgb")
EFFECT_SECONDS = {
    "fade": 0.5, "slide": 0.3, "wipe": 0.4, "reveal": 0.5, "flash": 0.3, "blur": 0.3, "zoom": 0.4,
    "circle": 0.6, "cut": 0.3, "whip": 0.3, "flip": 0.6, "split": 1.2, "slider": 1.2,
    "leak": 0.6, "glitch": 0.3, "punch": 0.4, "shake": 0.4,
}
MONTAGE_FILE = "montage.json"
# not style.json: that is the trim of the example video, style.mp4
STYLE_FILE = "analysis.json"
# after the material, the first video is the one with the sound and the second the Reel to take ideas from
SOUND = "sound"
STYLE = "style"
READY = "ready"
BRIEF = "brief.txt"
MAX_MATERIAL = 12
CLIP_SHEET_FRAMES = 16
# draws the model's montages: their transitions, framing and texts go beyond what ffmpeg filters do well
REMOTION = "http://remotion:3000/render"
# clips are decoded in the page at about 8x the video's length; n8n waits 1800 s for the whole render
REMOTION_TIMEOUT = 1500
BEAT_PERIOD_RANGE = (0.3, 1.0)  # seconds per beat: 200 to 60 BPM
# where in its length an effect hits on screen; the rest hit in the middle
EFFECT_HIT = {"split": 0.15, "slider": 0.2}
MIN_SHOT = 0.1
STYLE_MAX_SECONDS = 20
STYLE_FPS = 8
STYLE_CUT_SCORE = 0.1


def check_transition(value: str) -> str:
    """'none', or effects joined with '+': at most one base and any overlays, e.g. flip+glitch+shake."""
    parts = value.split("+")
    if value == "none":
        return value
    if (
        len(set(parts)) != len(parts)
        or not set(parts) <= BASES | set(OVERLAYS)
        or sum(p in BASES for p in parts) > 1
    ):
        raise ValueError(f"transition {value!r}: use one of {sorted(BASES)} and/or {list(OVERLAYS)} joined with +")
    return value


Transition = Annotated[str, AfterValidator(check_transition)]


def effect_seconds(effect: str) -> float:
    return 0.0 if effect == "none" else max(EFFECT_SECONDS[p] for p in effect.split("+"))


def effect_hit(effect: str) -> float:
    """The fraction of an effect's length at which it hits on screen, and so lands on its beat."""
    return next((EFFECT_HIT[p] for p in effect.split("+") if p in EFFECT_HIT), 0.5)


class RenderError(Exception):
    pass


class Shot(BaseModel):
    photo: int = Field(ge=1, le=MAX_FILES)
    duration: float = Field(ge=0.05, le=15)
    transition: Transition = "none"
    transition_duration: float = Field(default=0.5, ge=0.1, le=2)


class Beat(BaseModel):
    source: Literal["cuts", "onsets"]
    min_gap: float = Field(default=0.4, ge=0.08, le=5)
    max_switches: int = Field(default=60, ge=1, le=60)
    transition: Transition = "none"
    transition_duration: float = Field(default=0.3, ge=0.1, le=2)
    final: Transition = "none"
    guide_audio: bool = True
    # the switches come from the model's montage: any material, and optionally a Reel to take ideas from
    by_model: bool = False


class Template(BaseModel):
    width: int = Field(ge=240, le=2160)
    height: int = Field(ge=240, le=3840)
    fps: int = Field(ge=15, le=60)
    photo_duration: float = Field(default=2, ge=0.5, le=15)
    motion: Literal["static", "zoom_in", "zoom_out", "pan"]
    transition: Transition = "none"
    transition_duration: float = Field(default=0.3, ge=0.1, le=2)
    clip_fit: Literal["pad", "blur"]
    music: str | None = None
    sequence: list[Shot] | None = Field(default=None, min_length=1, max_length=60)
    beat: Beat | None = None

    @model_validator(mode="after")
    def consistent(self):
        if self.transition != "none" and self.transition_duration * 2 >= self.photo_duration:
            raise ValueError("transition_duration must be less than half of photo_duration")
        if self.sequence and self.beat:
            raise ValueError("sequence and beat cannot be used together")
        if self.beat and self.beat.transition != "none" and self.beat.min_gap <= self.beat.transition_duration:
            raise ValueError("beat.min_gap must be greater than beat.transition_duration")
        return self

    @property
    def kind(self) -> str:
        if self.beat:
            return "beat"
        return "sequence" if self.sequence else "plain"


class View(BaseModel):
    """A view of a picture: zoom around (x, y) of it, turned by angle degrees."""

    zoom: float = Field(default=1, ge=1, le=4)
    x: float = Field(default=0.5, ge=0, le=1)
    y: float = Field(default=0.5, ge=0, le=1)
    angle: float = Field(default=0, ge=-45, le=45)


class Frame(View):
    """Framing of a shot: the view at its start, moving to the view `to` by its end."""

    to: View = View()


class Take(BaseModel):
    """What a shot of a montage shows: a material item, from where in it and how fast if it is a clip, and how."""

    item: int = Field(ge=1, le=MAX_MATERIAL)
    # checked against the clip's real length in take_problems
    clip_start: float = Field(default=0, ge=0)
    speed: float = Field(default=1, ge=0.25, le=2)
    # fill: the picture covers the screen, cropped; fit: the whole picture on a blurred copy of itself
    fit: Literal["fill", "fit"] = "fill"
    look: Literal["none", "bw", "contrast", "warm", "cool", "faded"] = "none"
    frame: Frame = Frame()


class Switch(Take):
    """A cut to the next shot, which shows the take."""

    time: float = Field(ge=0, le=BEAT_MAX_SECONDS)
    base: str
    overlays: list[str] = Field(default=[], max_length=len(MONTAGE_OVERLAYS))
    # ignored without an effect
    seconds: float = Field(default=0.3, ge=0, le=2)
    direction: Literal["left", "right", "up", "down"] = "left"

    @property
    def effect(self) -> str:
        base = "cut" if self.base == "none" and self.overlays else self.base
        return "+".join([base, *self.overlays])

    @model_validator(mode="after")
    def known(self):
        if (
            self.base not in MONTAGE_BASES | {"none"}
            or not set(self.overlays) <= set(MONTAGE_OVERLAYS)
            or len(set(self.overlays)) != len(self.overlays)
        ):
            raise ValueError(
                f"switch {self.effect!r}: base is none or one of {sorted(MONTAGE_BASES)}, "
                f"overlays are distinct ones of {list(MONTAGE_OVERLAYS)}"
            )
        if self.effect != "none" and self.seconds < 0.1:
            raise ValueError(f"switch {self.effect!r} needs seconds from 0.1 to 2")
        return self

    @property
    def length(self) -> float:
        return 0.0 if self.effect == "none" else self.seconds


class Text(BaseModel):
    text: str = Field(min_length=1, max_length=120)
    start: float = Field(ge=0, le=BEAT_MAX_SECONDS)
    end: float = Field(gt=0, le=BEAT_MAX_SECONDS)
    position: Literal["top", "middle", "bottom"] = "bottom"
    size: Literal["small", "medium", "large"] = "medium"

    @model_validator(mode="after")
    def readable(self):
        if self.end <= self.start:
            raise ValueError("text end must be after its start")
        if self.text.count("\n") > 3:
            raise ValueError("text has more than 4 lines")
        return self


class Montage(BaseModel):
    """Shots and switches chosen by the model for a beat template, in place of the template's own beat picking."""

    # kept in montage.json so the next variant knows which idea to move away from
    idea: str = Field(default="", max_length=2000)
    first: Take
    switches: list[Switch] = Field(min_length=1, max_length=60)
    texts: list[Text] = Field(default=[], max_length=10)


class Animation(BaseModel):
    """A Reel drawn by the model's own code, to repeat an example whose editing a Montage has no tools for."""

    idea: str = Field(default="", max_length=2000)
    code: str = Field(min_length=1, max_length=100_000)


NEEDS = {
    "beat": (
        "2 photos (ai: 1 to 12 photos and clips), then Material ready and a video with the sound "
        "(ai: optionally a second video to take ideas from)"
    ),
    "sequence": "exactly as many photos as its sequence uses and no videos",
    "plain": "at least one file",
}


def safe_path(base: Path, name: str) -> Path:
    path = (base / name).resolve()
    if not path.is_relative_to(base):
        raise RenderError(f"path is outside {base}")
    return path


def ext(path: Path) -> str:
    return path.suffix[1:].lower()


def media_files(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    return sorted(p for p in directory.iterdir() if ext(p) in IMAGE_EXTS | VIDEO_EXTS)


def run(args: list[str]) -> bytes:
    try:
        result = subprocess.run(args, capture_output=True, timeout=FFMPEG_TIMEOUT, check=False)
    except subprocess.TimeoutExpired:
        raise RenderError(f"{args[0]} timed out after {FFMPEG_TIMEOUT}s")
    if result.returncode != 0:
        raise RenderError(f"{args[0]} failed: {result.stderr.decode(errors='replace')[-500:]}")
    return result.stdout


def probe_duration(path: Path) -> float:
    out = run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)])
    return float(out.decode().strip())


def load_template(name: str) -> Template:
    path = safe_path(TEMPLATES, f"{name}.yaml")
    if not path.is_file():
        raise RenderError(f"template {name} not found")
    try:
        return Template.model_validate(yaml.safe_load(path.read_text()))
    except (yaml.YAMLError, ValidationError) as e:
        raise RenderError(f"invalid template {name}: {e}")


class Parts(NamedTuple):
    """A job's files: what the Reel is made of, the video with its sound and a Reel to take ideas from."""

    material: list[Path]
    sound: Path | None
    style: Path | None


def parts_of(directory: Path) -> Parts:
    files = media_files(directory)
    named = {f.stem: f for f in files if f.stem in (SOUND, STYLE)}
    return Parts([f for f in files if f.stem not in named], named.get(SOUND), named.get(STYLE))


def accepts(t: Template, parts: Parts) -> bool:
    photos = sum(ext(f) in IMAGE_EXTS for f in parts.material)
    clips = len(parts.material) - photos
    if t.beat:
        if t.beat.by_model:
            return parts.sound is not None and 1 <= len(parts.material) <= MAX_MATERIAL
        return parts.sound is not None and (photos, clips) == (2, 0)
    if t.sequence:
        return (photos, clips) == (max(shot.photo for shot in t.sequence), 0)
    return bool(parts.material)


def usable(t: Template, parts: Parts) -> bool:
    """accepts() and, for beat templates, a sound that actually yields switches."""
    if not accepts(t, parts):
        return False
    if t.beat:
        try:
            beat_switches(parts.sound, t.beat)
        except RenderError:
            return False
    return True


def brief_of(job_dir: Path) -> str | None:
    """The owner's wishes for the montage: captions sent with the videos."""
    return "\n".join(p.read_text() for p in sorted(job_dir.glob("*.txt"))) or None


def style_sheets(video: Path) -> tuple[list[bytes], list[float]]:
    """Frames of the video tiled 8x2, STYLE_FPS per second, and its hard cuts in seconds."""
    start, duration = trim_range(video)
    duration = min(duration, STYLE_MAX_SECONDS)
    with tempfile.TemporaryDirectory() as tmp:
        run([
            "ffmpeg", "-v", "error", "-ss", str(start), "-t", str(duration), "-i", str(video),
            "-vf", f"fps={STYLE_FPS},scale=192:-2,tile=8x2", "-q:v", "4", f"{tmp}/%02d.jpg",
        ])
        sheets = [p.read_bytes() for p in sorted(Path(tmp).glob("*.jpg"))]
    cuts = [
        round(time - start, 2) for time, score in scene_cuts(video)
        if score > STYLE_CUT_SCORE and start <= time <= start + duration
    ]
    return sheets, cuts


def compatible_templates(parts: Parts) -> dict[str, str]:
    result = {}
    for path in sorted(TEMPLATES.glob("*.yaml")):
        if not re.fullmatch(TEMPLATE_NAME, path.stem):
            continue
        try:
            t = load_template(path.stem)
        except RenderError as e:
            logger.warning("%s", e)
            continue
        if usable(t, parts):
            result[path.stem] = t.kind
    return result


# cached: every beat template of a listing analyses the same reference file
@functools.lru_cache(maxsize=8)
def audio_levels(src: Path) -> list[tuple[float, float]]:
    af = (
        "aresample=22050,asetnsamples=n=256:p=0,astats=metadata=1:reset=1,"
        "ametadata=print:key=lavfi.astats.Overall.RMS_level:file=-"
    )
    out = run(["ffmpeg", "-v", "error", "-i", str(src), "-vn", "-af", af, "-f", "null", "-"]).decode()
    times = re.findall(r"pts_time:([0-9.]+)", out)
    levels = re.findall(r"RMS_level=(\S+)", out)
    return [(float(time), max(float(db), -90.0)) for time, db in zip(times, levels)]


def rises(levels: list[tuple[float, float]]) -> list[float]:
    values = [db for _, db in levels]
    # strength of a hit = how much the level rose over the previous ~35 ms
    return [max(0.0, values[i] - min(values[max(0, i - 3) : i + 1])) for i in range(len(values))]


def onsets(levels: list[tuple[float, float]]) -> list[tuple[float, float]]:
    rise = rises(levels)
    threshold = statistics.median(rise) + ONSET_RISE_DB
    return [
        (levels[i][0], rise[i])
        for i in range(1, len(rise) - 1)
        if rise[i] >= threshold and rise[i - 1] <= rise[i] > rise[i + 1]
    ]


def beat_grid(levels: list[tuple[float, float]], start: float, length: float) -> tuple[float, list[dict]]:
    """The regular beat of the sound, as (seconds per beat, beats with times relative to start).

    The period is the strongest repeat of hits, refined together with the phase so the grid stays on
    the hits to the end of the track. Bars are not marked: on loudness alone their first beat is a guess.
    """
    hop = levels[1][0] - levels[0][0]
    lo = bisect.bisect_left([time for time, _ in levels], start)
    env = rises(levels)[lo : lo + int(length / hop)]
    if len(env) * hop < BEAT_MIN_SECONDS:
        raise RenderError("the reference has too little sound to find its beat")
    mean = statistics.fmean(env)
    centred = [v - mean for v in env]
    lags = range(round(BEAT_PERIOD_RANGE[0] / hop), round(BEAT_PERIOD_RANGE[1] / hop) + 1)
    lag = max(lags, key=lambda k: sum(a * b for a, b in zip(centred, centred[k:])))

    def on_grid(phase: int, period: float) -> list[tuple[int, float]]:
        points = itertools.takewhile(lambda j: j < len(env), (round(phase + k * period) for k in itertools.count()))
        return [(j, max(env[max(0, j - 2) : j + 3])) for j in points]

    phase, period = max(
        ((phase, lag + step / 10) for step in range(-10, 11) for phase in range(lag)),
        key=lambda grid: statistics.fmean(s for _, s in on_grid(*grid)),
    )
    return period * hop, [
        {"n": i + 1, "time": round(levels[lo + j][0] - start, 2), "strength": s}
        for i, (j, s) in enumerate(on_grid(phase, period))
    ]


@functools.lru_cache(maxsize=8)
def scene_cuts(src: Path) -> list[tuple[float, float]]:
    vf = f"select='gt(scene,{SCENE_THRESHOLD})',metadata=print:file=-"
    out = run(["ffmpeg", "-v", "error", "-i", str(src), "-an", "-vf", vf, "-f", "null", "-"]).decode()
    times = re.findall(r"pts_time:([0-9.]+)", out)
    scores = re.findall(r"scene_score=([0-9.]+)", out)
    return [(float(time), float(score)) for time, score in zip(times, scores)]


def reference_span(reference: Path, levels: list[tuple[float, float]]) -> tuple[float, float]:
    """Where the trend sound starts in the recording and how much of it to use."""
    end = probe_duration(reference)
    trim = reference.with_suffix(".json")
    if trim.is_file():
        data = json.loads(trim.read_text())
        start, end = float(data["start"]), min(float(data["end"]), end)
    else:
        start = next((time for time, db in levels if db > SILENCE_DB), None)
        if start is None:
            raise RenderError("the reference video has no sound")
    length = min(end - start, BEAT_MAX_SECONDS)
    if length < BEAT_MIN_SECONDS:
        raise RenderError(f"the reference has less than {BEAT_MIN_SECONDS}s after its sound starts")
    return start, length


def pick_switches(marks: list[tuple[float, float]], beat: Beat, length: float) -> list[tuple[float, str, float]]:
    """Switches as (start time, transition, its length).

    Strongest marks first, at least min_gap apart; an odd count, so the video ends on the after photo.
    """
    soft = beat.transition_duration if beat.transition != "none" else 0.0
    window = [m for m in marks if BEAT_INTRO + soft <= m[0] <= length - BEAT_OUTRO]
    picked: list[float] = []
    for time, _ in sorted(window, key=lambda m: -m[1]):
        if len(picked) < beat.max_switches and all(abs(time - p) >= beat.min_gap for p in picked):
            picked.append(time)
    if not picked:
        raise RenderError(f"no {beat.source} found in the reference")
    picked.sort()
    if len(picked) % 2 == 0:
        picked.pop()
    # a soft transition is centred on its beat
    switches = [(time - soft / 2, beat.transition, soft) for time in picked]
    if beat.final != "none":
        switches[-1] = (picked[-1], beat.final, FINAL_TRANSITION)
    return switches


def beat_switches(reference: Path, beat: Beat) -> tuple[list[tuple[float, str, float]], float, float]:
    levels = audio_levels(reference)
    start, length = reference_span(reference, levels)
    marks = scene_cuts(reference) if beat.source == "cuts" else onsets(levels)
    return pick_switches([(time - start, strength) for time, strength in marks], beat, length), start, length


def montage_switches(montage: Montage, length: float) -> tuple[list[tuple[float, str, float]], list[str]]:
    """The model's switches in pick_switches' format, and why they overlap or leave the usable span."""
    switches, problems = [], []
    # unlike picked beats, the model may open with an effect right away (a split, a reveal)
    free_from = MIN_SHOT
    for s in montage.switches:
        seconds = s.length
        begin = s.time - seconds * effect_hit(s.effect)
        if begin < free_from or s.time > length - BEAT_OUTRO:
            problems.append(
                f"switch at {s.time}s ({s.effect}, {seconds}s long, starts {s.time - begin:.2f}s before its time) "
                f"must start at {free_from:.2f}s or later and happen at {length - BEAT_OUTRO:.2f}s or earlier"
            )
        switches.append((begin, s.effect, seconds))
        free_from = begin + seconds + MIN_SHOT
    problems += [f"text {x.text!r} ends at {x.end}s, after the video ({length:.2f}s)" for x in montage.texts if x.end > length]
    return switches, problems


def take_problems(shots: list[tuple], material: list[Path]) -> list[str]:
    """Why shots of a montage cannot be cut from the clips they name."""
    problems = []
    for src, duration, _, _, take in shots:
        if ext(src) in VIDEO_EXTS:
            seconds = trim_range(src)[1]
            if take.clip_start + duration * take.speed > seconds + MIN_SHOT:
                problems.append(
                    f"item {material.index(src) + 1} is a {seconds:.2f}s clip: a {duration:.2f}s shot "
                    f"at speed {take.speed} from {take.clip_start}s runs past its end"
                )
    return problems


def beat_candidates(job_dir: Path) -> dict:
    """What the model picks a montage from: the beat grid of the sound, relative to its start."""
    reference = parts_of(job_dir).sound
    levels = audio_levels(reference)
    start, length = reference_span(reference, levels)
    first, last = MIN_SHOT, length - BEAT_OUTRO
    period, grid = beat_grid(levels, start, length)
    beats = [b for b in grid if first <= b["time"] <= last]
    strongest = max((b["strength"] for b in beats), default=0) or 1.0
    beats = [{**b, "strength": round(b["strength"] / strongest, 2)} for b in beats]
    previous, style = job_dir / MONTAGE_FILE, job_dir / STYLE_FILE
    return {
        "length": round(length, 2),
        # where in the video with the music the montage's sound begins: the owner picks the same part in Instagram
        "sound_start": round(start, 1),
        "first": round(first, 2),
        "last": round(last, 2),
        "beat_seconds": round(period, 3),
        "beats": beats,
        "previous": json.loads(previous.read_text()) if previous.is_file() else None,
        "style": json.loads(style.read_text()) if style.is_file() else None,
        "brief": brief_of(job_dir),
    }


def beat_shots(
    takes: list[tuple[Path, Take | None]],
    switches: list[tuple[float, str, float]],
    length: float,
    fps: int,
) -> list[tuple]:
    """Shots between the switches; takes[i] is (source, the model's take or None) of shot i."""
    # whole frames only, otherwise rounding of each shot accumulates into drift from the beat
    bounds = [round(x * fps) / fps for x in (0.0, *(time for time, _, _ in switches), length)]
    shots = []
    for i in range(len(bounds) - 1):
        name, duration = switches[i - 1][1:] if i else ("none", 0.0)
        # the outgoing shot runs on under a soft transition
        overlap = switches[i][2] if i < len(switches) else 0.0
        shots.append((takes[i][0], bounds[i + 1] - bounds[i] + overlap, name, duration, takes[i][1]))
    return shots


def plan(
    t: Template, name: str, parts: Parts, montage: Montage | None = None
) -> tuple[list[tuple], list[str] | None]:
    """Shots as (source, segment length, transition into it, transition length, the model's take or None)
    and the audio input args."""
    if not accepts(t, parts):
        raise RenderError(f"template {name} needs {NEEDS[t.kind]}")
    if bool(montage) != bool(t.beat and t.beat.by_model):
        raise RenderError(f"template {name} {'needs' if not montage else 'cannot take'} a montage")
    audio = None
    if t.music:
        music = safe_path(TEMPLATES, t.music)
        if not music.is_file():
            raise RenderError(f"music file {t.music} not found")
        audio = ["-stream_loop", "-1", "-i", str(music)]
    files = parts.material
    if t.beat:
        reference = parts.sound
        if montage:
            start, length = reference_span(reference, audio_levels(reference))
            switches, problems = montage_switches(montage, length)
            takes_of = [montage.first, *montage.switches]
            problems += [f"there is no item {k.item}" for k in takes_of if k.item > len(files)]
            if problems:
                raise RenderError("montage rejected: " + "; ".join(problems))
            takes = [(files[k.item - 1], k) for k in takes_of]
            shots = beat_shots(takes, switches, length, t.fps)
            if problems := take_problems(shots, files):
                raise RenderError("montage rejected: " + "; ".join(problems))
        else:
            switches, start, length = beat_switches(reference, t.beat)
            shots = beat_shots([(files[i % 2], None) for i in range(len(switches) + 1)], switches, length, t.fps)
        if t.beat.guide_audio and not audio:
            audio = ["-ss", f"{start:.3f}", "-i", str(reference)]
        return shots, audio
    if t.sequence:
        return [
            (files[s.photo - 1], s.duration, s.transition, s.transition_duration, None) for s in t.sequence
        ], audio
    return [(f, t.photo_duration, t.transition, t.transition_duration, None) for f in files], audio


def probe_size(path: Path) -> tuple[int, int]:
    out = run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height", "-of", "csv=p=0", str(path)])
    width, height = out.decode().split()[0].split(",")[:2]
    return int(width), int(height)


def photo_segment(src: Path, dst: Path, t: Template, duration: float) -> None:
    frames = round(duration * t.fps)
    # 2x supersampling: zoompan rounds crop offsets to whole pixels, which jitters at 1x
    w, h = t.width * 2, t.height * 2
    zoom, x, y = (expr.format(n=frames) for expr in MOTIONS[t.motion])
    vf = (
        f"scale={w}:{h}:force_original_aspect_ratio=increase:out_range=tv,crop={w}:{h},"
        f"zoompan=z='{zoom}':x='{x}':y='{y}':d={frames}:s={t.width}x{t.height}:fps={t.fps},"
        "setsar=1,format=yuv420p"
    )
    run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vf", vf, "-frames:v", str(frames), "-an", *SEGMENT, str(dst)])


def trim_range(src: Path) -> tuple[float, float]:
    """Start and length of a video, narrowed by the trim sent with it (a caption like 5-12)."""
    start, duration = 0.0, probe_duration(src)
    trim = src.with_suffix(".json")
    if trim.is_file():
        data = json.loads(trim.read_text())
        start = float(data["start"])
        duration = min(float(data["end"]), duration) - start
    if duration <= 0:
        raise RenderError(f"{src.name}: trim range is outside the clip")
    return start, duration


def clip_fit(t: Template) -> str:
    w, h = t.width, t.height
    if t.clip_fit == "pad":
        return f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2"
    return (
        f"split[a][b];[a]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},boxblur=20:5[bg];"
        f"[b]scale={w}:{h}:force_original_aspect_ratio=decrease[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2"
    )


def clip_segment(src: Path, dst: Path, t: Template) -> None:
    start, duration = trim_range(src)
    if duration > MAX_CLIP_SECONDS:
        raise RenderError(f"{src.name}: clip is {duration:.0f}s, max is {MAX_CLIP_SECONDS}s; send it with a caption like 5-12")
    run([
        "ffmpeg", "-y", "-v", "error", "-ss", str(start), "-t", str(duration), "-i", str(src),
        "-vf", f"{clip_fit(t)},fps={t.fps},setsar=1", "-an", *SEGMENT, str(dst),
    ])


def clip_part(src: Path, dst: Path, t: Template, offset: float, duration: float, speed: float) -> None:
    """duration seconds of a clip played at speed from offset seconds into its trimmed range, exactly as many frames."""
    start, _ = trim_range(src)
    # take_problems allows a shot to run up to MIN_SHOT past the clip's end: its last frame holds
    pad = f"tpad=stop_mode=clone:stop_duration={MIN_SHOT * 2}"
    run([
        "ffmpeg", "-y", "-v", "error", "-ss", f"{start + offset:.3f}", "-i", str(src),
        "-vf", f"setpts=PTS/{speed},fps={t.fps},setsar=1,{pad}", "-frames:v", str(round(duration * t.fps)),
        "-an", *SEGMENT, str(dst),
    ])


def clip_sheet(src: Path) -> tuple[bytes, float]:
    """Frames of a clip tiled 4x4, at most CLIP_SHEET_FRAMES over its trimmed range, and their rate per second."""
    start, duration = trim_range(src)
    fps = min(2.0, CLIP_SHEET_FRAMES / duration)
    sheet = run([
        "ffmpeg", "-v", "error", "-ss", str(start), "-t", str(duration), "-i", str(src),
        "-vf", f"fps={fps},scale=192:-2,tile=4x4", "-frames:v", "1", "-q:v", "4",
        "-f", "image2pipe", "-c:v", "mjpeg", "pipe:1",
    ])
    return sheet, fps


def peak(progress: str, hit: float) -> str:
    """0 at both ends of a join, 1 at its hit, where the beat is."""
    return f"max(0,if(lt({progress},{hit}),({progress})/{hit},(1-({progress}))/{1 - hit}))"


def flip_corners(theta: str, far: str) -> str:
    """Perspective corners of a card turned by theta around its vertical axis; the far edge shrinks."""
    half = f"max(W/2*cos({theta}),2)"
    dy = f"H*0.12*sin({theta})"
    left, right = f"W/2-{half}", f"W/2+{half}"
    top = {"left": (dy, "0"), "right": ("0", dy)}[far]
    return (
        f"x0='{left}':y0='{top[0]}':x1='{right}':y1='{top[1]}':"
        f"x2='{left}':y2='H-{top[0]}':x3='{right}':y3='H-{top[1]}':sense=destination:eval=frame"
    )


def base_filter(name: str, d: float, t: Template) -> str:
    """Filtergraph turning [0:v] into [1:v] within d seconds."""
    if name in XFADE:
        return f"[0:v][1:v]xfade=transition={XFADE[name]}:duration={d}:offset=0"
    n = round(d * t.fps)
    # xfade's P runs from 1 to 0, so this is a hard cut in the middle of the join
    cut = f"xfade=transition=custom:expr='if(gt(P,0.5),A,B)':duration={d}:offset=0"
    if name == "cut":
        return f"[0:v][1:v]{cut}"
    if name == "whip":
        return (
            f"[0:v][1:v]xfade=transition=slideleft:duration={d}:offset=0,"
            f"avgblur=sizeX=60:sizeY=1:enable='between(n,{round(n * 0.15)},{round(n * 0.85)})'"
        )
    if name in ("split", "slider"):
        p = "(1-P)"
        if name == "split":
            # the after photo takes the top-left half along the diagonal, holds, then the rest dissolves into it
            edge = f"min({p}/0.15,1)*0.5"
            expr = f"if(lt((X/W+Y/H)/2,{edge}),B,A+(B-A)*max(0,({p}-0.7)/0.3))"
        else:
            # a before/after slider: a white line moves to the middle, holds, then sweeps off to the right
            pos = f"if(lt({p},0.2),{p}/0.2*0.5,if(lt({p},0.7),0.5,0.5+({p}-0.7)/0.3*0.52))"
            expr = f"if(lt(abs(X-W*{pos}),3),255,if(lt(X,W*{pos}),B,A))"
        # RGB: every plane has full resolution, so X and Y mean the same pixel in all of them
        return (
            f"[0:v]format=gbrp[a];[1:v]format=gbrp[b];"
            f"[a][b]xfade=transition=custom:expr='{expr}':duration={d}:offset=0,format=yuv420p"
        )
    if name == "flip":
        out = f"min(2*in/{n},1)*PI/2"
        back = f"min(2-2*in/{n},1)*PI/2"
        # perspective repeats edge pixels outside the card; a black edge makes that background black
        edge = "drawbox=x=0:y=0:w=iw:h=ih:color=black:t=2"
        return (
            f"[0:v]{edge},perspective={flip_corners(out, 'right')}[a];"
            f"[1:v]{edge},perspective={flip_corners(back, 'left')}[b];[a][b]{cut}"
        )
    raise RenderError(f"unknown base transition {name}")


def overlay_filter(name: str, d: float, hit: float, t: Template) -> str:
    """Filters applied to the joined frames; strongest at the join's hit."""
    if name == "leak":
        k = peak(f"T/{d}", hit)
        glow = f"{k}*exp(-pow((X-W*(1.4*T/{d}-0.2))/(W*0.35),2)-pow((Y-H*0.4)/(H*0.8),2))"
        return (
            "format=gbrp,"
            f"geq=r='min(255,r(X,Y)+255*{glow})':g='min(255,g(X,Y)+170*{glow})':b='min(255,b(X,Y)+60*{glow})',"
            "format=yuv420p"
        )
    if name == "glitch":
        k = peak(f"T/{d}", hit)
        band = "floor(Y/64)"
        shift = f"{k}*140*sin({band}*12.9898+N*78.233)*gt(sin({band}*4.13+N*1.7),0.3)"
        split = f"{k}*30"
        return (
            "format=gbrp,"
            f"geq=r='r(X+{shift}+{split},Y)':g='g(X+{shift},Y)':b='b(X+{shift}-{split},Y)',format=yuv420p"
        )
    if name == "punch":
        n = round(d * t.fps)
        return (
            f"zoompan=z='1+0.25*{peak(f'in/{n}', hit)}':x='iw/2-iw/zoom/2':y='ih/2-ih/zoom/2'"
            f":d=1:s={t.width}x{t.height}:fps={t.fps},tmix=frames=3"
        )
    if name == "shake":
        k = peak(f"t/{d}", hit)
        w, h = round(t.width * 1.08 / 2) * 2, round(t.height * 1.08 / 2) * 2
        return f"scale={w}:{h},crop={t.width}:{t.height}:x='(iw-ow)/2+{k}*40*sin(t*71)':y='(ih-oh)/2+{k}*70*cos(t*53)'"
    raise RenderError(f"unknown overlay {name}")


def transition_filter(effect: str, d: float, t: Template) -> str:
    """Filtergraph for one join: its base transition (a hard cut if none is named), then its overlays."""
    parts = effect.split("+")
    base = next((p for p in parts if p in BASES), "cut")
    # overlays animate over the join's own time, which must start at 0
    graph = [f"{base_filter(base, d, t)},setpts=PTS-STARTPTS"]
    graph += [overlay_filter(name, d, effect_hit(effect), t) for name in OVERLAYS if name in parts]
    return ",".join(graph)


def concat(
    segments: list[Path],
    durations: list[float],
    transitions: list[tuple[str, float]],
    t: Template,
    audio: list[str] | None,
    dst: Path,
) -> float:
    """Join the segments; transitions[i] is the (name, length) of the join between segments i and i + 1.

    Each soft join is rendered as its own short clip from two inputs, then all pieces are read one
    after another. An xfade chain over all segments holds their frames in memory and gets killed.
    """
    entries = []
    head = 0.0
    total = sum(durations)
    for i, segment in enumerate(segments):
        name, length = transitions[i] if i < len(transitions) else ("none", 0.0)
        if name == "none":
            length = 0.0
        tail = durations[i] - length
        if tail <= head:
            raise RenderError("a shot is shorter than its transitions")
        entry = f"file '{segment}'\n"
        if head or length:
            entry += f"inpoint {head + CUT_MARGIN:.3f}\noutpoint {tail - CUT_MARGIN:.3f}\nduration {tail - head:.3f}\n"
        entries.append(entry)
        if length:
            joint = dst.with_name(f"join{i:03d}.mp4")
            run([
                "ffmpeg", "-y", "-v", "error", "-ss", f"{tail - CUT_MARGIN:.3f}", "-i", str(segment),
                "-t", f"{length:.3f}", "-i", str(segments[i + 1]),
                "-filter_complex", transition_filter(name, length, t),
                "-t", f"{length:.3f}", *SEGMENT, str(joint),
            ])
            entries.append(f"file '{joint}'\n")
            total -= length
        head = length
    playlist = dst.with_name("playlist.txt")
    playlist.write_text("".join(entries))
    args = ["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(playlist)]
    if audio:
        args += audio
        args += ["-filter_complex", f"[1:a]afade=t=out:st={max(total - 1, 0):.3f}:d=1[a]"]
        sound = "[a]"
    else:
        args += ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"]
        sound = "1:a"
    args += [
        "-map", "0:v", "-map", sound, "-t", f"{total:.3f}", *FINAL, "-r", str(t.fps),
        "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(dst),
    ]
    run(args)
    return total


def remotion_render(
    t: Template, shots: list[tuple], audio: list[str] | None, texts: list[Text], pieces: Path, dst: Path
) -> float:
    """Draw a model's montage with the remotion service into dst; its length in seconds.

    Each clip shot is cut into pieces, a directory under JOBS that the service can read, so the page
    fetches and decodes only that shot, and one that runs a little past its clip's end holds the last frame.
    """
    if not audio or audio[0] != "-ss":
        raise RenderError("a montage plays the track it is cut to; its template cannot set music")
    props_shots, at = [], 0
    for i, (src, duration, transition, tdur, take) in enumerate(shots):
        tframes = round(tdur * t.fps) if transition != "none" else 0
        # a transition overlaps the end of the previous shot
        at -= tframes
        shot = {
            "src": str(src.relative_to(JOBS)), "from": at, "frames": round(duration * t.fps),
            "kind": "photo" if ext(src) in IMAGE_EXTS else "clip", "transition": transition, "tframes": tframes,
            "hit": effect_hit(transition), "frame": take.frame.model_dump(), "fit": take.fit, "look": take.look,
            "direction": take.direction if isinstance(take, Switch) else None,
        }
        if shot["kind"] == "clip":
            piece = pieces / f"{i:03d}.mp4"
            clip_part(src, piece, t, take.clip_start, duration, take.speed)
            src = piece
            shot["src"] = str(piece.relative_to(JOBS))
        shot["size"] = probe_size(src)
        props_shots.append(shot)
        at += shot["frames"]
    if at / t.fps > MAX_TOTAL_SECONDS:
        raise RenderError(f"video would be {at / t.fps:.0f}s, max is {MAX_TOTAL_SECONDS}s")
    props = {
        "fps": t.fps, "width": t.width, "height": t.height, "total": at,
        "audio": str(Path(audio[3]).relative_to(JOBS)), "audioStart": float(audio[1]),
        "texts": [x.model_dump() for x in texts], "shots": props_shots,
    }
    draw(props, dst)
    return at / t.fps


def draw(props: dict, dst: Path) -> None:
    """Have the remotion service draw a video into dst."""
    body = json.dumps({"props": props, "output": str(dst.relative_to(OUTPUT))}).encode()
    request = urllib.request.Request(REMOTION, body, {"content-type": "application/json"})
    try:
        urllib.request.urlopen(request, timeout=REMOTION_TIMEOUT).close()
    except urllib.error.HTTPError as e:
        raise RenderError(f"remotion failed: {json.loads(e.read()).get('detail')}") from e
    except OSError as e:
        # it ran out of time, or the container died while drawing
        raise RenderError(f"remotion did not finish the video: {e}") from e


def animation_item(src: Path, i: int, t: Template, pieces: Path) -> dict:
    """A light copy of a photo or clip for the model's code, which may keep all of them on the screen at once."""
    photo = ext(src) in IMAGE_EXTS
    piece = pieces / f"{i:03d}.{'jpg' if photo else 'mp4'}"
    # twice the video's height for photos, so a close-up stays sharp; clips are only as large as the video
    side = t.height * (2 if photo else 1)
    scale = f"scale='trunc(iw*min(1,{side}/max(iw,ih))/2)*2':'trunc(ih*min(1,{side}/max(iw,ih))/2)*2'"
    if photo:
        run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-frames:v", "1", "-vf", scale, "-q:v", "2", str(piece)])
        seconds = 0.0
    else:
        start, duration = trim_range(src)
        seconds = min(duration, MAX_CLIP_SECONDS)
        run([
            "ffmpeg", "-y", "-v", "error", "-ss", f"{start:.3f}", "-t", f"{seconds:.3f}", "-i", str(src),
            "-vf", f"{scale},fps={t.fps},setsar=1", "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
            "-g", str(t.fps // 2), "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(piece),
        ])
    width, height = probe_size(piece)
    return {
        "src": str(piece.relative_to(JOBS)), "kind": "photo" if photo else "clip",
        "width": width, "height": height, "seconds": round(seconds, 2),
    }


def render_animation(job_id: int, template_name: str, animation: Animation) -> tuple[Path, float]:
    t = load_template(template_name)
    job_dir = safe_path(JOBS, str(job_id))
    parts = parts_of(job_dir)
    if not (t.beat and t.beat.by_model and accepts(t, parts)):
        raise RenderError(f"template {template_name} cannot take an animation of these files")
    start, length = reference_span(parts.sound, audio_levels(parts.sound))
    total = round(length * t.fps)
    output, result = OUTPUT / f"{job_id}.mp4", OUTPUT / f"{job_id}.render.mp4"
    OUTPUT.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=job_dir) as tmp:
        items = [animation_item(f, i, t, Path(tmp)) for i, f in enumerate(parts.material)]
        draw({
            "fps": t.fps, "width": t.width, "height": t.height, "total": total,
            "audio": str(parts.sound.relative_to(JOBS)), "audioStart": round(start, 3),
            "items": items, "code": animation.code,
        }, result)
    result.replace(output)
    (job_dir / MONTAGE_FILE).write_text(animation.model_dump_json())
    return output, total / t.fps


def render(job_id: int, template_name: str, montage: Montage | None = None) -> tuple[Path, float]:
    t = load_template(template_name)
    job_dir = safe_path(JOBS, str(job_id))
    files = media_files(job_dir)
    if not files:
        raise RenderError(f"job {job_id} has no media files")
    if len(files) > MAX_FILES:
        raise RenderError(f"job has {len(files)} files, max is {MAX_FILES}")
    for f in files:
        if f.stat().st_size > MAX_FILE_BYTES:
            raise RenderError(f"{f.name} is larger than {MAX_FILE_BYTES // 1024 // 1024} MB")
    shots, audio = plan(t, template_name, parts_of(job_dir), montage)

    output = OUTPUT / f"{job_id}.mp4"
    OUTPUT.mkdir(exist_ok=True)
    if montage:
        # rendered next to the output, so the previous variant stays whole until the new one is done
        result = OUTPUT / f"{job_id}.render.mp4"
        with tempfile.TemporaryDirectory(dir=job_dir) as pieces:
            total = remotion_render(t, shots, audio, montage.texts, Path(pieces), result)
        result.replace(output)
        # shown to the model next time, so the next variant differs from this one
        (job_dir / MONTAGE_FILE).write_text(montage.model_dump_json())
        return output, total
    with tempfile.TemporaryDirectory() as tmp:
        segments = []
        for i, (src, duration, *_) in enumerate(shots):
            segment = Path(tmp) / f"{i:03d}.mp4"
            if ext(src) in IMAGE_EXTS:
                photo_segment(src, segment, t, duration)
            else:
                clip_segment(src, segment, t)
            segments.append(segment)
        durations = [probe_duration(s) for s in segments]
        if sum(durations) > MAX_TOTAL_SECONDS:
            raise RenderError(f"video would be {sum(durations):.0f}s, max is {MAX_TOTAL_SECONDS}s")
        result = Path(tmp) / "out.mp4"
        transitions = [(name, duration) for _, _, name, duration, _ in shots[1:]]
        total = concat(segments, durations, transitions, t, audio, result)
        shutil.move(result, output)
    return output, total


def preview_jpeg(src: Path, at: float = 0.0) -> bytes:
    """The frame at `at` seconds of a video, or the photo itself."""
    # any -ss, even 0, makes ffmpeg skip the only frame of a jpeg
    seek = ["-ss", f"{at:.2f}"] if at else []
    return run([
        "ffmpeg", "-v", "error", *seek, "-i", str(src), "-frames:v", "1", "-vf", "scale='min(1024,iw)':-2",
        "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "4", "pipe:1",
    ])
