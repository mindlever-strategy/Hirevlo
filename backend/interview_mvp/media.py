"""Bounded server-side decoding of candidate assessment media."""

import io
import os
import shutil
import subprocess
import wave

from PIL import Image, UnidentifiedImageError

from .database import WorkflowError


def valid_jpeg(image, max_bytes):
    if not 0 < len(image) <= max_bytes:
        return False
    try:
        # Only the JPEG decoder may read an upload; Pillow would otherwise try every format it knows.
        with Image.open(io.BytesIO(image), formats=("JPEG",)) as decoded:
            if decoded.format != "JPEG" or decoded.width * decoded.height > 12_000_000:
                return False
            decoded.verify()
        with Image.open(io.BytesIO(image), formats=("JPEG",)) as decoded:
            decoded.load()
        return True
    except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError):
        return False


FORMATS = {"audio/webm": ("matroska", b"\x1a\x45\xdf\xa3"),
           "audio/ogg": ("ogg", b"OggS"), "audio/mp4": ("mov", None)}


def ffmpeg_path():
    """The recording decoder: an installed ffmpeg, otherwise the copy that comes with the imageio-ffmpeg package.
    None when neither is there, and then no browser recording can be saved."""
    installed = shutil.which("ffmpeg")
    if installed:
        return installed
    try:
        from imageio_ffmpeg import get_ffmpeg_exe

        bundled = get_ffmpeg_exe()
    except (ImportError, RuntimeError, OSError):
        return None
    return bundled if os.path.isfile(bundled) else None


def recording_decoder_problem():
    """Why voice rounds cannot work here, or None."""
    if ffmpeg_path() is None:
        return "Voice answers cannot be saved: ffmpeg is missing. Install the packages in requirements.txt, or ffmpeg itself."
    return None


def decoded_duration_ms(mime, audio, maximum_seconds):
    """Measure the actual decoded audio. Cap decoding to just over the permitted duration."""
    if mime in {"audio/wav", "audio/x-wav"}:
        try:
            with wave.open(io.BytesIO(audio), "rb") as recording:
                frame_bytes = recording.getnchannels() * recording.getsampwidth()
                sample_rate = recording.getframerate()
                frames = recording.getnframes()
                if sample_rate <= 0 or not 1 <= recording.getnchannels() <= 8 or frames <= 0:
                    raise ValueError("invalid audio format")
                if frames > maximum_seconds * sample_rate or len(recording.readframes(frames)) != frames * frame_bytes:
                    raise ValueError("duration or incomplete audio")
                milliseconds = round(frames * 1000 / sample_rate)
        except (EOFError, wave.Error, ValueError, OverflowError):
            raise WorkflowError(422, "Upload a complete WAV recording within the allowed duration.") from None
    else:
        if mime not in FORMATS:
            raise WorkflowError(422, "Unsupported recording format.")
        container, signature = FORMATS[mime]
        if signature and not audio.startswith(signature) or mime == "audio/mp4" and audio[4:8] != b"ftyp":
            raise WorkflowError(422, "Recording format does not match its contents.")
        executable = ffmpeg_path()
        if not executable:
            raise WorkflowError(503, "The recording decoder is temporarily unavailable. Keep the recording and contact recruiting support.")
        try:
            decoded = subprocess.run([executable, "-nostdin", "-v", "error", "-xerror", "-protocol_whitelist", "pipe",
                                      "-f", container, "-i", "pipe:0", "-map", "0:a:0", "-vn",
                                      "-ac", "1", "-ar", "8000", "-t", str(maximum_seconds + 1),
                                      "-f", "s16le", "pipe:1"], input=audio, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, timeout=30, check=True)
            milliseconds = round(len(decoded.stdout) * 1000 / 16000)
        except (OSError, subprocess.SubprocessError):
            raise WorkflowError(422, "The recording could not be decoded. Try saving a new recording or contact support.") from None
    if not 1 <= milliseconds <= maximum_seconds * 1000:
        raise WorkflowError(422, "The actual recording duration exceeds the allowed time or contains no audio.")
    return milliseconds
