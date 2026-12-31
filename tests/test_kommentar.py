"""Prüft 05_kommentar.py (oder das portable Paket) gegen einen nachgebauten Gemini-Server."""
import base64
import io
import math
import os
import shutil
import subprocess
import sys
import tempfile
import wave
from array import array
from pathlib import Path

from gemini_server import Server, lies_xlsx, starte_server

SKRIPT = Path(__file__).resolve().parents[1] / "scripts" / "05_kommentar.py"
PROGRAMM = [str(Path(sys.argv[1]).resolve())] if len(sys.argv) > 1 else [sys.executable, str(SKRIPT)]
DAUER = {}  # Text -> Sekunden Ton


def antwort(inhalt):
    """Ein Ton statt Sprache, davor und danach eine halbe Sekunde Stille."""
    dauer = DAUER.get(inhalt[0]["text"], 2.0)
    ton = array("h", bytes(24000))
    ton.extend(int(3000 * math.sin(i / 9)) for i in range(int(24000 * dauer)))
    ton.extend(array("h", bytes(24000)))
    puffer = io.BytesIO()
    with wave.open(puffer, "wb") as w:
        w.setparams((1, 2, 24000, 0, "NONE", ""))
        w.writeframes(ton.tobytes())
    return base64.b64encode(puffer.getvalue()).decode()


UMGEBUNG = starte_server(antwort)
NUR_EIGENES = bool(os.environ.get("TEST_NUR_EIGENES_FFMPEG"))  # ffmpeg liegt neben dem Programm
if NUR_EIGENES:
    UMGEBUNG.update({k: os.environ["SystemRoot"] + r"\System32" for k in UMGEBUNG if k.upper() == "PATH"})


def starte(ordner, *optionen, code=0):
    r = subprocess.run([*PROGRAMM, str(ordner), "--ja", *optionen], capture_output=True, env=UMGEBUNG,
                       stdin=subprocess.DEVNULL)
    text = (r.stdout + r.stderr).decode("utf-8", "replace")
    print(text)
    assert r.returncode == code, f"Rückgabewert {r.returncode}"
    return text


def spur(datei):
    """Länge in Abtastwerten und die Abschnitte mit Ton als (Beginn, Ende) in Sekunden."""
    with wave.open(str(datei)) as w:
        assert w.getparams()[:3] == (2, 2, 48000), w.getparams()
        ton = array("h", w.readframes(w.getnframes()))[::2]
    laut = [i for i in range(0, len(ton), 480) if max(ton[i:i + 480]) > 1000]
    teile = []
    for i in laut:
        if teile and i - teile[-1][1] <= 960:
            teile[-1][1] = i
        else:
            teile.append([i, i])
    return len(ton), [(a / 48000, (b + 480) / 48000) for a, b in teile]


def nahe(a, b, toleranz=0.08):
    return abs(a - b) <= toleranz


