"""Prüft das Gesamtprogramm (oder das portable Paket) von den Angaben bis zum fertigen Material.

Gemini ist nachgebaut. Gesteuert wird über dieselben Adressen, die auch das Fenster benutzt.
"""
import base64
import io
import itertools
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import wave
from array import array
from datetime import datetime, timezone
from pathlib import Path

from gemini_server import Server, starte_server

WURZEL = Path(__file__).resolve().parents[1]
# Im Paket startet die .cmd-Datei ein Fenster; geprüft wird dasselbe Python mit demselben Skript
if len(sys.argv) > 1:
    ordner = Path(sys.argv[1]).resolve() / "programm"
    PROGRAMM = [str(ordner / "python.exe"), "-X", "utf8", str(ordner / "reisefilm.py")]
else:
    PROGRAMM = [sys.executable, str(WURZEL / "scripts" / "reisefilm.py")]
ORTE = ["Altstadt", "Hafen", "Tempel"]
gesprochen = []
verlangsamt = [0.0]
bewertet = itertools.count()


def ton(text):
    gesprochen.append(text)
    werte = array("h", (int(3000 * math.sin(i / 9)) for i in range(int(24000 * len(text) / 13.5))))
    puffer = io.BytesIO()
    with wave.open(puffer, "wb") as w:
        w.setparams((1, 2, 24000, 0, "NONE", ""))
        w.writeframes(werte.tobytes())
    return base64.b64encode(puffer.getvalue()).decode()


def antwort(inhalt):
    time.sleep(verlangsamt[0])
    text = next((t["text"] for t in reversed(inhalt) if t["type"] == "text"), "")
    erster = inhalt[0].get("text", "")
    if "Du bist Cutter" in text and "bewertest" in text:
        nr = next(bewertet)
        return {"aesthetik": 7 + nr % 3, "perspektive": 7, "motion": 7, "perspektive_art": "Totale",
                "portraet": nr % 4 == 0, "brauchbar": True, "motiv": f"Motiv {nr}", "begruendung": "Gut."}
    if "beste\nzusammenhängende" in text:
        return {"start": 1.0, "ende": 7.0, "hoehepunkt": 4.0, "grund": "Der stärkste Moment."}
    if "Gib jedem Clip eine Szenennummer" in text:
        zeilen = re.findall(r"^(\d+) \|", text, re.M)
        return {"clips": [{"nr": int(n), "szene": int(n)} for n in zeilen]}
    if "rekonstruierst die Route" in erster:
        anzahl = len(re.findall(r"^\d+ \| ", erster, re.M))
        teil = math.ceil(anzahl / 3)
        return {"stationen": [{"von_nr": 1 + i * teil, "bis_nr": min(anzahl, (i + 1) * teil), "utc_abstand": 2,
                               "land": "Portugal", "stadt": "Lissabon", "ort": ort, "beleg": "Schild",
                               "sicherheit": ["sicher", "unsicher", "wahrscheinlich"][i]}
                              for i, ort in enumerate(ORTE)]}
    if "sollen als kurze Clips" in erster:  # Foto 5 ist Ausschuss
        nummern = [int(n) for n in re.findall(r"Foto (\d+):", " ".join(t.get("text", "") for t in inhalt))]
        return {"bilder": [{"nr": n, "geeignet": n != 5, "note": 8, "x": 70, "y": 40, "motiv": f"Fotomotiv {n}"}
                           for n in nummern]}
    if "Recherchiere" in erster:
        return {"fakten": "Altstadt: - gegründet 1256"}
    if "Du schreibst den gesprochenen Kommentar" in erster:
        clips = [int(n) for n in re.findall(r"^  Clip (\d+) ", erster, re.M)]
        return {"beitraege": [{"clip": 1, "text": "Im Juni 2024 durch Lissabon."}]
                + [{"clip": n, "text": f"Beitrag {n}: gegründet 1256, größer."} for n in clips[1:]]
                + [{"clip": clips[-1], "text": "Ein viel zu langer Satz. " * 30}],
                "titel": "Lissabon", "untertitel": "Juni 2024", "suno": "Warm acoustic, instrumental"}
    if "Prüfe jeden Satz" in erster:
        zeilen = re.findall(r"^(\d+) \| .*? \| (.*)$", erster.split("BEITRÄGE")[1], re.M)
        return {"beitraege": [{"nr": int(n), "in_ordnung": not t.startswith("Beitrag 2:"), "text": t}
                              for n, t in zeilen]}
    if "Zürichdeutsche" in erster:
        return {"beitraege": [{"nr": int(n), "text": "Züri " + t} for n, t in
                              re.findall(r"^(\d+) \| (.*)$", erster, re.M)]}
    if "gelungene Selfies" in erster:
        # Zuerst kommen die fünf Fotos, dann je Clip drei Bilder: Foto 5 und der erste Clip sind
        # Selfies, der zweite ein schwaches Porträt, das mittlere Bild ist jeweils das beste
        bilder = []
        for n in map(int, re.findall(r"Bild (\d+):", " ".join(t.get("text", "") for t in inhalt))):
            art, note = ("Selfie", 7 + (n == 7)) if n in (5, 6, 7, 8) else ("Porträt", 4) if n in (9, 10, 11) else ("nichts", 5)
            bilder.append({"nr": n, "art": art, "note": note})
        return {"bilder": bilder}
    return ton(text)


