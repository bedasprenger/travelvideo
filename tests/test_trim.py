"""
Prüft 03_trim.py (oder das portable Paket) gegen einen nachgebauten Gemini-Server.

  python tests/test_trim.py                                    -> testet das Skript
  python tests/test_trim.py "paket/03_trim/03_trim starten.cmd" -> testet das Paket

Bild Nummer N der Testclips hat die Helligkeit N. So ist nach dem Schnitt an jedem
Bild ablesbar, welches Originalbild es war.
"""
import importlib.util
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from gemini_server import Server, lies_xlsx, starte_server

SKRIPT = Path(__file__).resolve().parents[1] / "scripts" / "03_trim.py"
PROGRAMM = [str(Path(sys.argv[1]).resolve())] if len(sys.argv) > 1 else [sys.executable, str(SKRIPT)]

# Clipdauer -> Antwort von Gemini (start, ende, hoehepunkt)
ANTWORTEN = {"8.0": (2.0, 7.0, 4.0),      # passt
             "7.6": (1.0, 2.0, 1.5),      # zu kurz
             "8.2": (0.0, 8.2, 7.9),      # mit --max 6 zu lang
             "7.0": (0.1, 6.9, 3.0),      # fast der ganze Clip
             "7.8": (6.0, 3.0, 4.0)}      # ungültig


def antwort(inhalt):
    dauer = re.search(r"dauert ([\d.]+) Sekunden", inhalt[1]["text"])[1]
    start, ende, spitze = ANTWORTEN[dauer]
    return {"start": start, "ende": ende, "hoehepunkt": spitze, "grund": "=Test, <a> & \x01b"}


UMGEBUNG = starte_server(antwort)


def starte(*args, code=0, umgebung=UMGEBUNG):
    r = subprocess.run([*PROGRAMM, *map(str, args)], capture_output=True, env=umgebung,
                       stdin=subprocess.DEVNULL)
    text = (r.stdout + r.stderr).decode("utf-8", "replace")
    print(text)
    assert r.returncode == code, f"Rückgabewert {r.returncode}"
    return text


def erzeuge(datei, dauer, filter=""):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"nullsrc=s=320x180:r=30:d={dauer},format=yuv420p,geq=lum=N:cb=128:cr=128{filter}",
                    "-f", "lavfi", "-i", f"sine=440:d={dauer}", "-fps_mode", "passthrough",
                    "-c:v", "libx264", "-preset", "ultrafast", "-qp", "4", "-g", "120", "-bf", "2",
                    str(datei)], check=True)


def bilder(datei):
    """Helligkeit (= Originalnummer) und Zeit jedes Bildes."""
    grau = subprocess.run(["ffmpeg", "-v", "error", "-i", str(datei), "-fps_mode", "passthrough",
                           "-vf", "scale=1:1:flags=area", "-pix_fmt", "yuv420p", "-f", "rawvideo", "-"],
                          capture_output=True, check=True).stdout[::3]
    zeiten = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                             "packet=pts_time", "-of", "csv=p=0", str(datei)],
                            capture_output=True, text=True, check=True).stdout
    return list(grau), sorted(float(z.strip(",")) for z in zeiten.split())


def pruefe_schnitt(datei, nummern):
    grau, zeiten = bilder(datei)
    assert len(grau) == len(nummern), (datei.name, len(grau), len(nummern))
    assert all(abs(g - n) <= 1 for g, n in zip(grau, nummern)), (datei.name, grau[:3], grau[-3:])
    # Die Abstände der Bilder bleiben gleich, auch bei variabler Bildrate
    soll = [(n - nummern[0]) / 30 for n in nummern]
    assert all(abs(a - b) < 0.002 for a, b in zip(zeiten, soll)), (datei.name, zeiten[:5], soll[:5])


def pruefe_passe_an():
    spec = importlib.util.spec_from_file_location("trim03", SKRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)

    def stelle(start, ende, spitze, dauer):
        a, b = m.passe_an({"start": start, "ende": ende, "hoehepunkt": spitze}, dauer, 5, 10)
        return round(a, 3), round(b, 3)

    assert stelle(2, 8, 3, 12) == (2, 8)
    assert stelle(1, 15, 14, 15) == (5, 15)     # zu lang, Höhepunkt am Ende
    assert stelle(1, 15, 8, 15) == (3, 13)      # zu lang, Höhepunkt in der Mitte
    assert stelle(0, 2, 1, 12) == (0, 5)        # zu kurz am Anfang
    assert stelle(10, 12.4, 11, 12) == (7, 12)  # zu kurz am Ende, Ende übertrifft die Dauer


