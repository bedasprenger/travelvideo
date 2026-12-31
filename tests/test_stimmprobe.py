"""Prüft stimmprobe.py (oder das portable Paket) gegen einen nachgebauten Gemini-Server."""
import base64
import io
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

from gemini_server import Server, starte_server

SKRIPT = Path(__file__).resolve().parents[1] / "scripts" / "stimmprobe.py"
PROGRAMM = [str(Path(sys.argv[1]).resolve())] if len(sys.argv) > 1 else [sys.executable, str(SKRIPT)]

puffer = io.BytesIO()
with wave.open(puffer, "wb") as w:
    w.setparams((1, 2, 24000, 0, "NONE", ""))
    w.writeframes(b"\1\0" * 2400)
WAV = puffer.getvalue()
# Hochdeutsch kommt hier ohne Kopf, also als rohe Abtastwerte
UMGEBUNG = starte_server(lambda inhalt: base64.b64encode(
    WAV[44:] if "höchste Gebäude" in inhalt[0]["text"] else WAV).decode())


def starte(ordner, code=0, umgebung=UMGEBUNG):
    r = subprocess.run([*PROGRAMM, "--ordner", str(ordner)], capture_output=True, env=umgebung,
                       stdin=subprocess.DEVNULL)
    text = (r.stdout + r.stderr).decode("utf-8", "replace")
    print(text)
    assert r.returncode == code, f"Rückgabewert {r.returncode}"
    return text


with tempfile.TemporaryDirectory() as tmp:
    ziel = Path(tmp) / "Hör proben"
    ohne = {k: v for k, v in UMGEBUNG.items() if k != "GEMINI_API_KEY_TRAVELVIDEO"}
    assert "ist nicht gesetzt" in starte(ziel, 2, ohne) and not ziel.exists()
    assert "im Katalog: keine" in starte(ziel)
    assert len(list(ziel.iterdir())) == 4 and all(p.read_bytes() == WAV for p in ziel.iterdir())
    anfrage = Server.anfragen[0]
    assert anfrage["generation_config"]["speech_config"][0]["voice"] == "Charon", anfrage
    assert "Zürcher" in anfrage["input"][0]["content"][0]["annotations"][0]["style"]
    assert anfrage["store"] is False
    Server.stimmen = [{"id": "ch_1", "gender": "male"}]
    assert "im Katalog: ch_1" in starte(ziel)
    assert (ziel / "5_Zuerichdeutsch_Schweizer_Stimme.wav").exists()
    Server.modelle = ["gemini-2.5-flash-preview-tts", "gemini-3.1-flash-tts-preview"]
    assert "(Modell: gemini-3.1-flash-tts-preview)" in starte(ziel)
    assert "Zürcher" in Server.anfragen[-1]["input"][0]["content"][0]["text"]
    Server.modelle = []
    assert "Modell nicht gefunden" in starte(ziel, 2)
    Server.fehlercode = 400
    assert "lehnt den Schlüssel" in starte(ziel, 2)
print("Alle Prüfungen bestanden.")