umgebung = starte_server(antwort)
Server.stimmen = [{"id": "ch_1", "gender": "male"}]


def hole(weg, daten=None, code=200, kopf=None):
    adresse, marke = basis_url.split("/?marke=")
    anfrage = urllib.request.Request(adresse + weg, headers=kopf or {"X-Marke": marke},
                                     data=None if daten is None else json.dumps(daten).encode())
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(anfrage) as a:
            inhalt = a.read()
            assert code == 200, (weg, inhalt)
            return json.loads(inhalt) if a.headers["Content-Type"] == "application/json" else inhalt
    except urllib.error.HTTPError as e:
        inhalt = e.read().decode()
        assert e.code == code, (weg, e.code, inhalt)
        return inhalt


def warte(bis=("fertig",), frist=240):
    ende = time.time() + frist
    while (s := hole("/api/stand"))["zustand"] == "laeuft":
        assert time.time() < ende, s["protokoll"][-5:]
        time.sleep(0.2)
    assert s["zustand"] in bis, (s["zustand"], s["meldung"], s["protokoll"][-15:])
    return s


def strom(datei):
    """Breite, Höhe, Bildrate und Tonspuren eines Clips."""
    s = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height,"
                                   "r_frame_rate", "-of", "json", str(datei)], capture_output=True, check=True)
                   .stdout)["streams"]
    v = next(x for x in s if x["codec_type"] == "video")
    return v["width"], v["height"], v["r_frame_rate"], sum(x["codec_type"] == "audio" for x in s)


def dauer(datei):
    return float(subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                 "stream=duration", "-of", "csv=p=0", str(datei)], capture_output=True,
                                text=True, check=True).stdout)


