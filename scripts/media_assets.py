"""Encode article images while preserving the evidence useful for reading."""
from __future__ import annotations

import io
import struct
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from PIL import Image


VISUAL_EDGE = 960
MAX_ANIMATION_PIXELS = 44_000_000
IMAGE_EXTENSIONS = {"JPEG": ".jpg", "PNG": ".png", "GIF": ".gif", "WEBP": ".webp", "AVIF": ".avif"}
VIDEO_EXTENSIONS = {".mp4", ".m4v", ".mov", ".webm"}
AUDIO_EXTENSIONS = {".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wav"}


def webp(frame, *, lossless=True, **kwargs):
    buffer = io.BytesIO()
    frame.save(buffer, format="WEBP", lossless=lossless, quality=74,
               method=4, exact=True, **kwargs)
    return buffer.getvalue()


def picture_metadata(im):
    return {key: im.info[key] for key in ("icc_profile", "exif", "xmp") if im.info.get(key)}


def encode_still(im, data, ext, visual):
    if im.mode not in {"1", "L", "LA", "P", "RGB", "RGBA"}:
        return ext, data, "original-fallback"
    if ext == ".png" and data[24] > 8:
        return ext, data, "original-fallback"
    if "gamma" in im.info and not im.info.get("icc_profile") and abs(im.info["gamma"] - 0.45455) > 0.007:
        return ext, data, "original-fallback"
    frame = im.convert("RGBA" if "A" in im.mode or "transparency" in im.info else "RGB")
    if visual:
        frame.thumbnail((VISUAL_EDGE, VISUAL_EDGE), Image.Resampling.LANCZOS)
    metadata = picture_metadata(im)
    converted = webp(frame, lossless=not visual, **metadata)
    if len(converted) >= len(data):
        return ext, data, "already-compact"
    with Image.open(io.BytesIO(converted)) as check:
        if check.size != frame.size or any(check.info.get(key) != value for key, value in metadata.items()):
            return ext, data, "original-fallback"
        if not visual and frame.tobytes() != check.convert(frame.mode).tobytes():
            return ext, data, "original-fallback"
    return ".webp", converted, "webp-visual" if visual else "webp-lossless"


def animation_frames(im, indexes, *, shrink=False):
    for i in indexes:
        im.seek(i)
        frame = im.convert("RGBA")
        if shrink:
            frame.thumbnail((VISUAL_EDGE, VISUAL_EDGE), Image.Resampling.LANCZOS)
        yield frame


def animation_keyframes(im, data):
    indexes = sorted({0, im.n_frames // 2, im.n_frames - 1})
    frames = [(i, webp(frame, **picture_metadata(im)))
              for i, frame in zip(indexes, animation_frames(im, indexes))]
    if sum(len(blob) for _, blob in frames) >= len(data):
        frames = [frames[len(frames) // 2]]
    unique = {}
    for index, blob in frames:
        unique.setdefault(blob, index)
    return [(".webp", blob, index + 1) for blob, index in unique.items()]


def compact_animation(im, data, ext):
    w, h = im.size
    scale = min(1, VISUAL_EDGE / max(w, h))
    if im.n_frames * max(1, round(w * scale)) * max(1, round(h * scale)) > MAX_ANIMATION_PIXELS:
        return None
    frames, durations = [], []
    loop = im.info.get("loop", 1)
    metadata = picture_metadata(im)
    for frame in animation_frames(im, range(im.n_frames), shrink=True):
        frames.append(frame)
        durations.append(im.info.get("duration", 0))
    if any(duration <= 0 for duration in durations):
        return None
    converted = webp(frames[0], save_all=True, append_images=frames[1:],
                     duration=durations, loop=loop, **metadata)
    with Image.open(io.BytesIO(converted)) as check:
        if not check.is_animated or check.n_frames != len(frames) or check.info.get("loop") != loop:
            return None
        if any(check.info.get(key) != value for key, value in metadata.items()):
            return None
        for i, (original, duration) in enumerate(zip(frames, durations)):
            check.seek(i)
            check.load()
            if check.info.get("duration") != duration or check.convert("RGBA").tobytes() != original.tobytes():
                return None
    if len(converted) >= len(data):
        return (ext, data, None) if max(w, h) <= VISUAL_EDGE else None
    return ".webp", converted, None


def prepare_image(data, decision, *, original_images=False, original_gifs=False):
    """Return input format, frame count, derivative assets, and transformation."""
    with Image.open(io.BytesIO(data)) as check:
        ext = IMAGE_EXTENSIONS[check.format]
        check.verify()
    with Image.open(io.BytesIO(data)) as im:
        frame_count = getattr(im, "n_frames", 1)
        if frame_count == 1:
            if original_images or (original_gifs and ext == ".gif"):
                return ext, frame_count, [(ext, data, None)], "original"
            out_ext, blob, method = encode_still(im, data, ext, decision == "visual")
            return ext, frame_count, [(out_ext, blob, None)], method
        if original_gifs:
            return ext, frame_count, [(ext, data, None)], "original-animation"
        if decision == "animate":
            animated = compact_animation(im, data, ext)
            if animated:
                method = "webp-animation" if animated[1] != data else "already-compact-animation"
                return ext, frame_count, [animated], method
        return ext, frame_count, animation_keyframes(im, data), "webp-keyframes"


def media_extension(data, src, kind):
    """Identify common file containers; a page or streaming playlist is not a local asset."""
    suffix = PurePosixPath(urlsplit(src).path).suffix.lower()
    if len(data) >= 16 and data[4:8] == b"ftyp" and 16 <= struct.unpack_from(">I", data)[0] <= len(data):
        if kind == "audio":
            return ".m4a" if suffix in {".m4a", ".mp4"} or data[8:12] == b"M4A " else None
        if kind == "video" and data[8:12] != b"M4A ":
            return suffix if suffix in {".mp4", ".m4v", ".mov"} else ".mp4"
    if kind == "video" and data.startswith(b"\x1a\x45\xdf\xa3") and suffix == ".webm":
        return ".webm"
    if kind != "audio":
        return None
    if data.startswith(b"OggS") and b"OpusHead" in data[:400]:
        return ".opus" if suffix == ".opus" else ".ogg"
    if data.startswith(b"OggS") and b"vorbis" in data[:400]:
        return ".ogg"
    if len(data) >= 44 and data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return ".wav"
    if suffix == ".mp3" and (data.startswith(b"ID3") or (len(data) > 4 and data[0] == 255 and data[1] & 0xe0 == 0xe0)):
        return ".mp3"
    if suffix == ".aac" and len(data) > 7 and data[0] == 255 and data[1] & 0xf6 == 0xf0:
        return ".aac"
    return None
