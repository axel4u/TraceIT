from fastapi.testclient import TestClient

import app
from speech import MAX_AUDIO_BYTES


def test_local_voice_accepts_bounded_pcm(monkeypatch, tmp_path):
    monkeypatch.setenv("TRACEIT_VOICE_MODEL_DIR",str(tmp_path))
    calls = []

    def recognize(directory, audio):
        calls.append((directory,audio))
        return "why did search cost rise"

    monkeypatch.setattr(app,"transcribe",recognize)
    client = TestClient(app.create_app(database=tmp_path/"voice.sqlite3"))
    headers = {"Content-Type":"application/octet-stream"}
    assert client.get("/voice").json() == {"local":True}
    assert client.post("/voice",json={"audio":"example"}).status_code == 415
    assert client.post("/voice",headers=headers,content=b"").status_code == 422
    assert client.post("/voice",headers=headers,content=b"0").status_code == 422
    assert client.post("/voice",headers=headers,content=bytes(MAX_AUDIO_BYTES+2)).status_code == 413
    audio = b"\xff\x00\x00\xff"
    response = client.post("/voice",headers=headers,content=audio)
    assert response.status_code == 200 and response.json() == {"text":"why did search cost rise"}
    assert calls == [(str(tmp_path),audio)]


def test_voice_is_optional(monkeypatch, tmp_path):
    monkeypatch.delenv("TRACEIT_VOICE_MODEL_DIR",raising=False)
    client = TestClient(app.create_app(database=tmp_path/"voice.sqlite3"))
    assert client.get("/voice").json() == {"local":False}
    assert client.post("/voice").status_code == 503