with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
    quelle = Path(tmp) / "Vidéo quelle"
    quelle.mkdir()
    befehle = []
    # Drei Reisetage; ein Clip über 15 s und einer mit 60 Bildern pro Sekunde
    for nr in range(12):
        rate, laenge = ("60", 9) if nr == 5 else ("30000/1001", 18 if nr == 2 else 9)
        befehle.append(subprocess.Popen([
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s=320x180:r={rate}", "-f", "lavfi", "-i",
            f"sine=f={300 + 40 * nr}", "-t", str(laenge), "-vf", f"hue=h={nr * 30}", "-g", "30",
            "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(quelle / f"DJI_{nr:04}.MP4")]))
    assert not any(p.wait() for p in befehle)
    for nr in range(12):
        zeit = datetime(2024, 6, 1 + nr // 4, 9 + nr % 4, tzinfo=timezone.utc).timestamp()
        os.utime(quelle / f"DJI_{nr:04}.MP4", (zeit, zeit))
    for nr, (muster, zeit) in enumerate([("testsrc=s=640x360", (1, 10)), ("smptebars=s=640x480", (1, 12)),
                                         ("mandelbrot=s=360x640", (2, 10)), ("rgbtestsrc=s=640x426", (3, 10)),
                                         ("testsrc2=s=640x360", (3, 11))], 1):
        datei = quelle / f"Foto {nr}.jpg"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", muster, "-frames:v", "1", str(datei)], check=True)
        zeit = datetime(2024, 6, *zeit, 30, tzinfo=timezone.utc).timestamp()
        os.utime(datei, (zeit, zeit))

    umgebung.update(LOCALAPPDATA=str(Path(tmp) / "merk"), XDG_CACHE_HOME=str(Path(tmp) / "merk"))
    p = subprocess.Popen([*PROGRAMM, "--kein-fenster"], stdout=subprocess.PIPE, encoding="utf-8", env=umgebung)
    try:
        basis_url = p.stdout.readline().strip()
        # Ein zweiter Start findet das laufende Programm
        zweiter = subprocess.run([*PROGRAMM, "--kein-fenster"], capture_output=True, encoding="utf-8", env=umgebung)
        assert zweiter.stdout.strip() == basis_url and zweiter.returncode == 0, zweiter

        # Andere Seiten und andere Ordner bleiben draussen
        hole("/api/start", code=403, kopf={"X-Marke": "falsch"})
        hole("/api/start", code=403, kopf={"X-Marke": basis_url.split("marke=")[1], "Host": "boese.example"})
        fremd = Path(tmp) / "fremd.jpg"
        fremd.write_bytes((quelle / "Foto 1.jpg").read_bytes())
        hole("/bild?pfad=" + urllib.parse.quote(str(fremd)), code=400)
        assert b"Neuer Reisefilm" in hole("/?marke=" + basis_url.split("marke=")[1])

        weg = "/api/pruefen?pfad=" + urllib.parse.quote(str(quelle))
        while not (fund := hole(weg))["fertig"]:
            time.sleep(0.1)
        assert (fund["videos"], fund["fotos"], fund["tage"], fund["freier_name"]) == (12, 5, 3, "Film"), fund
        assert hole("/bild?pfad=" + urllib.parse.quote(fund["bilder"][0]["pfad"]))[:2] == b"\xff\xd8"
        assert hole("/api/ordner?pfad=" + urllib.parse.quote(str(quelle)))["videos"] == 12

        angaben = {"film": "Film", "minuten": "0,7", "min": 4, "max": 6, "selfies": 2, "grenze": 1000,
                   "fotosekunden": 2.5}
        auftrag = {"quelle": str(quelle), "angaben": angaben}
        assert "anderen Namen" in hole("/api/starten", {**auftrag, "angaben": {"film": "Selfies"}}, 400)
        assert "Filmlänge" in hole("/api/starten", {**auftrag, "angaben": {**angaben, "minuten": "x"}}, 400)

        # Falscher Schlüssel: sofort eine klare Meldung
        Server.fehlercode = 400
        Server.modelle_gesperrt = True
        hole("/api/starten", auftrag)
        assert "lehnt den Schlüssel" in warte(("fehler",))["meldung"]
        Server.fehlercode, Server.modelle_gesperrt = None, False

        # Anhalten mitten in der Arbeit, danach geht es dort weiter
        verlangsamt[0] = 0.5
        hole("/api/starten", auftrag)
        while len(Server.anfragen) < 6:
            time.sleep(0.05)
        hole("/api/anhalten", {})
        warte(("angehalten",))
        verlangsamt[0] = 0.0
        assert json.loads((quelle / "Auswahl_Bewertung.json").read_text("utf-8"))["bewertungen"]

        # Nach Selfies und Fotos hält das Programm an. Vier Fotos belegen höchstens ein Viertel
        hole("/api/starten", auftrag)
        warte(("wartet",))
        sicht = hole("/api/fotos")
        ordner = quelle / "Foto_Clips"
        eins, zwei, drei, vier = (f for f in sicht["fotos"] if not f["art"])
        assert [f["datei"] for f in (eins, zwei, drei, vier)] == [f"Foto {n}.jpg" for n in (1, 2, 3, 4)], sicht
        selfiefoto = next(f for f in sicht["fotos"] if f["datei"] == "Foto 5.jpg")
        selfie, schwach = sorted((f for f in sicht["fotos"] if f["video"]), key=lambda f: f["schwach"])
        assert len(sicht["fotos"]) == 7 and selfiefoto["art"] == selfie["art"] == "Selfie", sicht
        assert schwach["art"] == "Porträt" and schwach["schwach"] and not selfie["schwach"], sicht
        zeiten = [f["zeit"] for f in sicht["fotos"]]
        assert zeiten == sorted(zeiten), zeiten
        assert not sicht["offen"] and not any(f["eigener"] for f in sicht["fotos"]), sicht
        assert not (quelle / "Film" / "Szenen_Zuschnitt").exists()
        for f in sicht["fotos"]:
            assert f["video"] or strom(f["clip"]) == (320, 180, "30000/1001", 0), f
            assert strom(f["clip"])[3] == f["video"] and abs(dauer(f["clip"]) - 2.5) < 0.04, f
            assert (ordner / f"{f['name']}.jpg").is_file()
        assert hole("/video?pfad=" + urllib.parse.quote(eins["clip"]))[4:8] == b"ftyp"
        hole("/video?pfad=" + urllib.parse.quote(str(quelle / "DJI_0000.MP4")), code=400)
        assert "schon ein Film" in hole("/api/starten", auftrag, 400)

        # Eigene Clips mit anderem Namen, Format, anderer Bildrate und mit Ton: Foto 3 (Hochformat, vom
        # Dienst beschnitten) wird am Bild erkannt, ein fremdes Bild nicht. Halb kopierte warten.
        def eigener(name, bild, filter_, sekunden):
            subprocess.run(["ffmpeg", "-v", "error", "-loop", "1", "-framerate", "24", "-i", str(bild), "-f", "lavfi",
                            "-i", "sine", "-t", str(sekunden), "-vf", filter_, "-pix_fmt", "yuv420p",
                            str(ordner / name)], check=True)
        eigener("Langsame_Fahrt_202701011530.mp4", quelle / "Foto 3.jpg", "crop=360:202,scale=1280:720", 4)
        eigener("download (3).mp4", quelle / "Foto 5.jpg", "negate,scale=720:720", 3)
        (ordner / "halb.mp4").write_bytes((ordner / "download (3).mp4").read_bytes()[:3000])
        sicht = hole("/api/fotos")
        assert [f["name"] for f in sicht["fotos"] if f["eigener"]] == [drei["name"]], sicht
        assert {o["name"]: o["lesbar"] for o in sicht["offen"]} == {"download (3).mp4": True, "halb.mp4": False}
        assert "noch nicht lesen" in hole("/api/weiter", {"weg": []}, 400)
        (ordner / "halb.mp4").unlink()
        hole("/api/zuordnen", {"clip": "download (3).mp4", "foto": vier["name"]})
        sicht = hole("/api/fotos")
        vier = next(f for f in sicht["fotos"] if f["name"] == vier["name"])
        assert not sicht["offen"] and vier["eigener"] and abs(vier["sekunden"] - 3) < .1

        # Ein schwaches Selfie fliegt im Ordner raus, Foto 2 wird abgewählt
        Path(schwach["clip"]).unlink()
        assert not next(f for f in hole("/api/fotos")["fotos"] if f["name"] == schwach["name"])["da"]
        hole("/api/weiter", {"weg": [zwei["name"]]})
        s = warte()  # kein zweiter Halt, die Fotos sind bestätigt
        film, e = quelle / "Film", s["ergebnis"]
        print("\n".join(s["protokoll"]))
        assert [x["stand"] for x in s["schritte"]] == ["fertig"] * 9, s["schritte"]
        clips = sorted((film / "Szenen_Zuschnitt").iterdir())
        laenge = sum(map(dauer, clips))
        assert abs(laenge - 42) <= 9, laenge
        assert [c.name for c in clips] == sorted(c.name for c in clips) and clips[0].name.startswith("20240601_")
        im_film = {c.name: c for c in clips if c.stem.endswith("_Foto")}
        assert sorted(im_film) == sorted(f"{f['name']}.mp4" for f in (eins, drei, vier, selfiefoto))
        assert (e["fotos"], e["selfies"]) == (3, 2), e
        assert all(strom(c) == (320, 180, "30000/1001", 0) for c in im_film.values())
        assert all(abs(dauer(c) - soll) < 0.06 for c, soll in zip(im_film.values(), (2.5, 4, 3, 2.5))), im_film
        # Das Selfie-Video ist genau einmal im Film, das gelöschte gar nicht
        def vorkommen(f, ordner):
            return [c.name for c in ordner.iterdir() if Path(f["datei"]).stem in c.name]
        szenen = film / "Szenen_Zuschnitt"
        assert vorkommen(selfie, szenen) == [selfie["name"] + ".mp4"] and strom(szenen / f"{selfie['name']}.mp4")[3] == 1
        assert not vorkommen(schwach, szenen) and not vorkommen(schwach, film / "Szenen_Auswahl")
        reihe = [c.name for c in clips]  # Foto 1 um 10.30 Uhr UTC: nach DJI_0001, vor DJI_0002
        # (welche Videos dabei sind, hängt davon ab, welche davon Selfies wurden)
        stelle = reihe.index(eins["name"] + ".mp4")
        frueh = [bool(re.search("DJI_000[01]", n)) for n in reihe]
        assert all(frueh[:stelle]) and not any(frueh[stelle:]), reihe
        assert "Fotomotiv 3" in " ".join(t.get("text", "") for a in Server.anfragen
                                         for t in a["input"][0]["content"] if "Du schreibst den" in t.get("text", ""))
        with wave.open(str(film / "Kommentar.wav")) as w:
            assert abs(w.getnframes() / w.getframerate() - laenge) < 0.05
        assert abs(dauer(film / "Titelspur" / "Titelspur.mov") - laenge) < 0.1
        kommentar = (film / "Kommentar.txt").read_text("utf-8-sig")
        assert "Züri Im Juni 2024" in kommentar and "Beitrag 2:" not in kommentar, kommentar
        assert "viel zu langer" not in kommentar and "ß" not in kommentar, kommentar
        titel = (film / "Titelspur" / "Titel.txt").read_text("utf-8-sig")
        assert "Lissabon | Juni 2024" in titel and "Altstadt, Lissabon" in titel, titel
        assert "Hafen" not in titel and "Tempel" not in titel, titel  # nicht sicher
        assert {o["ort"] for o in e["orte"]} <= {"Hafen", "Tempel"} and e["orte"], e["orte"]
        assert e["suno"] == "Warm acoustic, instrumental", e
        assert s["kosten"] > 0
        assert not (quelle / "Szenen_Auswahl").exists()  # alles vom Film liegt im Filmordner

        # Noch einmal mit gleichen Angaben: kostet nichts und ändert nichts
        vorher, saetze = len(Server.anfragen), len(gesprochen)
        stand = {c: c.stat().st_mtime_ns for c in clips}
        hole("/api/starten", auftrag)
        s = warte()
        assert len(Server.anfragen) == vorher and s["kosten"] == 0, (len(Server.anfragen), vorher)
        assert {c: c.stat().st_mtime_ns for c in clips} == stand

        # Ein berichtigter Ort steht danach im Film, und der geänderte Kommentar bleibt
        hole("/api/korrigieren", {"orte": [{"datei": o["datei"], "ort": "Kathedrale", "stadt": "Porto"}
                                           for o in e["orte"]]})
        hole("/api/starten", auftrag)
        s = warte()
        assert "Kathedrale, Porto" in (film / "Titelspur" / "Titel.txt").read_text("utf-8-sig")
        datei = film / "Kommentar.txt"
        datei.write_text(datei.read_text("utf-8-sig").replace("Züri Im Juni", "Ganz neu im Juni"), "utf-8-sig")
        saetze = len(gesprochen)
        hole("/api/starten", auftrag)
        warte()
        assert gesprochen[saetze:] == ["Ganz neu im Juni 2024 durch Lissabon."], gesprochen[saetze:]

        # "Fotos ändern": Foto 1 kommt als eigener Clip unter gleichem Namen, Foto 2 kommt dazu
        hole("/api/starten", {**auftrag, "fotos_zeigen": True})
        warte(("wartet",))
        stand = {f["name"]: (f["da"], f["dabei"]) for f in hole("/api/fotos")["fotos"]}
        assert stand.pop(zwei["name"]) == (True, False) and stand.pop(schwach["name"]) == (False, False), stand
        assert set(stand.values()) == {(True, True)} and len(stand) == 5, stand
        Path(eins["clip"]).write_bytes((ordner / "Langsame_Fahrt_202701011530.mp4").read_bytes())
        assert next(f for f in hole("/api/fotos")["fotos"] if f["name"] == eins["name"])["eigener"]
        hole("/api/weiter", {"weg": []})
        assert warte()["ergebnis"]["fotos"] == 4
        assert abs(dauer(film / "Szenen_Zuschnitt" / f"{eins['name']}.mp4") - 4) < 0.05
        with wave.open(str(film / "Kommentar.wav")) as w:
            laenge = sum(map(dauer, (film / "Szenen_Zuschnitt").iterdir()))
            assert abs(w.getnframes() / w.getframerate() - laenge) < 0.05

        # Dritter Film ohne Kontrolle: Gelöschtes bleibt weg, der Rest ist von selbst dabei
        hole("/api/starten", {**auftrag, "angaben": {**angaben, "film": "Ohne Halt", "kontrolle": False}})
        assert warte()["ergebnis"]["selfies"] == 2 and not Path(schwach["clip"]).exists()

        # Zweiter Film ohne Kommentar: der erste bleibt, wie er ist
        stand = {d: d.stat().st_mtime_ns for d in film.rglob("*") if d.is_file()}
        hole("/api/starten", {**auftrag, "angaben": {**angaben, "film": "Kurz", "minuten": 0.4,
                                                    "sprache": "ohne", "titel": "Mein | Titel", "selfies": 0, "fotos": 0}})
        s = warte()
        assert {d: d.stat().st_mtime_ns for d in film.rglob("*") if d.is_file()} == stand
        assert not (quelle / "Kurz" / "Kommentar.wav").exists() and s["ergebnis"]["titel"] == "Mein Titel"
        assert [x["stand"] for x in s["schritte"]].count("ausgelassen") == 2

        # Die Kostengrenze hält die Arbeit an
        hole("/api/starten", {**auftrag, "angaben": {**angaben, "film": "Teuer", "sprache": "de",
                                                    "hinweis": "Neue Angabe", "grenze": 0.5,
                                                    "kontrolle": False}})
        assert "Kostengrenze" in warte(("fehler",))["meldung"]
    finally:
        p.kill()
        time.sleep(0.5)
print("Alle Prüfungen bestanden.")
