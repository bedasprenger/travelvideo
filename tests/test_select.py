"""
Prüft 02_select.py (oder die fertige exe) gegen einen nachgebauten Gemini-Server.
Es wird kein echter Schlüssel gebraucht und nichts ins Internet gesendet.

  python tests/test_select.py                       -> testet das Skript
  python tests/test_select.py dist/02_select.exe    -> testet die exe
"""
import importlib.util
import itertools
import json
import os
import subprocess
import sys
import tempfile
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SKRIPT = Path(__file__).resolve().parents[1] / "scripts" / "02_select.py"
PROGRAMM = [str(Path(sys.argv[1]).resolve())] if len(sys.argv) > 1 else [sys.executable, str(SKRIPT)]

# Clip-Helligkeit (Graustufe) -> Bewertung. So erkennt der Server den Clip am Bildinhalt.
NOTEN = {40: (9, "Hafen", True), 80: (8, "Hafen", True), 120: (7, "Markt", True),
         160: (2, "Parkplatz", True), 200: (9, "Hosentasche", False), 230: (6, "Strand", True)}


class Server(BaseHTTPRequestHandler):
    dateien, anfragen, geloescht, fehlercode = {}, [], [], None
    zaehler = itertools.count()
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def antworte(self, daten, code=200, **kopf):
        text = json.dumps(daten).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(text)))
        for k, v in kopf.items():
            self.send_header(k.replace("_", "-"), v)
        self.end_headers()
        self.wfile.write(text)

    def koerper(self):
        if "chunked" in self.headers.get("Transfer-Encoding", ""):
            teile = b""
            while n := int(self.rfile.readline(), 16):
                teile += self.rfile.read(n)
                self.rfile.readline()
            self.rfile.readline()
            return teile
        return self.rfile.read(int(self.headers.get("Content-Length", 0)))

    def datei(self, name, state):
        return {"name": name, "uri": f"https://x/{name}", "mimeType": "video/mp4", "state": state}

    def do_GET(self):
        self.antworte(self.datei("files/" + self.path.split("files/")[1].split("?")[0], "ACTIVE"))

    def do_DELETE(self):
        Server.geloescht.append(self.path)
        self.antworte({})

    def do_POST(self):
        inhalt = self.koerper()
        if Server.fehlercode:
            self.antworte({"error": {"code": Server.fehlercode, "message": "API key not valid.",
                                     "status": "X"}}, Server.fehlercode)
        elif self.path.startswith("/hoch/"):
            name = "files/" + self.path.split("/")[2]
            Server.dateien[name] = inhalt
            self.antworte({"file": self.datei(name, "PROCESSING")}, X_Goog_Upload_Status="final")
        elif "/upload/" in self.path:
            nr = f"d{next(Server.zaehler)}"
            self.antworte({}, X_Goog_Upload_URL=f"http://{self.headers['Host']}/hoch/{nr}",
                          X_Goog_Upload_Status="active")
        else:
            assert "interactions" in self.path, self.path
            anfrage = json.loads(inhalt)
            Server.anfragen.append(anfrage)
            teil = anfrage["input"][0]["content"][0]  # so verpackt das SDK die Eingabe
            if teil["type"] == "video":
                grau = subprocess.run(
                    ["ffmpeg", "-v", "error", "-f", "mp4", "-i", "pipe:0", "-frames:v", "1", "-vf",
                     "scale=1:1", "-pix_fmt", "gray", "-f", "rawvideo", "pipe:1"],
                    input=Server.dateien[teil["uri"].split("x/")[1]], capture_output=True).stdout[0]
                note, motiv, ok = NOTEN[min(NOTEN, key=lambda g: abs(g - grau))]
                a = {"aesthetik": note, "perspektive": note, "motion": note, "motiv": motiv,
                     "perspektive_art": "Augenhöhe", "portraet": motiv == "Strand",
                     "brauchbar": ok, "begruendung": "=Test"}
            else:
                zeilen = [z.split(" | ") for z in teil["text"].splitlines() if z.count(" | ") == 3
                          and z[0].isdigit()]
                motive = sorted({z[3] for z in zeilen})
                a = {"clips": [{"nr": int(z[0]), "szene": motive.index(z[3]) + 1} for z in zeilen]}
            self.antworte({"id": "", "object": "interaction", "status": "completed",
                           "model": anfrage["model"],
                           "usage": {"total_input_tokens": 1000000, "total_output_tokens": 0},
                           "steps": [{"type": "model_output", "content": [
                               {"type": "text", "text": json.dumps(a)}]}]})


