"""Optional local English dictation. Audio stays in memory and never enters chat history."""

from functools import lru_cache
import json
from threading import Lock

SAMPLE_RATE = 16_000
MAX_SECONDS = 20
MAX_AUDIO_BYTES = SAMPLE_RATE * 2 * MAX_SECONDS
_model_lock = Lock()


@lru_cache(maxsize=1)
def _model(directory):
    from vosk import Model, SetLogLevel

    SetLogLevel(-1)
    return Model(model_path=directory)


def transcribe(directory, audio):
    from vosk import KaldiRecognizer

    with _model_lock:
        model = _model(directory)
    recognizer = KaldiRecognizer(model, SAMPLE_RATE)
    segments = []
    for offset in range(0, len(audio), 8_000):
        if recognizer.AcceptWaveform(audio[offset:offset + 8_000]):
            segments.append(json.loads(recognizer.Result()).get("text", ""))
    segments.append(json.loads(recognizer.FinalResult()).get("text", ""))
    return " ".join(segment for segment in segments if segment)
