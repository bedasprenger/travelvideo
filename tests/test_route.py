"""
Prüft 04_route.py (oder das portable Paket) gegen einen nachgebauten Gemini-Server.

  python tests/test_route.py
  python tests/test_route.py "paket/04_route/04_route starten.cmd"
"""
import base64
import importlib.util
import json
import os
import struct
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from gemini_server import Server, lies_xlsx, starte_server

SKRIPT = Path(__file__).resolve().parents[1] / "scripts" / "04_route.py"
PROGRAMM = [str(Path(sys.argv[1]).resolve())] if len(sys.argv) > 1 else [sys.executable, str(SKRIPT)]


def station(von, bis, abstand, stadt, ort, sicherheit="sicher"):
    return {"von_nr": von, "bis_nr": bis, "utc_abstand": abstand, "land": "", "stadt": stadt,
            "ort": ort, "sicherheit": sicherheit, "beleg": "=Schild"}


ANTWORT = {"stationen": [station(1, 2, 8, "Taipeh", "Taipei 101"),
                         station(4, 9, 5.5, "", "Seetag", "unsicher")]}
UMGEBUNG = starte_server(lambda inhalt: ANTWORT)


def starte(*args, code=0, umgebung=UMGEBUNG):
    r = subprocess.run([*PROGRAMM, *map(str, args)], capture_output=True, env=umgebung,
                       stdin=subprocess.DEVNULL)
    text = (r.stdout + r.stderr).decode("utf-8", "replace")
    print(text)
    assert r.returncode == code, f"Rückgabewert {r.returncode}"
    return text


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=1280x720:d=2:r=10",
                    *map(str, args)], check=True)


def exif(ordnung, zeit, versatz, breite, ns, laenge, ew):
    """Baut den EXIF-Block eines Fotos mit Zeit, Zeitzone und GPS."""
    daten = b""

    def verzeichnis(start, felder):
        nonlocal daten
        kopf, anhang = struct.pack(ordnung + "H", len(felder)), b""
        ende = start + 2 + 12 * len(felder) + 4
        for nr, typ, wert in felder:
            if typ == 2:
                roh, anzahl = wert.encode() + b"\0", len(wert) + 1
            elif typ == 5:
                roh, anzahl = b"".join(struct.pack(ordnung + "II", round(w * 1000), 1000)
                                       for w in wert), len(wert)
            else:
                roh, anzahl = struct.pack(ordnung + "I", wert), 1
            if len(roh) > 4:
                platz = struct.pack(ordnung + "I", ende + len(anhang))
                anhang += roh
            else:
                platz = roh.ljust(4, b"\0")
            kopf += struct.pack(ordnung + "HHI", nr, typ, anzahl) + platz
        return kopf + b"\0" * 4 + anhang

    def grad(w):
        return [int(w), int(w * 60 % 60), w * 3600 % 60]

    e = verzeichnis(100, [(0x9003, 2, zeit)] + ([(0x9011, 2, versatz)] if versatz else []))
    g = verzeichnis(300, [(1, 2, ns), (2, 5, grad(breite)), (3, 2, ew), (4, 5, grad(laenge))])
    b = verzeichnis(8, [(0x8769, 4, 100), (0x8825, 4, 300)])
    kopf = {"<": b"II*\0", ">": b"MM\0*"}[ordnung] + struct.pack(ordnung + "I", 8)
    tiff = ((kopf + b).ljust(100, b"\0") + e).ljust(300, b"\0") + g
    return b"\xff\xe1" + struct.pack(">H", len(tiff) + 8) + b"Exif\0\0" + tiff


def foto(datei, *angaben):
    ffmpeg("-frames:v", "1", datei)
    roh = datei.read_bytes()
    datei.write_bytes(roh[:2] + exif(*angaben) + roh[2:])