KURZ, LANG, LETZTER = "Dä Satz isch churz und gaat uuf.", "Dä Satz isch e bitzeli z lang für s Fänschter.", "Schluss jetzt."
with tempfile.TemporaryDirectory() as tmp:
    basis = Path(tmp) / "Vidéo quelle"
    clips = basis / "Szenen_Zuschnitt"
    clips.mkdir(parents=True)
    # Zwei Clips mit zusammen 599 Bildern; der Ton ist länger als das Bild und darf nicht zählen
    for name, bilder in (("a.mp4", 299), ("b.mp4", 300)):
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                        "testsrc=s=64x64:r=30000/1001", "-f", "lavfi", "-i", "sine", "-t", "10.4",
                        "-frames:v", str(bilder), "-pix_fmt", "yuv420p", str(clips / name)], check=True)
    film = 599 * 1001 / 30000
    text = basis / "Kommentar.txt"
    assert "Kommentar" in starte(basis, "--text", str(text), code=2)
    text.write_text(f"# Hinweis\n0:01.0 | 0:05.0 | {KURZ}\n0:06,5 | 0:09.5 | {LANG}\n"
                    f"0:17.0 | 0:19.9 | {LETZTER}\n", encoding="cp1252")  # ANSI wie vom Editor
    DAUER.update({KURZ: 2.0, LANG: 3.2, LETZTER: 1.5})
    assert "Schweizer Stimme ist im Katalog nicht" in starte(basis, "--text", str(text), code=2)
    Server.stimmen = [{"id": "ch_1", "gender": "male"}]
    aus = starte(basis, "--text", str(text))
    assert "Alle Sätze passen" in aus and len(Server.anfragen) == 3
    assert all(a["generation_config"]["speech_config"][0]["voice"] == "ch_1" for a in Server.anfragen)
    werte, teile = spur(basis / "Kommentar.wav")
    assert werte == round(film * 48000), (werte, film * 48000)
    assert len(teile) == 3 and all(nahe(t[0], s) for t, s in zip(teile, (1.05, 6.55, 17.05))), teile
    assert teile[1][1] <= 9.55, teile  # in das Zeitfenster gerafft
    assert len(lies_xlsx(basis / "Kommentar_Zeiten.xlsx")) == 4

    # Zweiter Lauf: nichts kostet, die Stimme bleibt, auch wenn der Katalog sich ändert
    Server.stimmen = [{"id": "ch_2", "gender": "male"}]
    # ffmpeg steht nicht im PATH, sondern nur dort, wo winget es ablegt
    lokal = Path(tmp) / "AppData"
    bin = lokal / "Microsoft/WinGet/Packages/Gyan.FFmpeg_Microsoft.Winget.Source_x/ffmpeg-9.1-full_build/bin"
    bin.mkdir(parents=True)
    for name in () if NUR_EIGENES else ("ffmpeg", "ffprobe"):
        if os.name == "nt":  # im PATH liegt bei Chocolatey nur ein Verweis
            echt = next(Path(os.environ["ProgramData"], "chocolatey/lib").rglob(f"{name}.exe"))
            shutil.copy(echt, bin)
        else:
            (bin / name).symlink_to(shutil.which(name))
    UMGEBUNG.update({k: str(lokal) if k.upper() == "LOCALAPPDATA" else os.environ.get("SystemRoot", "")
                     + r"\System32" for k in UMGEBUNG if k.upper() in ("PATH", "LOCALAPPDATA")})
    UMGEBUNG.setdefault("LOCALAPPDATA", str(lokal))
    assert "kostet nichts" in starte(basis) and len(Server.anfragen) == 3
    # Ein geänderter, viel zu langer Satz: nur er wird neu gesprochen, der nächste weicht aus
    viel = "Dä Satz isch vill z lang, " * 6
    DAUER[viel.strip()] = 13.5
    text.write_text(text.read_text("cp1252").replace(LANG, viel), encoding="utf-8-sig")
    aus = starte(basis, "--text", str(text))
    assert "Text kürzen" in aus and "später als geplant" in aus and len(Server.anfragen) == 4
    werte, teile = spur(basis / "Kommentar.wav")
    assert werte == round(film * 48000) and len(teile) == 3 and teile[2][0] > teile[1][1], teile
    assert nahe(teile[2][1] - teile[2][0], 1.5), teile  # nichts abgeschnitten

    text.write_text("0:01 | Text ohne Ende\n", encoding="utf-8")
    assert "Zeile 1 ist unverständlich" in starte(basis, "--text", str(text), code=2)
    text.write_text(f"0:30.0 | 0:35.0 | {KURZ}\n", encoding="utf-8")
    assert "nach dem Filmende" in starte(basis, "--text", str(text), code=2)
    text.write_text("0:01.0 | 0:05.0 | Neu.\n", encoding="utf-8")
    Server.fehlercode = 400
    assert "lehnt den Schlüssel" in starte(basis, "--text", str(text), code=2)
print("Alle Prüfungen bestanden.")
