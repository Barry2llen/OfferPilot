"""Local, bounded reads of chat media. Never follow nested media URLs."""

import io
import wave
from collections.abc import Iterator
from fractions import Fraction
from math import ceil
from pathlib import Path
from struct import unpack
from typing import Any

import av
from av import AudioStream, VideoStream
from av.container import InputContainer
from av.error import FFmpegError
from PIL import Image, ImageOps

MEDIA_TYPES = {
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".ogg": "audio/ogg",
    ".flac": "audio/flac",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
    ".mkv": "video/x-matroska",
}
_FORMATS = {
    ".m4a": "mov",
    ".mp4": "mov",
    ".mov": "mov",
    ".webm": "matroska",
    ".mkv": "matroska",
}
IMAGE_TYPES = {".png", ".jpg", ".jpeg"}
MAX_MEDIA_BYTES = 512 << 20
MAX_PIXELS = 4_000_000
MAX_MS = {"audio": 180000, "video": 30000}
_RATE = 16000
_VIDEO_TRANSPOSES = {
    90: Image.Transpose.ROTATE_90,
    180: Image.Transpose.ROTATE_180,
    270: Image.Transpose.ROTATE_270,
}


def _open(path: Path) -> InputContainer:
    suffix = path.suffix.lower()
    # Do not let the demuxer scan a large, undeclared tail as RIFF chunks.
    if suffix == ".wav":
        with path.open("rb") as file:
            header = file.read(12)
        declared = int.from_bytes(header[4:8], "little")
        if (
            header.startswith(b"RIFF")
            and declared not in (0, 0xFFFFFFFF)
            and declared + 9 < path.stat().st_size
        ):
            raise ValueError("invalid_media")
    return av.open(
        str(path),
        mode="r",
        timeout=(10.0, 10.0),
        format=_FORMATS.get(suffix, suffix[1:]),
        options={"protocol_whitelist": "file", "enable_drefs": "0", "threads": "2"},
    )


def _packet_duration_ms(
    source: InputContainer, stream: AudioStream | VideoStream, *, validate: bool
) -> int:
    time_base = stream.time_base
    if time_base is None:
        raise ValueError("invalid_media")

    last_end = None
    decoded = not validate
    for packet in source.demux(stream):
        timestamp = packet.pts if packet.pts is not None else packet.dts
        if timestamp is not None:
            end = timestamp + max(packet.duration or 0, 1)
            last_end = end if last_end is None else max(last_end, end)
        if not decoded:
            decoded = bool(packet.decode())
    if last_end is None or not decoded:
        raise ValueError("invalid_media")
    return ceil(last_end * time_base * 1000 - Fraction(source.start_time or 0, 1000))


def _duration_ms(
    source: InputContainer, stream: AudioStream | VideoStream, *, validate: bool
) -> int:
    if source.duration and source.duration > 0:
        duration = (source.duration + 999) // 1000
    elif stream.duration and stream.duration > 0 and stream.time_base:
        end = (stream.start_time or 0) + stream.duration
        duration = ceil(
            end * stream.time_base * 1000 - Fraction(source.start_time or 0, 1000)
        )
    else:
        # A completed streaming WebM may have timestamps but no duration metadata.
        return _packet_duration_ms(source, stream, validate=validate)

    # A container can advertise a track without any decodable samples.
    if validate and next(source.decode(stream), None) is None:
        raise ValueError("invalid_media")
    return duration


def inspect_media(path: Path, *, validate: bool = False) -> dict[str, Any]:
    try:
        return _inspect_media(path, validate=validate)
    except FFmpegError as error:
        raise ValueError("invalid_media") from error


def _inspect_media(path: Path, *, validate: bool) -> dict[str, Any]:
    suffix = path.suffix.lower()
    if suffix in IMAGE_TYPES:
        with Image.open(path, formats=["PNG", "JPEG"]) as im:
            w, h = im.size
            if validate:
                if im.format != ("PNG" if suffix == ".png" else "JPEG"):
                    raise ValueError("invalid_media")
                im.load()
            if im.getexif().get(274, 1) in (5, 6, 7, 8):
                w, h = h, w
            return dict(kind="image", width=w, height=h, max_pixels=MAX_PIXELS)
    kind = "audio" if MEDIA_TYPES[suffix].startswith("audio/") else "video"
    with _open(path) as source:
        stream = source.streams.best(kind)
        if (
            not isinstance(stream, (AudioStream, VideoStream))
            or not stream.codec_context
            or not stream.codec_context.codec
        ):
            raise ValueError("invalid_media")
        if kind == "video" and (
            not isinstance(stream, VideoStream)
            or stream.codec_context.width * stream.codec_context.height > 33_554_432
        ):
            raise ValueError("invalid_media")
        duration = _duration_ms(source, stream, validate=validate)
        if duration <= 0:
            raise ValueError("invalid_media")
        return dict(kind=kind, duration_ms=duration, max_ms=MAX_MS[kind])


def _frames(
    source: InputContainer, stream: Any, start: int, end: int
) -> Iterator[tuple[int, Any]]:
    origin = source.start_time or 0
    if start:
        source.seek(origin + max(0, start - 1000) * 1000)
    for frame in source.decode(stream):
        if frame.pts is None or not frame.time_base:
            continue
        ms = round(frame.pts * frame.time_base * 1000 - origin / 1000)
        if ms >= end:
            break
        yield ms, frame


