"""Подготовка голосовых и кружков с ffmpeg."""
import os
import re
import subprocess
import sys
from pathlib import Path

from .config import persona_file

MEDIA_DIR = Path(os.environ.get("MEDIA_DIR") or persona_file("media")).resolve()
MEDIA_CACHE = MEDIA_DIR / ".cache"


def _ffprobe_duration(path: Path) -> float:
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                            "-of", "default=nw=1:nk=1", str(path)], capture_output=True, text=True, timeout=30)
        return max(0.0, float(r.stdout.strip() or 0))
    except Exception:  # noqa: BLE001
        return 0.0


def _cached_convert(src: Path, suffix: str, args: list[str]) -> Path | None:
    """ffmpeg-конвертация с кэшем в MEDIA_DIR/.cache (пересобирается, если исходник новее)."""
    MEDIA_CACHE.mkdir(parents=True, exist_ok=True)
    key = re.sub(r"[^\w.-]+", "_", src.relative_to(MEDIA_DIR).as_posix())
    out = MEDIA_CACHE / f"{key}{suffix}"
    if out.exists() and out.stat().st_mtime >= src.stat().st_mtime:
        return out
    try:
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(src), *args, str(out)],
                       check=True, capture_output=True, timeout=300)
        return out
    except Exception as exc:  # noqa: BLE001
        print(f"[медиа] ffmpeg не смог {src.name}: {exc}", file=sys.stderr)
        out.unlink(missing_ok=True)
        return None


def _waveform(path: Path) -> bytes | None:
    """Волна голосового (100 столбиков по 5 бит), как рисует сам Telegram."""
    from telethon.utils import encode_waveform  # noqa: PLC0415
    try:
        pcm = subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(path), "-ac", "1",
                              "-ar", "8000", "-f", "s16le", "-"], capture_output=True, check=True, timeout=60).stdout
    except Exception:  # noqa: BLE001
        return None
    import array  # noqa: PLC0415
    samples = array.array("h", pcm[: len(pcm) // 2 * 2])
    if not samples:
        return None
    n = 100
    step = max(1, len(samples) // n)
    peaks = [max((abs(x) for x in samples[i * step:(i + 1) * step]), default=0) for i in range(n)]
    top = max(peaks) or 1
    return encode_waveform(bytes(min(31, p * 31 // top) for p in peaks))


def _audio_codec(path: Path) -> str:
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                            "stream=codec_name", "-of", "default=nw=1:nk=1", str(path)],
                           capture_output=True, text=True, timeout=30)
        return r.stdout.strip().lower()
    except Exception:  # noqa: BLE001
        return ""


def _prepare_voice(src: Path) -> tuple[Path, float, bytes | None] | None:
    # голосовое в Telegram — это Opus в OGG; .ogg с Vorbis внутри тоже перекодируем
    native = src.suffix.lower() in (".ogg", ".oga", ".opus") and _audio_codec(src) == "opus"
    path = src if native else _cached_convert(
        src, ".ogg", ["-vn", "-ac", "1", "-c:a", "libopus", "-b:a", "48k", "-application", "voip"])
    if not path:
        return None
    return path, _ffprobe_duration(path), _waveform(path)


def _prepare_round(src: Path) -> tuple[Path, float] | None:
    # кружок — квадратное видео до 640px и до 60 сек: обрезаем по центру
    path = _cached_convert(src, ".mp4", [
        "-t", "60", "-vf", "crop='min(iw,ih)':'min(iw,ih)',scale=384:384,setsar=1",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "64k", "-movflags", "+faststart"])
    if not path:
        return None
    return path, _ffprobe_duration(path)


