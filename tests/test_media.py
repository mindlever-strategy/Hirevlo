"""Recordings in the formats browsers really make, the decoder they need, and what counts as a photo."""

import io
import subprocess
import sys

from PIL import Image
import pytest

from interview_mvp import __main__ as cli, media
from interview_mvp.database import WorkflowError

# The container and codec each browser's MediaRecorder produces (frontend/candidate.js asks for them in this order).
BROWSER_FORMATS = {"audio/webm": ["-c:a", "libopus", "-f", "webm"], "audio/ogg": ["-c:a", "libopus", "-f", "ogg"],
                   "audio/mp4": ["-c:a", "aac", "-movflags", "frag_keyframe+empty_moov", "-f", "mp4"]}


def browser_recording(mime, seconds=1):
    made = subprocess.run([media.ffmpeg_path(), "-nostdin", "-v", "error", "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
                           *BROWSER_FORMATS[mime], "pipe:1"], capture_output=True, timeout=30)
    assert made.returncode == 0, made.stderr.decode(errors="replace")
    return made.stdout


@pytest.mark.parametrize("installed", [True, False], ids=["any-ffmpeg", "bundled-ffmpeg"])
@pytest.mark.parametrize("mime", BROWSER_FORMATS)
def test_a_browser_recording_is_measured(mime, installed, monkeypatch):
    if not installed:                       # a server without ffmpeg: the copy from requirements.txt does the work
        monkeypatch.setattr(media.shutil, "which", lambda _name: None)
    audio = browser_recording(mime)
    assert 900 <= media.decoded_duration_ms(mime, audio, 30) <= 1200
    with pytest.raises(WorkflowError) as refused:
        media.decoded_duration_ms(mime, browser_recording(mime, 4), 2)
    assert refused.value.status == 422


def without_a_decoder(monkeypatch):
    monkeypatch.setattr(media.shutil, "which", lambda _name: None)
    monkeypatch.setitem(sys.modules, "imageio_ffmpeg", None)


def test_a_missing_decoder_is_reported(monkeypatch):
    assert media.recording_decoder_problem() is None
    without_a_decoder(monkeypatch)
    assert "ffmpeg" in media.recording_decoder_problem()


@pytest.mark.parametrize("hosted", [True, False], ids=["hosted", "local"])
def test_a_hosted_app_does_not_start_without_a_decoder(hosted, monkeypatch, tmp_path, capsys):
    without_a_decoder(monkeypatch)
    for name in ("INTERVIEW_PUBLIC_ORIGIN", "INTERVIEW_ALLOWED_HOSTS", "INTERVIEW_COMPANY_ADDRESS", "INTERVIEW_LEGAL_DATE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("INTERVIEW_UPLOAD_SCANNER", "disabled")
    if hosted:
        monkeypatch.setenv("INTERVIEW_PUBLIC_ORIGIN", "https://hiring.example.com")
    served = []
    monkeypatch.setattr(cli.uvicorn, "run", lambda *args, **kwargs: served.append(1))
    monkeypatch.setattr(sys, "argv", ["interview_mvp", "--db", str(tmp_path / "db.sqlite"), "serve"])
    if hosted:
        with pytest.raises(SystemExit) as stopped:
            cli.main()
        assert stopped.value.code == 2 and not served
        assert "ffmpeg is missing" in capsys.readouterr().err
    else:
        cli.main()
        assert served and "Warning: Voice answers cannot be saved" in capsys.readouterr().out


def picture(kind):
    data = io.BytesIO()
    Image.new("RGB", (32, 32), "navy").save(data, kind)
    return data.getvalue()


def test_only_a_jpeg_is_a_photo(monkeypatch):
    assert media.valid_jpeg(picture("JPEG"), 500_000)
    assert not media.valid_jpeg(picture("JPEG")[:200], 500_000)
    tried = []
    for kind in ("PNG", "GIF", "TIFF"):
        accept = Image.OPEN[kind][1] if kind in Image.OPEN else None
        monkeypatch.setitem(Image.OPEN, kind, (lambda *args, kind=kind: tried.append(kind), accept))
        assert not media.valid_jpeg(picture(kind), 500_000)
    assert tried == [], "another format's decoder read the upload"
