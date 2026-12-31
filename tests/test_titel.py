"""Prüft 06_titel.py (oder das portable Paket): Länge, Durchsicht und Lage der Titel."""
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

WURZEL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WURZEL / "scripts"))
import stimmprobe  # noqa: E402  (liefert schreibe_xlsx aus 02_select.py)

PROGRAMM = ([str(Path(sys.argv[1]).resolve())] if len(sys.argv) > 1
            else [sys.executable, str(WURZEL / "scripts" / "06_titel.py")])
BREITE, HOEHE = 320, 180


def starte(ordner, code=0):
    r = subprocess.run([*PROGRAMM, str(ordner), "--ja"], capture_output=True, stdin=subprocess.DEVNULL)
    text = (r.stdout + r.stderr).decode("utf-8", "replace")
    print(text)
    assert r.returncode == code, f"Rückgabewert {r.returncode}"
    return text


def deckung(datei):
    """Je Bild der höchste Alphawert in Mitte, unterem Rand und rechter unterer Ecke."""
    roh = subprocess.run(["ffmpeg", "-v", "error", "-i", str(datei), "-vf",
                          f"alphaextract,scale={BREITE}:{HOEHE}:flags=area", "-pix_fmt", "gray",
                          "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    werte = []
    for i in range(0, len(roh), BREITE * HOEHE):
        zeilen = [roh[i + y * BREITE:i + (y + 1) * BREITE] for y in range(HOEHE)]
        werte.append((max(max(z[100:220]) for z in zeilen[60:120]),
                      max(max(z[100:220]) for z in zeilen[150:]),
                      max(max(z[275:]) for z in zeilen[150:])))
    return werte


def spanne(werte, stelle):
    sichtbar = [i / (30000 / 1001) for i, w in enumerate(werte) if w[stelle] > 40]
    return (sichtbar[0], sichtbar[-1]) if sichtbar else None


with tempfile.TemporaryDirectory() as tmp:
    basis = Path(tmp) / "Vidéo quelle"
    clips = basis / "Szenen_Zuschnitt"
    clips.mkdir(parents=True)
    vorlage = Path(tmp) / "v.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=320x180:r=30000/1001",
                    "-frames:v", "150", "-pix_fmt", "yuv420p", str(vorlage)], check=True)
    for name in ("20191003_113201_DJI_0760", "20191004_034043_DJI_0761_part2",
                 "20191004_141706_DJI_0770", "20191005_052009_DJI_0777"):
        shutil.copy(vorlage, clips / f"{name}.mp4")  # 4 Clips zu 150 Bildern, 20,02 s

    assert "Zuerst 04_route" in starte(basis, code=2)

    # Vorschlag aus der Route: unsichere Orte nur mit Datum
    def station(tag, ort, sicherheit, datei):
        return {"von": f"2019-10-{tag}T12:00:00+08:00", "land": "China", "stadt": "Peking", "ort": ort,
                "sicherheit": sicherheit, "dateien": [datei]}
    (basis / "Route.json").write_text(json.dumps({"stationen": [
        station("03", "Flughafen", "sicher", "DJI_0760.MP4"),
        station("04", "Himmelstempel", "sicher", "DJI_0761.MP4"),
        station("04", "Irgendwo", "unsicher", "DJI_0770.MP4"),
        station("05", "Garten", "unsicher", "DJI_0777.MP4")]}), "utf-8")
    starte(basis)
    titel, spur = basis / "Titelspur" / "Titel.txt", basis / "Titelspur" / "Titelspur.mov"
    vorschlag = titel.read_text("utf-8-sig")
    assert "0:05.0 | 0:10.0 | 4.10.2019 | Himmelstempel, Peking" in vorschlag, vorschlag
    assert "Irgendwo" not in vorschlag and "Garten" not in vorschlag
    assert "| 5.10.2019 | \n" in vorschlag

    # Eigener Text: Der Ort weicht dem Satz von 5,5 bis 8,0 s aus, der letzte hat keinen Platz
    titel.write_text("0:00.5 | 0:04.0 | Titel | Prüfung | Oktober 2019\n"
                     "0:05.0 | 0:14.0 | 4.10.2019 | Hồ Chí Minh, Straße\n"
                     "0:15.0 | 0:20.0 | 5.10.2019 | Kein Platz\n", "utf-8")
    stimmprobe.s2.schreibe_xlsx(basis / "Kommentar_Zeiten.xlsx", [
        ["Beginn", "Dauer (s)"], ["0:05.5", 2.5], ["0:15.2", 4.0]], [10, 10])
    ausgabe = starte(basis)
    assert "kein Platz: Kein Platz" in ausgabe

    info = json.loads(subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,pix_fmt,width,height,nb_frames,"
         "r_frame_rate,avg_frame_rate", "-of", "json", str(spur)], capture_output=True, check=True).stdout)
    assert info["streams"] == [{"codec_name": "png", "width": 1920, "height": 1080, "pix_fmt": "rgba",
                                "r_frame_rate": "30000/1001", "avg_frame_rate": "30000/1001",
                                "nb_frames": "600"}], info
    roh = spur.read_bytes()
    eintrag = roh.index(b"png ", roh.index(b"stsd"))
    assert roh[eintrag + 78:eintrag + 80] == b"\x00\x20", "Farbtiefe 32 (mit Alpha) fehlt"

    werte = deckung(spur)
    assert len(werte) == 600
    mitte, unten, ecke = (spanne(werte, i) for i in range(3))
    assert 0.5 <= mitte[0] < 1.2 and 3.2 < mitte[1] <= 4.0, mitte
    assert 8.3 <= unten[0] < 8.7 and 12.9 < unten[1] <= 13.4, unten
    assert abs(ecke[0] - unten[0]) < 0.4 and abs(ecke[1] - unten[1]) < 0.4, ecke
    assert all(w == (0, 0, 0) for w in werte[:14] + werte[121:248] + werte[403:]), "nicht durchsichtig"

    titel.write_text("0:05.0 | 0:04.0 | 4.10.2019 | Falsch\n", "utf-8")
    assert "Zeile 1 ist unverständlich" in starte(basis, code=2)
print("Alles in Ordnung.")
