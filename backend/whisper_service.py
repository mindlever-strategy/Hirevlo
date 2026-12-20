"""Local, token-protected inference service for the named Whisper ASR model."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import io
import json
import os
from pathlib import Path
import threading

from faster_whisper import WhisperModel


MAX_AUDIO_BYTES = 20 * 1024 * 1024
PROJECT_ROOT = Path(__file__).resolve().parents[1]
TOKEN = os.environ["INTERVIEW_WHISPER_SERVICE_TOKEN"]
MODEL_NAME = os.environ.get("INTERVIEW_WHISPER_MODEL", "small")
LANGUAGE = os.environ.get("INTERVIEW_WHISPER_LANGUAGE", "en") or None
PORT = int(os.environ.get("INTERVIEW_WHISPER_PORT", "8036"))
MODEL_ID = "whisper-" + MODEL_NAME
MODEL_LOCK = threading.Lock()


class WhisperRequest(BaseHTTPRequestHandler):
    def _reply(self, status, payload):
        content = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(content)

    def _authorized(self):
        # Compare bytes: compare_digest rejects non-ASCII str input with TypeError, which would drop the connection.
        supplied = self.headers.get("Authorization", "").encode("utf-8", "surrogateescape")
        if hmac.compare_digest(supplied, ("Bearer " + TOKEN).encode("utf-8")):
            return True
        self._reply(403, {"detail": "Transcription access denied."})
        return False

    def do_GET(self):
        if not self._authorized():
            return
        if self.path != "/health":
            self._reply(404, {"detail": "Not found."})
            return
        self._reply(200, {"model_id": MODEL_ID, "ready": True})

    def do_POST(self):
        if not self._authorized():
            return
        if self.path != "/transcribe":
            self._reply(404, {"detail": "Not found."})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            size = 0
        if not 0 < size <= MAX_AUDIO_BYTES:
            self._reply(413, {"detail": "Invalid audio recording size."})
            return
        audio = self.rfile.read(size)
        if len(audio) != size:
            self._reply(400, {"detail": "Incomplete audio recording."})
            return
        try:
            with MODEL_LOCK:
                segments, _ = self.server.model.transcribe(io.BytesIO(audio), language=LANGUAGE, beam_size=5,
                                                           vad_filter=True, condition_on_previous_text=False)
                segments = list(segments)
            text = " ".join(segment.text.strip() for segment in segments if segment.text.strip())
            # Whisper's segment diagnostics are quality signals, not calibrated confidence probabilities.
            needs_review = not text or any(segment.avg_logprob < -1.0 or segment.no_speech_prob > .6 for segment in segments)
            self._reply(200, {"model_id": MODEL_ID, "text": text, "requires_review": needs_review})
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as error:
            print("Whisper inference failed:", type(error).__name__, flush=True)
            self._reply(422, {"detail": "Whisper could not transcribe this recording."})

    def log_message(self, format, *args):
        # Avoid logging candidate audio, access tokens or transcript contents.
        print(f"Whisper {self.command} {self.path}", flush=True)


def main():
    cache = PROJECT_ROOT / ".local" / "whisper-model-cache"
    model = WhisperModel(MODEL_NAME, device="cpu", compute_type="int8", cpu_threads=4,
                         download_root=str(cache), local_files_only=True)
    server = ThreadingHTTPServer(("127.0.0.1", PORT), WhisperRequest)
    server.model = model
    print(f"Local {MODEL_ID} listening on 127.0.0.1:{PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