def pruefe_funktionen(ordner):
    spec = importlib.util.spec_from_file_location("route04", SKRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    datei = ordner / "x.jpg"
    foto(datei, "<", "2024:01:02 03:04:05", "+08:00", 22.9, "S", 43.2, "W")
    zeit, gps = m.lies_foto(datei)
    assert zeit == datetime(2024, 1, 1, 19, 4, 5, tzinfo=timezone.utc), zeit
    assert abs(gps[0] + 22.9) < 0.001 and abs(gps[1] + 43.2) < 0.001, gps
    foto(datei, ">", "2024:01:02 03:04:05", "", 0, "N", 0, "E")  # wie die DJI Osmo Pocket
    assert m.lies_foto(datei) == (None, None)
    datei.write_bytes(datei.read_bytes()[:150])  # abgeschnitten
    assert m.lies_foto(datei) == (None, None)
    datei.unlink()
    orte = m.Ortsliste()
    assert orte.suche((47.37, 8.54)).endswith("(CH)") and orte.suche((25.03, 121.56)).startswith("Taipei")
    assert "km" in orte.suche((-40.0, -179.9)), "Datumsgrenze auf offener See"

    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    viele = [{"utc": start + timedelta(minutes=m)} for m in [*range(50), 100, 200]]
    for grenze in (2, 10, 60):
        nummern = m.waehle_bilder(viele, grenze)
        assert len(nummern) == len(set(nummern)) == min(grenze, 52) and nummern == sorted(nummern)
        assert grenze < 3 or {50, 51} <= set(nummern), "Einzelne Aufnahmen brauchen ein Bild"
    for kaputt in ({}, {"stationen": []}, {"stationen": [station(1, 2, 99, "", "")]}):
        try:
            m.pruefe_stationen(kaputt, 5)
        except m.ClipFehler:
            continue
        raise AssertionError(kaputt)
    s = m.pruefe_stationen({"stationen": [station(1, 3, 1, "", "a"), station(2, 4, 1, "", "b")]}, 6)
    assert [(x["von_nr"], x["bis_nr"], x["ort"]) for x in s] == [
        (1, 3, "a"), (4, 4, "b"), (5, 6, "unbekannt")]


with tempfile.TemporaryDirectory() as tmp:
    basis = Path(tmp) / "Urlaub Zürich"
    basis.mkdir()
    pruefe_funktionen(basis)
    assert "Keine Videos" in starte(basis, "--ja", code=2)

    ffmpeg("-metadata", "creation_time=2024-05-01T02:00:00Z", "-metadata", "location=+25.0330+121.5654/",
           basis / "A.MP4")
    foto(basis / "b.JPG", ">", "2024:05:01 11:00:00", "+08:00", 25.033, "N", 121.565, "E")
    ffmpeg(basis / "c.mp4")  # ohne Zeit in der Datei: Dateidatum gilt
    os.utime(basis / "c.mp4", (t := datetime(2024, 5, 1, 4, tzinfo=timezone.utc).timestamp(), t))
    ffmpeg("-metadata", "creation_time=2024-05-03T18:00:00Z", basis / "d.mp4")
    ffmpeg("-metadata", "creation_time=2024-05-03T19:00:00Z", basis / "e.mp4")
    (basis / "kaputt.mp4").write_bytes(b"x")
    (basis / "Auswahl_Bewertung.json").write_text(json.dumps({"bewertungen": {
        "A_part1.mp4|1|2": {"motiv": "Hoher Turm"}, "A_part2.mp4|1|2": {"motiv": "Turm bei Nacht"}}}))
    vorher = {p.name: p.read_bytes() for p in basis.iterdir()}

    ohne = {k: v for k, v in UMGEBUNG.items() if k != "GEMINI_API_KEY_TRAVELVIDEO"}
    assert "ist nicht gesetzt" in starte(basis, "--ja", code=2, umgebung=ohne)
    starte(basis, code=130)  # ohne Bestätigung wird nichts gesendet
    assert not Server.anfragen

    text = starte(basis, "--ja")
    assert "davon mit GPS: 2" in text and "kaputt.mp4 ist nicht lesbar" in text
    assert "02.05.2024: keine Aufnahmen" in text and "Fr 03.05.2024" in text
    inhalt = Server.anfragen[0]["input"][0]["content"]
    liste = inhalt[0]["text"]
    assert "1 | 01.05.2024 02:00 | Taipei (TW) | Hoher Turm / Turm bei Nacht" in liste, liste
    assert "2 | 01.05.2024 03:00 | Taipei (TW) | " in liste and "3 | 01.05.2024 04:00 |  | " in liste
    assert "121.5" not in json.dumps(inhalt) and "25.03" not in json.dumps(inhalt)
    bilder = [base64.b64decode(b["data"]) for b in inhalt if b["type"] == "image"]
    assert len(bilder) == 5 and all(b[:2] == b"\xff\xd8" and b"Exif" not in b for b in bilder)
    assert Server.anfragen[0]["store"] is False

    route = json.loads((basis / "Route.json").read_text(encoding="utf-8"))["stationen"]
    assert [(s["von"], s["ort"], s["dateien"]) for s in route] == [
        ("2024-05-01T10:00:00+08:00", "Taipei 101", ["A.MP4", "b.JPG"]),
        ("2024-05-01T09:30:00+05:30", "unbekannt", ["c.mp4"]),
        ("2024-05-03T23:30:00+05:30", "Seetag", ["d.mp4"]),   # über Mitternacht getrennt
        ("2024-05-04T00:30:00+05:30", "Seetag", ["e.mp4"])], route
    tabelle = lies_xlsx(basis / "Route.xlsx")
    assert tabelle[1][:3] == ["Mi 01.05.2024", "10:00", "11:00"] and tabelle[1][7] == "=Schild"

    starte(basis, "--ja")  # unverändert: kostet nichts
    assert len(Server.anfragen) == 1
    starte(basis, "--ja", "--hinweis", "Rundreise ab Lissabon")
    assert len(Server.anfragen) == 2
    assert "Rundreise ab Lissabon" in Server.anfragen[1]["input"][0]["content"][0]["text"]
    Server.fehlercode = 400
    assert "lehnt den Schlüssel" in starte(basis, "--ja", "--neu", code=2)
    assert {n: (basis / n).read_bytes() for n in vorher} == vorher, "Originale verändert"
print("Alle Prüfungen bestanden.")