def erzeuge(datei, grau, dauer):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"color=0x{grau:02x}{grau:02x}{grau:02x}:s=1280x720:r=30:d={dauer}",
                    "-f", "lavfi", "-i", f"sine=440:d={dauer}", "-shortest",
                    "-c:v", "libx264", "-preset", "ultrafast", str(datei)], check=True)


server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
threading.Thread(target=server.serve_forever, daemon=True).start()
UMGEBUNG = {**os.environ, "GEMINI_API_KEY_TRAVELVIDEO": "test", "PYTHONUTF8": "1",
            "GOOGLE_GEMINI_BASE_URL": f"http://127.0.0.1:{server.server_port}",
            "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}


def starte(*args, code=0, umgebung=UMGEBUNG):
    r = subprocess.run([*PROGRAMM, *map(str, args)], capture_output=True, env=umgebung,
                       stdin=subprocess.DEVNULL)
    ausgabe = r.stdout + r.stderr
    try:
        text = ausgabe.decode("utf-8")
    except UnicodeDecodeError:
        text = ausgabe.decode("cp1252", "replace")  # so schreibt die exe in eine Pipe
    print(text)
    assert r.returncode == code, f"Rückgabewert {r.returncode}"
    return text


def pruefe_portraets():
    """Auswahlregel direkt prüfen: Porträts kommen vor, aber nur hin und wieder."""
    spec = importlib.util.spec_from_file_location("select02", SKRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)

    def clip(nr, tag, note, szene, portraet=False):
        return {"datei": Path(f"{nr}.mp4"), "zeit": datetime(2019, 10, tag, 8, nr), "dauer": 8.0,
                "note": note, "szene": szene, "perspektive_art": "Totale", "portraet": portraet}

    # Tag 1: zwei gute Porträts derselben Szene, Tag 2: gutes und schwaches Porträt
    clips = [clip(n, t, 8.0, 100 * t + n) for t in (1, 2) for n in range(20)]
    clips += [clip(30, 1, 6.3, 1, True), clip(31, 1, 6.1, 1, True),
              clip(32, 2, 6.5, 2, True), clip(33, 2, 5.5, 3, True)]
    auswahl = m.waehle_aus(clips, 120)
    assert [c["note"] for c in auswahl if c["portraet"]] == [6.3, 6.5]
    assert abs(sum(c["dauer"] for c in auswahl) - 120) <= 8
    schwach = [c for c in clips if not c["portraet"] or c["note"] < 6]
    assert not any(c["portraet"] for c in m.waehle_aus(schwach, 120))

    # Geteilte Clips: nur der bessere Teil, beide nur wenn beide hervorragend sind
    def teile(note1, note2, portraet1=False):
        paar = [clip(1, 1, note1, 1, portraet1), clip(2, 1, note2, 2)]
        for i, c in enumerate(paar, 1):
            c["datei"] = Path(f"DJI_0001_part{i}.mp4")
        return [c["note"] for c in m.ohne_zweite_teile(paar + [clip(3, 1, 5.0, 3)], 8.0)]

    assert teile(6.0, 7.0) == [7.0, 5.0]
    assert teile(9.0, 7.9) == [9.0, 5.0]
    assert teile(8.0, 9.0) == [8.0, 9.0, 5.0]
    assert teile(6.3, 7.0, portraet1=True) == [6.3, 5.0]
    assert teile(5.3, 7.0, portraet1=True) == [7.0, 5.0]


pruefe_portraets()
with tempfile.TemporaryDirectory() as tmp:
    basis = Path(tmp) / "Urlaub Zürich"
    ein, aus = basis / "Vorbereitet", basis / "Szenen_Auswahl"
    basis.mkdir()
    starte(basis, "--ja", code=2)  # Vorbereitet fehlt
    ein.mkdir()
    clips = {"20260701_100000_part1.mp4": 40, "20260701_100000_part2.mp4": 80,
             "20260701_110000.mp4": 120, "20260701_120000.mp4": 160,
             "20260701_130000.mp4": 200, "20260702_090000.MP4": 230}
    for name, grau in clips.items():
        erzeuge(ein / name, grau, 6)
    (ein / "20260702_100000.mp4").write_bytes(b"defekt")
    vorher = {p.name: p.read_bytes() for p in ein.iterdir()}

    ohne = {k: v for k, v in UMGEBUNG.items() if k != "GEMINI_API_KEY_TRAVELVIDEO"}
    assert "GEMINI_API_KEY_TRAVELVIDEO ist nicht gesetzt" in starte(basis, "--ja", code=2, umgebung=ohne)
    assert not Server.anfragen
    starte(basis, code=130)  # ohne Bestätigung wird nichts gesendet
    assert not Server.anfragen and not Server.dateien
    Server.fehlercode = 400
    assert "lehnt den Schlüssel" in starte(basis, "--ja", code=2)
    Server.fehlercode = None

    # Ziel 18 s, zwei Tage: Tag 2 hat nur 6 s, Tag 1 erhält 12 s = Hafen + Markt.
    # Der zweite Hafen-Clip (8) verliert wegen gleicher Szene gegen den Markt (7).
    text = starte(basis, "--minuten", "0,3", "--ja", code=1)
    namen = {p.name for p in aus.iterdir()}
    assert namen == {"20260701_100000_part1.mp4", "20260701_110000.mp4", "20260702_090000.MP4"}, namen
    assert "10,50 USD" in text  # 7 Anfragen zu je 1 Mio. Eingabe-Token
    assert len(Server.anfragen) == 7 and len(Server.geloescht) == 6
    video = next(a for a in Server.anfragen if a["input"][0]["content"][0]["type"] == "video")
    assert video["model"] == "gemini-helium" and video["store"] is False
    assert video["input"][0]["content"][0]["processing"] == {"type": "static", "fps": 4}
    assert video["input"][0]["content"][0]["resolution"] == "low"
    assert video["generation_config"] == {"thinking_level": "low"}
    assert video["response_format"]["schema"]["required"]
    for b in Server.dateien.values():
        assert b"mp4a" not in b, "Ton wurde mitgesendet"
    csv = (basis / "Auswahl_Bewertung.csv").read_text("utf-8-sig")
    assert "Hosentasche" in csv and ";=" not in csv

    # Zweiter Lauf mit anderer Länge: keine Anfrage, alte Kopien weichen, fremde bleiben
    (aus / "eigener_clip.mp4").write_bytes(b"von Beda")
    starte(ein, "--minuten", "0.1", code=1)
    assert len(Server.anfragen) == 7
    assert {p.name for p in aus.iterdir()} == {"20260701_100000_part1.mp4", "eigener_clip.mp4"}
    # Bewertungen einer älteren Version ohne Porträt-Merkmal werden automatisch ergänzt
    speicher = basis / "Auswahl_Bewertung.json"
    alt = json.loads(speicher.read_text("utf-8"))
    for name, b in alt["bewertungen"].items():
        if "part1" in name:
            del b["portraet"]
    speicher.write_text(json.dumps(alt), "utf-8")
    starte(basis, "--minuten", "0.1", "--ja", code=1)
    assert len(Server.anfragen) == 8
    # Zu wenig Material: Hinweis; Mindestnote schließt den Parkplatz aus
    assert "nicht erreicht" in starte(basis, code=1)
    assert "20260701_120000.mp4" not in {p.name for p in aus.iterdir()}
    # Ohne Zeitstempel im Namen (Drohne): Dateidatum voranstellen, damit die Reihenfolge stimmt
    basis2 = Path(tmp) / "Drohne"
    (basis2 / "Vorbereitet").mkdir(parents=True)
    for name, tag in (("DJI_0001.MP4", 11), ("DJI_0804.MP4", 5)):
        erzeuge(basis2 / "Vorbereitet" / name, 40, 2)
        t = datetime(2019, 10, tag, 12).timestamp()
        os.utime(basis2 / "Vorbereitet" / name, (t, t))
    starte(basis2, "--ja")
    drohne = sorted(p.name for p in (basis2 / "Szenen_Auswahl").iterdir())
    assert drohne == ["20191005_120000_DJI_0804.MP4", "20191011_120000_DJI_0001.MP4"], drohne
    starte(basis2, "--minuten", "0.04")
    assert len(list((basis2 / "Szenen_Auswahl").iterdir())) == 1
    assert vorher == {p.name: p.read_bytes() for p in ein.iterdir()}, "Vorbereitet wurde verändert"

print("Alle Prüfungen bestanden.")