pruefe_passe_an()
with tempfile.TemporaryDirectory() as tmp:
    basis = Path(tmp) / "Urlaub Zürich"
    ein, aus = basis / "Szenen_Auswahl", basis / "Szenen_Zuschnitt"
    basis.mkdir()
    assert "02_select" in starte(basis, "--ja", code=2)  # Szenen_Auswahl fehlt
    ein.mkdir()
    erzeuge(ein / "a.MP4", 8.0)
    erzeuge(ein / "b_vfr.mp4", 7.6, ",select='not(between(mod(n\\,7)\\,3\\,4))'")
    erzeuge(ein / "c.mp4", 8.2)
    erzeuge(ein / "d_kurz.mp4", 4)
    erzeuge(ein / "e_ganz.mp4", 7.0)
    erzeuge(ein / "f_ungueltig.mp4", 7.8)
    vorher = {p.name: p.read_bytes() for p in ein.iterdir()}

    ohne = {k: v for k, v in UMGEBUNG.items() if k != "GEMINI_API_KEY_TRAVELVIDEO"}
    assert "ist nicht gesetzt" in starte(basis, "--ja", code=2, umgebung=ohne)
    starte(basis, code=130)  # ohne Bestätigung wird nichts gesendet
    assert not Server.anfragen and not Server.dateien and not aus.exists()
    starte(basis, "--ja", "--max", "6", "--anzahl", "1")  # Probelauf
    assert [p.name for p in aus.iterdir()] == ["a.mp4"] and len(Server.anfragen) == 1

    text = starte(basis, "--ja", "--max", "6", code=1)
    assert "keine gültige Stelle" in text
    assert len(Server.anfragen) == 5 == len(Server.geloescht)
    # e bleibt nicht ganz: 7 s sind mehr als --max 6
    assert {p.name for p in aus.iterdir()} == {"a.mp4", "b_vfr.mp4", "c.mp4", "d_kurz.mp4", "e_ganz.mp4"}
    pruefe_schnitt(aus / "a.mp4", range(60, 210))
    pruefe_schnitt(aus / "b_vfr.mp4", [n for n in range(150) if n % 7 not in (3, 4)])
    pruefe_schnitt(aus / "c.mp4", range(66, 246))
    pruefe_schnitt(aus / "e_ganz.mp4", range(3, 183))
    assert (aus / "d_kurz.mp4").read_bytes() == vorher["d_kurz.mp4"]
    ton = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
                          "stream=duration", "-of", "csv=p=0", str(aus / "a.mp4")],
                         capture_output=True, text=True).stdout
    assert abs(float(ton.strip().strip(",")) - 5) < 0.05, ton
    video = Server.anfragen[0]["input"][0]["content"][0]
    assert video["processing"] == {"type": "static", "fps": 4} and video["resolution"] == "low"
    assert Server.anfragen[0]["store"] is False
    assert all(b"mp4a" not in b for b in Server.dateien.values()), "Ton wurde mitgesendet"
    tabelle = lies_xlsx(basis / "Zuschnitt_Stellen.xlsx")
    assert tabelle[1] == ["a.mp4", 8, 2, 7, 5, "=Test, <a> & b"], tabelle

    # Neuer Lauf: nur der fehlgeschlagene Clip kostet etwas, fertige bleiben unberührt
    ANTWORTEN["7.8"] = (1.0, 6.0, 3.0)
    zeiten = {p.name: p.stat().st_ctime_ns for p in aus.iterdir()}
    text = starte(basis, "--ja", "--max", "6")
    assert len(Server.anfragen) == 6 and "neu erstellt: 1)" in text
    assert zeiten.items() <= {p.name: p.stat().st_ctime_ns for p in aus.iterdir()}.items()

    # Geänderte Auswahl: eigener Zuschnitt weicht, fremde und bearbeitete Dateien bleiben
    (aus / "eigener.mp4").write_bytes(b"von Beda")
    (aus / "c.mp4").write_bytes(b"bearbeitet")
    for name in ("a.MP4", "c.mp4"):
        (ein / name).unlink()
    assert "c.mp4 gehört nicht mehr" in starte(ein, "--max", "6")
    assert {p.name for p in aus.iterdir()} == {"b_vfr.mp4", "c.mp4", "d_kurz.mp4", "e_ganz.mp4",
                                               "f_ungueltig.mp4", "eigener.mp4"}
    assert len(Server.anfragen) == 6
    # Mit der normalen Höchstlänge bleibt der fast ganz gewählte Clip unverändert
    starte(basis, "--ja")
    assert (aus / "e_ganz.mp4").read_bytes() == vorher["e_ganz.mp4"]
    assert {p.name: p.read_bytes() for p in ein.iterdir()}.items() <= vorher.items()
    json.loads((basis / "Zuschnitt_Stellen.json").read_text("utf-8"))

print("Alle Prüfungen bestanden.")