def _audio(path: Path, start: int, end: int) -> bytes:
    # Preserve the original timeline including gaps and audio offsets in movies.
    pcm = bytearray((end - start) * _RATE * 2 // 1000)
    found = False
    with _open(path) as source:
        stream = source.streams.best("audio")
        if stream is None:
            return b""
        resampler = av.AudioResampler(format="s16", layout="mono", rate=_RATE)

        def copy(frame: av.AudioFrame) -> None:
            nonlocal found
            offset = (
                round(
                    (frame.time or 0) * _RATE - (source.start_time or 0) * _RATE / 1e6
                )
                - start * _RATE // 1000
            )
            left = max(0, -offset)
            right = min(frame.samples, len(pcm) // 2 - offset)
            if left < right:
                pcm[(offset + left) * 2 : (offset + right) * 2] = bytes(
                    frame.planes[0]
                )[2 * left : 2 * right]
                found = True

        for _, frame in _frames(source, stream, start, end):
            for sample in resampler.resample(frame):
                copy(sample)
        for sample in resampler.resample(None):
            copy(sample)
    return bytes(pcm) if found else b""


def _video(path: Path, start: int, end: int, pcm: bytes) -> bytes:
    output = io.BytesIO()
    with _open(path) as source, av.open(output, "w", format="mp4") as dest:
        stream = source.streams.best("video")
        if not isinstance(stream, VideoStream):
            raise ValueError("invalid_media")
        ratio = min(
            1, 1280 / max(stream.codec_context.width, stream.codec_context.height)
        )
        width = max(2, int(stream.codec_context.width * ratio) // 2 * 2)
        height = max(2, int(stream.codec_context.height * ratio) // 2 * 2)
        video = dest.add_stream("libx264", rate=30)
        video.codec_context.width = width
        video.codec_context.height = height
        video.codec_context.pix_fmt = "yuv420p"
        video.codec_context.time_base = Fraction(1, 1000)
        # Keep packets in display order so we can set the last frame's duration.
        video.codec_context.max_b_frames = 0
        video.codec_context.options = {
            "preset": "veryfast",
            "crf": "24",
            "maxrate": "1800k",
            "bufsize": "1800k",
            "threads": "2",
        }
        audio = dest.add_stream("aac", rate=_RATE) if pcm else None
        if audio:
            audio.codec_context.layout = "mono"

        def clip_frames() -> Iterator[tuple[int, av.VideoFrame]]:
            previous = None
            for ms, frame in _frames(source, stream, start, end):
                if ms <= start:
                    previous = frame
                    continue
                if previous is not None:
                    yield 0, previous
                    previous = None
                yield ms - start, frame
            if previous is not None:
                yield 0, previous

        last = -100
        pending = None
        transpose = None
        for relative, frame in clip_frames():
            # The first frame may be a hold from before the cut. Its remaining
            # display time can be shorter than one frame at the output rate.
            if last > 0 and relative - last < 32:
                continue
            if last < 0 and (display := frame.side_data.get("DISPLAYMATRIX")):
                matrix = unpack("=9i", bytes(display))
                if matrix[0] * matrix[4] > matrix[1] * matrix[3]:
                    transpose = _VIDEO_TRANSPOSES.get(frame.rotation % 360)
                # Normalize phone rotations for consumers that ignore metadata.
                # Preserve other transforms, such as reflection, in the MP4.
                if transpose in (Image.Transpose.ROTATE_90, Image.Transpose.ROTATE_270):
                    video.codec_context.width, video.codec_context.height = (
                        height,
                        width,
                    )
                elif transpose is None:
                    video.set_display_matrix(matrix)
            if transpose is None:
                image = frame.reformat(width=width, height=height, format="yuv420p")
            else:
                rgb = frame.reformat(width=width, height=height).to_image()
                image = av.VideoFrame.from_image(rgb.transpose(transpose))
            last = relative
            image.pts = last
            image.time_base = Fraction(1, 1000)
            for packet in video.encode(image):
                if pending is not None:
                    dest.mux(pending)
                pending = packet
        if last < 0:
            raise ValueError("empty_range")
        for packet in video.encode(None):
            if pending is not None:
                dest.mux(pending)
            pending = packet
        if pending is not None:
            pending.duration = end - start - last
            dest.mux(pending)
        if audio:
            for pos in range(0, len(pcm), 2048):
                chunk = pcm[pos : pos + 2048]
                sample = av.AudioFrame(
                    format="s16", layout="mono", samples=len(chunk) // 2
                )
                sample.planes[0].update(chunk)
                sample.sample_rate = _RATE
                sample.pts = pos // 2
                sample.time_base = Fraction(1, _RATE)
                dest.mux(audio.encode(sample))
            dest.mux(audio.encode(None))
    return output.getvalue()


def read_media(path: Path, info: dict[str, Any]) -> tuple[str, bytes]:
    output = io.BytesIO()
    if info["kind"] == "image":
        x, y, w, h = info["region"]
        with Image.open(path, formats=["PNG", "JPEG"]) as im:
            crop = ImageOps.exif_transpose(im).crop((x, y, x + w, y + h))
            if crop.mode == "CMYK":
                crop = crop.convert("RGB")
            if "transparency" in crop.info:
                crop = crop.convert("RGBA")
            crop.info.clear()
            crop.save(output, "PNG")
        return "image/png", output.getvalue()
    start, end = info["start_ms"], info["end_ms"]
    try:
        pcm = _audio(path, start, end)
        if info["kind"] == "video":
            return "video/mp4", _video(path, start, end, pcm)
    except FFmpegError as error:
        raise ValueError("invalid_media") from error
    if not pcm:
        raise ValueError("empty_range")
    with wave.open(output, "wb") as wav:
        wav.setparams((1, 2, _RATE, 0, "NONE", ""))
        wav.writeframes(pcm)
    return "audio/wav", output.getvalue()


__all__ = [
    "MEDIA_TYPES",
    "IMAGE_TYPES",
    "MAX_MEDIA_BYTES",
    "inspect_media",
    "read_media",
]
