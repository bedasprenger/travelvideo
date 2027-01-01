#!/usr/bin/env python3
"""
reisefilm.py - Das Gesamtprogramm: einmal Angaben machen, dann entsteht das Filmmaterial von selbst.

Öffnet ein Fenster (Microsoft Edge im App-Modus, die Seite kommt von diesem Programm und ist nur
auf diesem PC erreichbar) und führt danach die Teilprogramme 01 bis 08 nacheinander aus.

Alles zu einem Film liegt in einem eigenen Unterordner des Quellordners, z. B.
"E:\\Videoquelle\\Film". Ein zweiter Film bekommt einen anderen Namen, der erste bleibt unberührt.
Jedes Teilprogramm merkt sich fertige Arbeit: Nach einem Abbruch geht es dort weiter.

Aufruf:
  python reisefilm.py                 Fenster öffnen
  python reisefilm.py --kein-fenster  nur die Adresse ausgeben (für Tests)
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.request
import webbrowser
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

HIER = Path(__file__).resolve().parent


def lade(name: str):
    """Lädt ein Teilprogramm (die Namen beginnen mit einer Ziffer, "import" geht daher nicht)."""
    spec = importlib.util.spec_from_file_location("teil_" + name, HIER / f"{name}.py")
    modul = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(HIER))
    spec.loader.exec_module(modul)
    return modul


k5 = lade("05_kommentar")
f9 = lade("09_fotos")
s2 = k5.s2

FILMDATEI = "Film.json"
KORREKTUREN = "Route_Korrekturen.json"
FOTOS = {".jpg", ".jpeg"}
RESERVIERT = {"vorbereitet", "foto_clips", "szenen_auswahl", "szenen_zuschnitt", "titelspur", "selfies",
              "kommentar_teile", "con", "prn", "aux", "nul"}
SCHRITTE = [("teilen", "Clips vorbereiten"), ("bewerten", "Aufnahmen beurteilen"),
            ("fotos", "Fotos und Selfies bereitlegen"), ("auswahl", "Schönste Szenen auswählen"),
            ("zuschnitt", "Auf Höhepunkte zuschneiden"), ("route", "Reiseroute ermitteln"),
            ("texte", "Kommentar schreiben"), ("stimme", "Kommentar sprechen"),
            ("titel", "Titelspur zeichnen")]
AUFSCHLAG = 1.33        # so viel länger muss die Auswahl sein, damit sie nach dem Zuschnitt passt
ABWEICHUNG = 0.05       # diese Abweichung von der Wunschlänge ist in Ordnung
RUNDEN = 3
RUHE = 300              # so viele Sekunden ohne Fenster, dann beendet sich das Programm
VERSTECKT = s2.VERSTECKT
FOTOANTEIL = 0.25       # höchstens so viel der Filmlänge zeigt Fotos
FLOW = "https://labs.google/fx/tools/flow"
VORGABEN = {"film": "Film", "titel": "", "untertitel": "", "minuten": 20.0, "sprache": "zh",
            "hinweis": "", "selfies": True, "fotos": 20, "fotosekunden": 5.0, "kontrolle": True,
            "min": 5.0, "max": 10.0, "mindestnote": 5.0,
            "modell": s2.STANDARDMODELL, "grenze": 15.0}


class Anhalten(Exception):
    """Der Benutzer hat angehalten."""


def lies_json(datei: Path, sonst):
    try:
        return json.loads(datei.read_text("utf-8"))
    except (OSError, ValueError):
        return sonst


def merkordner() -> Path:
    basis = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"
    ordner = Path(basis) / "Reisefilm"
    ordner.mkdir(parents=True, exist_ok=True)
    return ordner


def pruefe_angaben(roh: dict) -> dict:
    """Macht aus den Eingaben des Fensters gültige Werte oder erklärt, was nicht stimmt."""
    a = {**VORGABEN, **{k: roh[k] for k in VORGABEN if k in roh}}
    for feld, name, klein, gross in (("minuten", "Die Filmlänge", 0.2, 180), ("min", "Die kürzeste Szene", 1, 60),
                                     ("max", "Die längste Szene", 1, 60),
                                     ("mindestnote", "Die Mindestnote", 1, 10),
                                     ("grenze", "Die Kostengrenze", 0, 1000),
                                     ("fotos", "Die Zahl der Fotos", 0, 200),
                                     ("fotosekunden", "Die Dauer je Foto", 1, 20)):
        try:
            a[feld] = float(str(a[feld]).replace(",", "."))
        except ValueError:
            raise s2.Abbruch(f"{name} muss eine Zahl sein.") from None
        if not klein <= a[feld] <= gross:
            raise s2.Abbruch(f"{name} muss zwischen {klein:g} und {gross:g} liegen.")
    a["fotos"], a["kontrolle"] = int(a["fotos"]), a["kontrolle"] is True
    a["selfies"] = str(a["selfies"]).lower() not in ("false", "0", "0.0", "")  # früher eine Anzahl
    if a["min"] > a["max"]:
        raise s2.Abbruch("Die kürzeste Szene darf nicht länger als die längste sein.")
    if a["sprache"] not in ("zh", "de", "ohne") or a["modell"] not in s2.PREISE:
        raise s2.Abbruch("Unbekannte Sprache oder unbekanntes Modell.")
    for feld in ("titel", "untertitel", "hinweis"):
        a[feld] = " ".join(str(a[feld]).replace("|", " ").split())
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", str(a["film"])).strip(" .")
    if not name or name.lower() in RESERVIERT:
        raise s2.Abbruch("Bitte einen anderen Namen für den Filmordner wählen.")
    a["film"] = name[:60]
    return a


# --------------------------------------------------------------------------
# Quellordner ansehen
# --------------------------------------------------------------------------

def hole_werkzeuge() -> tuple[str, str]:
    ffmpeg, ffprobe = s2.finde_programm("ffmpeg"), s2.finde_programm("ffprobe")
    if os.name == "nt" and not (ffmpeg and ffprobe):
        ffmpeg, ffprobe = k5.hole_ffmpeg(HIER)
    if not ffmpeg or not ffprobe:
        raise s2.Abbruch("ffmpeg fehlt auf diesem PC. Im Terminal eingeben: winget install Gyan.FFmpeg")
    return ffmpeg, ffprobe


def medien(ordner: Path) -> tuple[list[Path], list[Path]]:
    videos, fotos = [], []
    with os.scandir(ordner) as inhalt:
        for e in inhalt:
            endung = os.path.splitext(e.name)[1].lower()
            if ".tmp." not in e.name and endung in s2.ENDUNGEN | FOTOS and e.is_file():
                (fotos if endung in FOTOS else videos).append(Path(e.path))
    return sorted(videos), sorted(fotos)


def freier_name(quelle: Path) -> str:
    nr, name = 2, "Film"
    while (quelle / name).exists():
        name, nr = f"Film {nr}", nr + 1
    return name


class Pruefung:
    """Sieht den Quellordner im Hintergrund an: Umfang, Zeitraum, Vorschaubilder, Kosten."""

    def __init__(self, quelle: Path):
        self.quelle = quelle
        self.stand = {"pfad": str(quelle), "fertig": False, "fehler": "", "gelesen": 0, "gesamt": 0}
        self.dauer: dict[str, float] = {}
        threading.Thread(target=self.laufe, daemon=True).start()

    def laufe(self) -> None:
        try:
            self.stand.update(self.sammle(), fertig=True)
        except Exception as e:
            self.stand.update(fertig=True, fehler=str(e) or type(e).__name__)

    def sammle(self) -> dict:
        videos, fotos = medien(self.quelle)
        if not videos:
            raise s2.Abbruch("In diesem Ordner liegen keine Videos (mp4 oder mov).")
        self.stand["gesamt"] = len(videos)
        ffprobe = hole_werkzeuge()[1]

        def lies(datei: Path) -> float:
            try:
                dauer = s2.lies_dauer(ffprobe, datei)
            except s2.ClipFehler:
                dauer = 0.0  # das Teilprogramm 01 meldet die Datei später mit Namen
            self.dauer[str(datei)] = dauer
            self.stand["gelesen"] = len(self.dauer)
            return dauer

        with ThreadPoolExecutor(8) as pool:
            dauern = list(pool.map(lies, videos))
        zeiten = {v: s2.aufnahmezeit(v) for v in videos}
        reihe = sorted(videos, key=zeiten.get)
        lesbar = [v for v in reihe if self.dauer[str(v)]] or reihe
        bilder = [lesbar[i * len(lesbar) // 14] for i in range(14)] if len(lesbar) > 14 else lesbar

        vorbereitet = self.quelle / "Vorbereitet"
        groesse = sum(v.stat().st_size for v in videos)
        schon = sum(p.stat().st_size for p in medien(vorbereitet)[0]) if vorbereitet.is_dir() else 0
        filme = [{"name": d.name, "stand": f.get("stand", ""), "angaben": f.get("angaben", {})}
                 for d in sorted(self.quelle.iterdir()) if d.is_dir()
                 and (f := lies_json(d / FILMDATEI, None))]
        return {
            "videos": len(videos), "fotos": len(fotos), "sekunden": sum(dauern),
            "von": zeiten[reihe[0]].isoformat(), "bis": zeiten[reihe[-1]].isoformat(),
            "tage": len({z.date() for z in zeiten.values()}), "gb": groesse / 1e9,
            "gb_offen": max(0.0, groesse - schon) / 1e9,
            "gb_frei": shutil.disk_usage(self.quelle).free / 1e9,
            "bilder": [{"pfad": str(b), "zeit": zeiten[b].isoformat()} for b in bilder],
            "filme": filme, "freier_name": freier_name(self.quelle),
            "kosten": {m: self.kosten(m, videos, dauern, len(fotos)) for m in s2.PREISE}}

    def kosten(self, modell: str, videos: list[Path], dauern: list[float], fotos: int) -> dict:
        """Kosten in USD: fest, pro Filmminute und pro gesprochener Minute."""
        ein, aus = (p / 1e6 for p in s2.PREISE[modell])
        alt = s2.lade_speicher(self.quelle / s2.SPEICHERDATEI)["bewertungen"]
        bewertet = {re.sub(r"_part[12]$", "", Path(k.split("|")[0]).stem, flags=re.I).lower()
                    for k, b in alt.items() if b.get("modell") == modell and "portraet" in b}
        bild = s2.BILDER_PRO_SEKUNDE * s2.TOKEN_PRO_BILD
        offen = [d for v, d in zip(videos, dauern) if v.stem.lower() not in bewertet]
        anfragen = sum(2 if d > 15 else 1 for d in offen)
        fest = sum(offen) * bild * ein + anfragen * 700 * (ein + aus)
        fest += 60_000 * ein + 12_000 * aus               # Route mit Standbildern
        fest += 150_000 * ein + 45_000 * aus              # Recherche, Texte, Prüfung, Mundart
        fest += (min(fotos, 600) + 150) * (300 * ein + 40 * aus)  # Selfies
        noten = f9.lade_speicher(self.quelle)["noten"].values()
        neu = max(0, min(fotos, f9.MAX_FOTOS) - sum(n.get("modell") == modell for n in noten))
        return {"fest": fest, "fotos": neu * (300 * ein + 100 * aus), "pro_minute": AUFSCHLAG * 60 * bild * ein + 9 * 700 * (ein + aus),
                "stimme": 0.45 * 60 * k5.USD_PRO_SEKUNDE}


# --------------------------------------------------------------------------
# Der Arbeitsgang
# --------------------------------------------------------------------------

class Auftrag:
    def __init__(self, quelle: Path, angaben: dict, schluessel: str, fotos_zeigen: bool = False):
        self.quelle, self.angaben, self.schluessel = quelle, angaben, schluessel
        self.film = quelle / angaben["film"]
        self.zustand = "laeuft"
        self.meldung = ""
        self.hinweise: list[str] = []
        self.protokoll: deque[str] = deque(maxlen=400)
        self.schritte = [{"id": i, "name": n, "stand": "offen", "nr": 0, "von": 0, "text": "",
                          "beginn": 0.0, "dauer": 0.0, "rest": None} for i, n in SCHRITTE]
        if not angaben["selfies"]:  # nur Selfies brauchen die Noten der Videos, Fotos gehen sofort
            self.schritte.insert(0, self.schritte.pop(2))
        self.bild = self.bildtext = ""
        self.ergebnis: dict = {}
        self.begonnen = time.time()
        self.beendet = 0.0
        self.prozess: subprocess.Popen | None = None
        self.halt = threading.Event()
        self.fotos_zeigen = fotos_zeigen  # auch dann anhalten, wenn die Fotos schon bestätigt sind
        self.freigabe = threading.Event()
        self.sichtung: f9.Sichtung | None = None
        self.gewartet = 0.0
        self.zu_teuer = False
        self.kostendatei = merkordner() / f"kosten_{os.getpid()}_{int(time.time() * 1000)}.txt"
        self.kosten = 0.0

    def starte(self) -> None:
        threading.Thread(target=self.laufe, daemon=True).start()

    # -- Rahmen --

    def laufe(self) -> None:
        wach(True)
        try:
            self.arbeite()
            self.zustand = "fertig"
        except Anhalten:
            self.zustand, self.meldung = "angehalten", "Angehalten. Fertige Arbeit ist gespeichert."
        except (s2.Abbruch, s2.ClipFehler, OSError) as e:
            self.zustand, self.meldung = "fehler", str(e)
        except Exception as e:
            traceback.print_exc()
            self.zustand, self.meldung = "fehler", f"Unerwarteter Fehler: {type(e).__name__}: {e}"
        finally:
            wach(False)
            self.lies_kosten()
            self.beendet = time.time()
            for s in self.schritte:
                if s["stand"] == "laeuft":
                    s["stand"] = "fehler" if self.zustand == "fehler" else "offen"
            try:
                self.merke()
                self.kostendatei.unlink(missing_ok=True)
            except OSError:
                pass

    def merke(self) -> None:
        """Hält Angaben, Stand und Kosten im Filmordner fest."""
        if not self.film.is_dir():
            return
        datei = self.film / FILMDATEI
        alt = lies_json(datei, {})
        bisher = alt.get("kosten_frueher", 0.0) if alt.get("lauf") == self.begonnen else alt.get("kosten", 0.0)
        s2.speichere(datei, {**alt, "angaben": self.angaben, "stand": self.zustand,
                             "meldung": self.meldung, "hinweise": self.hinweise,
                             "lauf": self.begonnen, "kosten_frueher": bisher,
                             "kosten": bisher + self.kosten, "ergebnis": self.ergebnis})

    def lies_kosten(self) -> None:
        try:
            self.kosten = sum(float(z) for z in self.kostendatei.read_text("ascii").splitlines() if z)
        except (OSError, ValueError):
            pass  # noch nichts bezahlt oder gerade beim Schreiben

    def stoppe(self) -> None:
        self.halt.set()
        self.beende_prozess()

    def beende_prozess(self) -> None:
        """Beendet das Teilprogramm samt seinen ffmpeg-Prozessen."""
        p = self.prozess
        if not p or p.poll() is not None:
            return
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, **VERSTECKT)
        else:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    # -- Teilprogramme --

    def schritt(self, kennung: str) -> dict:
        return next(s for s in self.schritte if s["id"] == kennung)

    def beginne(self, kennung: str, text: str = "") -> dict:
        s = self.schritt(kennung)
        s.update(stand="laeuft", nr=0, von=0, text=text, beginn=time.time(), rest=None)
        return s

    def beende(self, kennung: str, text: str = "", stand: str = "fertig") -> None:
        s = self.schritt(kennung)
        s["dauer"] += time.time() - s["beginn"] if s["beginn"] else 0
        s.update(stand=stand, text=text, rest=None, nr=0, von=0, beginn=0.0)

    def rufe(self, kennung: str, programm: str, *optionen) -> None:
        """Startet ein Teilprogramm. Scheitern nur einzelne Clips, folgt ein zweiter Versuch."""
        for versuch in (1, 2):
            code, zeilen = self.fuehre_aus(kennung, programm, *optionen)
            if self.halt.is_set():
                raise Anhalten
            if self.zu_teuer:
                raise s2.Abbruch(
                    f"Die Kostengrenze von {s2.komma(self.angaben['grenze'], 2)} USD ist erreicht. Fertige "
                    "Arbeit ist gespeichert. Grenze erhöhen und fortsetzen.")
            if code == 0:
                return
            if code == 1 and programm in ("01_split", "02_select", "03_trim", "09_fotos"):
                if versuch == 1:
                    continue
                fehler = [z for z in zeilen if "FEHLER - " in z]
                namen = ", ".join(sorted({re.sub(r"^\[\d+/\d+\] ", "", z).split(": ")[0] for z in fehler}))
                self.hinweise.append(f"{self.schritt(kennung)['name']}: {len(fehler)} Aufnahmen liessen sich "
                                     f"nicht verarbeiten und fehlen ({namen[:300]}).")
                return
            text = "\n".join(zeilen)
            grund = text.rsplit("FEHLER: ", 1)[1] if "FEHLER: " in text else "\n".join(zeilen[-3:])
            # Diese Programme setzen beim zweiten Start fort; ein Aussetzer bei Google soll den
            # Film nicht über Nacht anhalten
            if versuch == 1 and re.search(r"(neu|noch einmal) starten", grund) and "Kontingent" not in grund:
                continue
            raise s2.Abbruch(grund.strip() or f"{programm} wurde unerwartet beendet (Code {code}).")

    def fuehre_aus(self, kennung: str, programm: str, *optionen) -> tuple[int, list[str]]:
        if self.halt.is_set():
            raise Anhalten
        s = self.schritt(kennung)
        # Das Fenster läuft mit pythonw.exe; die Teilprogramme brauchen das Python mit Ausgabe
        python = Path(sys.executable)
        if python.name.lower() == "pythonw.exe":
            python = python.with_name("python.exe")
        befehl = [str(python), "-X", "utf8", "-u", str(HIER / f"{programm}.py"), *map(str, optionen)]
        self.protokoll.append(f"--- {programm}")
        umgebung = {**os.environ, s2.SCHLUESSEL_NAME: self.schluessel, "PYTHONUTF8": "1",
                    "TRAVELVIDEO_KOSTENDATEI": str(self.kostendatei)}
        self.prozess = p = subprocess.Popen(
            befehl, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            encoding="utf-8", errors="replace", env=umgebung, start_new_session=os.name != "nt", **VERSTECKT)
        if self.halt.is_set():  # zwischen Prüfung und Start angehalten
            self.beende_prozess()
        fertig = threading.Event()

        def wache_ueber_kosten() -> None:
            while not fertig.wait(1):
                self.lies_kosten()
                if self.kosten > self.angaben["grenze"]:
                    self.zu_teuer = True
                    self.beende_prozess()
                    return

        threading.Thread(target=wache_ueber_kosten, daemon=True).start()
        zeilen: list[str] = []
        beginn, erste = time.time(), 0
        for zeile in p.stdout:
            zeile = zeile.rstrip()
            if not zeile:
                continue
            zeilen.append(zeile)
            self.protokoll.append(zeile)
            treffer = re.match(r"\[(\d+)/(\d+)\]\s*(.*)", zeile)
            if not treffer:
                if zeile.endswith("..."):
                    s["text"] = zeile
                continue
            nr, von, text = int(treffer[1]), int(treffer[2]), treffer[3]
            if von != s["von"] or nr <= s["nr"]:
                beginn, erste = time.time(), nr
            jetzt = time.time()
            rest = (jetzt - beginn) / (nr - erste) * (von - nr) if nr - erste >= 4 else None
            s.update(nr=nr, von=von, text=text, rest=rest)
            if datei := re.match(r"(.+?\.(?:mp4|mov|jpe?g))(?=:|$)", text, re.I):
                self.zeige_bild(datei[1], text[datei.end():].lstrip(": "))
        code = p.wait()
        fertig.set()
        self.lies_kosten()
        return code, zeilen

    def zeige_bild(self, name: str, text: str) -> None:
        for ordner in (self.film / "Szenen_Auswahl", self.quelle / "Vorbereitet", self.quelle,
                       self.quelle / f9.ORDNER):
            if (ordner / name).is_file():
                self.bild, self.bildtext = str(ordner / name), text
                return

    # -- Ablauf --

    def laenge(self, ordner: str) -> tuple[int, float]:
        videos = medien(self.film / ordner)[0]
        with ThreadPoolExecutor(8) as pool:
            return len(videos), sum(pool.map(lambda v: k5.bildlaenge(self.ffprobe, v), videos))

    def pruefe_zugang(self) -> None:
        """Fragt Gemini vorab, damit ein falscher Schlüssel nicht erst nach einer Stunde auffällt."""
        from google import genai
        from google.genai import types
        try:
            client = genai.Client(api_key=self.schluessel, http_options=types.HttpOptions(
                timeout=60_000, retry_options=types.HttpRetryOptions(attempts=3, initial_delay=1)))
            next(iter(client.models.list()), None)
        except Exception as e:
            fehler = s2.deute_fehler(e)
            raise s2.Abbruch(str(fehler) if isinstance(fehler, s2.Abbruch) else
                             f"Gemini ist nicht erreichbar. Besteht eine Internetverbindung? {fehler}") from None

    def raeume_reste_auf(self) -> None:
        """Entfernt halbe Dateien eines abgebrochenen Laufs; 03_trim würde sonst auf sie warten."""
        for ordner in ("Szenen_Auswahl", "Szenen_Zuschnitt", "Selfies"):
            if (self.film / ordner).is_dir():
                for rest in (self.film / ordner).glob("*.tmp.*"):
                    rest.unlink(missing_ok=True)

    def arbeite(self) -> None:
        a, film, quelle = self.angaben, self.film, self.quelle
        self.beginne(self.schritte[0]["id"], "Prüfe Werkzeuge und Zugang zu Gemini ...")
        self.ffmpeg, self.ffprobe = hole_werkzeuge()
        if not self.schluessel:
            raise s2.Abbruch("Es fehlt der Gemini-Schlüssel.")
        self.pruefe_zugang()
        film.mkdir(exist_ok=True)
        vorher = lies_json(film / FILMDATEI, {})
        self.raeume_reste_auf()
        self.merke()

        modell = ("--modell", a["modell"])
        for s in list(self.schritte[:3]):
            self.beginne(s["id"], s["text"])
            if s["id"] == "teilen":
                self.rufe("teilen", "01_split", quelle)
                self.beende("teilen")
            elif s["id"] == "bewerten":
                self.rufe("bewerten", "02_select", quelle, "--ja", "--nur-bewerten", *modell)
                self.beende("bewerten")
            else:
                foto_sekunden = self.baue_fotos()
        self.waehle_szenen(vorher, foto_sekunden)

        self.beginne("route")
        self.rufe("route", "04_route", quelle, "--ja", *modell, f"--hinweis={a['hinweis']}")
        route = self.uebernimm_route()
        self.beende("route", f"{len({s['tag'] for s in route})} Reisetage, {len(route)} Stationen")

        self.beginne("texte")
        self.rufe("texte", "07_texte", film, "--quelle", quelle, "--sprache", a["sprache"], *modell,
                  f"--titel={a['titel']}", f"--untertitel={a['untertitel']}", f"--hinweis={a['hinweis']}")
        self.beende("texte")

        if a["sprache"] == "ohne":
            # Sonst würden die Ortsnamen den Sätzen eines früheren Kommentars ausweichen
            (film / k5.TABELLE).unlink(missing_ok=True)
            self.beende("stimme", "ohne Kommentar", "ausgelassen")
        else:
            self.beginne("stimme")
            self.rufe("stimme", "05_kommentar", film, "--text", film / k5.TEXTDATEI,
                      "--sprache", a["sprache"], "--ja")
            self.beende("stimme")

        self.beginne("titel")
        self.rufe("titel", "06_titel", film, "--ja")
        self.beende("titel")

        self.ergebnis = self.fasse_zusammen(route)

    def baue_fotos(self) -> float:
        """Fotos und Selfies suchen, umwandeln, ansehen lassen, einbauen. Liefert ihre Filmzeit."""
        a = self.angaben
        # In einem kurzen Film sollen die Fotos die Videos nicht verdrängen
        anzahl = min(a["fotos"], int(a["minuten"] * 60 * FOTOANTEIL / a["fotosekunden"]))
        if not medien(self.quelle)[1]:
            anzahl = 0
        selfies = []
        if a["selfies"]:
            selfies = ["--selfies"]  # scheitert die Suche, gilt die Liste von früher
            try:
                self.rufe("fotos", "08_selfies", self.quelle, "--film", self.film, "--modell", a["modell"])
            except s2.Abbruch as e:  # der Film ist auch ohne sie vollständig
                self.hinweise.append(f"Selfies fehlen: {e}")
        # Auch ohne Fotos: Ein früherer Durchgang kann welche eingebaut haben
        if anzahl or selfies or (self.film / f9.FILMDATEI).exists():
            self.rufe("fotos", "09_fotos", self.quelle, "--film", self.film, "--anzahl", anzahl,
                      "--sekunden", a["fotosekunden"], "--modell", a["modell"], *selfies)
            self.sichtung = f9.Sichtung(self.quelle, self.film, self.ffmpeg, self.ffprobe)
            stand = lies_json(self.film / f9.FILMDATEI, {})
            namen = [f["name"] for f in stand["wahl"]]
            if namen and (self.fotos_zeigen or a["kontrolle"] and stand.get("bestaetigt") != namen):
                self.warte_auf_freigabe()
            elif stand.get("bestaetigt") != namen:  # ohne Kontrolle bleiben schwache neue Selfies draussen
                neu = {f["name"] for f in stand["wahl"] if f["schwach"]} - set(stand.get("bestaetigt", []))
                self.bestaetige(sorted({*stand.get("weg", []), *neu}))
            self.rufe("fotos", "09_fotos", self.quelle, "--film", self.film, "--einbauen")
        fotos = [v for v in medien(self.film / "Szenen_Zuschnitt")[0] if v.stem.endswith((f9.ENDE, f9.ENDE_SELFIE))] \
            if (self.film / "Szenen_Zuschnitt").is_dir() else []
        if not fotos:
            self.beende("fotos", "nicht gewünscht" if not (a["fotos"] or a["selfies"]) else "nichts Passendes", "ausgelassen")
            return 0.0
        sekunden = sum(k5.bildlaenge(self.ffprobe, v) for v in fotos)
        self.beende("fotos", f"{len(fotos)} Aufnahmen, {k5.zeige_zeit(sekunden)} min")
        return sekunden

    def warte_auf_freigabe(self) -> None:
        """Hält an, bis die Foto-Clips angesehen und allenfalls ersetzt sind."""
        self.schritt("fotos").update(text="Warten auf deine Kontrolle", nr=0, von=0, rest=None)
        beginn = time.time()
        self.zustand = "wartet"
        self.merke()
        wach(False)
        try:
            while not self.freigabe.wait(0.5):
                if self.halt.is_set():
                    raise Anhalten
        finally:
            dauer = time.time() - beginn
            self.gewartet += dauer
            self.schritt("fotos")["beginn"] += dauer
        wach(True)
        self.zustand = "laeuft"
        self.merke()

    def bestaetige(self, weg: list[str]) -> None:
        datei = self.film / f9.FILMDATEI
        stand = lies_json(datei, {})
        s2.speichere(datei, {**stand, "weg": weg, "bestaetigt": [f["name"] for f in stand["wahl"]]})

    def gib_frei(self, weg: list[str]) -> None:
        self.bestaetige(weg)
        self.zustand = "laeuft"
        self.freigabe.set()

    def waehle_szenen(self, vorher: dict, foto_sekunden: float) -> None:
        """Wählt und schneidet, bis die Filmlänge passt. Nur neu dazugekommene Clips kosten."""
        a = self.angaben
        ganz = a["minuten"] * 60
        ziel = max(ganz - foto_sekunden, ganz * 0.2)  # so viel Zeit bleibt für die Videos
        fuer = [*(a[k] for k in ("minuten", "min", "max", "mindestnote", "modell")), round(foto_sekunden)]
        zuletzt = vorher.get("auswahl", {})
        minuten = zuletzt["minuten"] if zuletzt.get("fuer") == fuer else ziel / 60 * AUFSCHLAG
        self.uebernimm_stellen()
        auswahl_davor = 0.0
        for runde in range(1, RUNDEN + 1):
            zusatz = f"Länge angleichen, Durchgang {runde} ..." if runde > 1 else ""
            self.beginne("auswahl", zusatz)
            self.rufe("auswahl", "02_select", self.quelle, "--ziel", self.film, "--ja",
                      "--ohne", self.film / f9.FILMDATEI,
                      "--minuten", f"{minuten:.3f}", "--mindestnote", a["mindestnote"],
                      "--modell", a["modell"])
            anzahl, auswahl = self.laenge("Szenen_Auswahl")
            self.beende("auswahl", f"{anzahl} Szenen")
            self.beginne("zuschnitt", zusatz)
            self.rufe("zuschnitt", "03_trim", self.film, "--ja", "--min", a["min"], "--max", a["max"],
                      "--modell", a["modell"])
            film = self.laenge("Szenen_Zuschnitt")[1] - foto_sekunden
            self.beende("zuschnitt", f"{anzahl} Szenen, {k5.zeige_zeit(film)} min")
            s2.speichere(self.film / FILMDATEI, {**lies_json(self.film / FILMDATEI, {}),
                                                 "auswahl": {"fuer": fuer, "minuten": minuten}})
            if film <= 0 or abs(film - ziel) <= max(ABWEICHUNG * ganz, 8):
                return
            if film < ziel and auswahl <= auswahl_davor + 1:
                break  # mehr gute Szenen gibt es nicht
            auswahl_davor = auswahl
            if runde < RUNDEN:
                minuten = auswahl * ziel / film / 60
        wort = "kürzer" if film < ziel else "länger"
        self.hinweise.append(f"Der Film ist mit {k5.zeige_zeit(film + foto_sekunden)} min {wort} als gewünscht"
                             + (", weil es nicht mehr genügend gute Szenen gibt." if film < ziel else
                                ", weil Fotos und Selfies so viel Platz brauchen." if foto_sekunden > ganz / 2
                                else "."))

    def uebernimm_stellen(self) -> None:
        """Höhepunkte, die für einen anderen Film schon gesucht und bezahlt wurden, gelten weiter."""
        name = "Zuschnitt_Stellen.json"
        ziel = self.film / name
        if ziel.exists():
            return
        stellen = {}
        for datei in [self.quelle / name, *sorted(self.quelle.glob(f"*/{name}"))]:
            stellen |= lies_json(datei, {}).get("stellen", {})
        if stellen:
            s2.speichere(ziel, {"stellen": stellen, "erstellt": {}})

    def uebernimm_route(self) -> list[dict]:
        """Kopiert die Route in den Filmordner und trägt Bedienerkorrekturen ein."""
        route = json.loads((self.quelle / "Route.json").read_text("utf-8"))
        for k in lies_json(self.quelle / KORREKTUREN, []):
            for s in route["stationen"]:
                if k["datei"] in s["dateien"]:
                    bekannt = bool(k["ort"] or k["stadt"])
                    s.update(ort=k["ort"], stadt=k["stadt"], beleg="von dir eingetragen",
                             sicherheit="sicher" if bekannt else "unsicher")
        s2.speichere(self.film / "Route.json", route)
        return route["stationen"]

    def fasse_zusammen(self, route: list[dict]) -> dict:
        anzahl, sekunden = self.laenge("Szenen_Zuschnitt")
        # Nur Stationen, die im Film vorkommen; ihr Bild zeigt, worum es geht
        im_film = {}
        for v in medien(self.film / "Szenen_Zuschnitt")[0]:
            stamm = re.sub(r"(_part\d+)?(_(Foto|Selfie))?$", "", v.stem, count=1, flags=re.I)
            im_film[re.sub(r"^\d{8}_\d{6}_(?=.)", "", stamm)] = im_film[stamm] = str(v)
        orte = []
        for s in route:
            bild = next((im_film[Path(d).stem] for d in s["dateien"] if Path(d).stem in im_film), None)
            if bild and (s["sicherheit"] != "sicher" or s["beleg"] == "von dir eingetragen"):
                orte.append({"datei": s["dateien"][0], "zeit": s["von"], "ort": s["ort"],
                             "stadt": s["stadt"], "land": s["land"], "sicherheit": s["sicherheit"],
                             "beleg": s["beleg"], "bild": bild})
        suno = (self.film / "Suno_Prompt.txt").read_text("utf-8-sig").split("\n\n", 1)
        titel = next((z.split("|") for z in (self.film / "Titelspur/Titel.txt").read_text(
            "utf-8-sig").splitlines() if "| Titel |" in z and z[0] != "#"), ["", "", "", "", ""])
        drin = [f for f in lies_json(self.film / f9.FILMDATEI, {}).get("wahl", [])
                if (self.film / "Szenen_Zuschnitt" / f"{f['name']}.mp4").is_file()]
        selfies = sum(bool(f["art"]) for f in drin)
        return {"clips": anzahl, "fotos": len(drin) - selfies, "selfies": selfies, "sekunden": sekunden, "orte": orte, "suno": suno[-1].strip(),
                "suno_hinweis": suno[0], "titel": titel[3].strip(), "untertitel": titel[4].strip(),
                "kommentar": self.angaben["sprache"] != "ohne"}

    def zeige(self) -> dict:
        jetzt = time.time()
        return {"zustand": self.zustand, "meldung": self.meldung, "hinweise": self.hinweise,
                "quelle": str(self.quelle), "film": str(self.film), "angaben": self.angaben,
                "kosten": self.kosten, "bild": self.bild, "bildtext": self.bildtext, "ergebnis": self.ergebnis,
                "dauer": (self.beendet or jetzt) - self.begonnen - self.gewartet,
                "schritte": [{**s, "dauer": s["dauer"] + (jetzt - s["beginn"] if s["beginn"]
                                                          and s["stand"] == "laeuft" and self.zustand != "wartet" else 0)}
                             for s in self.schritte],
                "protokoll": list(self.protokoll)[-120:]}


def wach(an: bool) -> None:
    """Hält den PC wach, solange gearbeitet wird; der Bildschirm darf ausgehen."""
    if os.name == "nt":
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | (1 if an else 0))


# --------------------------------------------------------------------------
# Verbindung zum Fenster
# --------------------------------------------------------------------------

class Programm:
    def __init__(self):
        self.marke = secrets.token_urlsafe(24)
        self.sperre = threading.Lock()
        self.pruefung: Pruefung | None = None
        self.auftrag: Auftrag | None = None
        self.gesehen = time.time()
        self.bilder = Path(tempfile.mkdtemp(prefix="reisefilm_"))
        self.bildsperre = threading.Semaphore(3)
        self.fotosperre = threading.Lock()

    def schluessel(self) -> str:
        """Der Schlüssel; ein frisch in Windows eingetragener gilt ohne Neuanmeldung."""
        wert = os.environ.get(s2.SCHLUESSEL_NAME, "").strip()
        if not wert and os.name == "nt":
            import winreg
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
                    wert = str(winreg.QueryValueEx(k, s2.SCHLUESSEL_NAME)[0]).strip()
            except OSError:
                pass
        return wert

    def start(self) -> dict:
        standard = str(s2.STANDARDORDNER) if s2.STANDARDORDNER.is_dir() else ""
        letzter = lies_json(merkordner() / "zuletzt.json", {}).get("quelle", "")
        return {"vorgaben": VORGABEN, "modelle": list(s2.PREISE), "schluessel": bool(self.schluessel()),
                "schluessel_name": s2.SCHLUESSEL_NAME,
                "quelle": letzter if letzter and Path(letzter).is_dir() else standard,
                "auftrag": self.auftrag.zeige() if self.auftrag else None}

    def ordner(self, pfad: str) -> dict:
        """Unterordner zum Auswählen; ohne Pfad die Laufwerke."""
        if not pfad:
            if os.name == "nt":
                wurzeln = [f"{b}:\\" for b in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if Path(f"{b}:\\").exists()]
            else:
                wurzeln = ["/"]
            return {"pfad": "", "oben": None, "videos": 0, "fotos": 0,
                    "ordner": [{"name": w, "pfad": w} for w in [*wurzeln, str(Path.home())]]}
        ort = Path(pfad.strip().strip('"'))
        if not ort.is_dir():
            raise s2.Abbruch(f"Ordner nicht gefunden: {ort}")
        ort = ort.resolve()
        unter = []
        with os.scandir(ort) as inhalt:
            for e in inhalt:
                try:
                    if e.is_dir() and not e.name.startswith((".", "$")) \
                            and e.name != "System Volume Information":
                        unter.append({"name": e.name, "pfad": e.path})
                except OSError:
                    pass
        videos, fotos = medien(ort)
        return {"pfad": str(ort), "oben": "" if ort.parent == ort else str(ort.parent),
                "ordner": sorted(unter, key=lambda u: u["name"].lower()),
                "videos": len(videos), "fotos": len(fotos)}

    def pruefe(self, pfad: str, neu: bool) -> dict:
        ort = Path(pfad.strip().strip('"'))
        if not pfad.strip() or not ort.is_dir():
            raise s2.Abbruch(f"Ordner nicht gefunden: {pfad}")
        ort = ort.resolve()
        with self.sperre:
            if neu or not self.pruefung or self.pruefung.quelle != ort:
                self.pruefung = Pruefung(ort)
            return self.pruefung.stand

    def starte(self, daten: dict) -> dict:
        angaben = pruefe_angaben(daten.get("angaben", {}))
        quelle = Path(str(daten.get("quelle", "")).strip().strip('"'))
        if not str(daten.get("quelle", "")).strip() or not quelle.is_dir():
            raise s2.Abbruch("Bitte zuerst den Ordner mit den Aufnahmen wählen.")
        quelle = quelle.resolve()
        film = quelle / angaben["film"]
        if film.exists() and not (film / FILMDATEI).exists() and any(film.iterdir()):
            raise s2.Abbruch(f'Den Ordner "{film.name}" gibt es schon, er gehört aber nicht zu diesem '
                             "Programm. Bitte einen anderen Namen wählen.")
        schluessel = str(daten.get("schluessel") or "").strip() or self.schluessel()
        if not schluessel:
            raise s2.Abbruch("Es fehlt der Gemini-Schlüssel.")
        with self.sperre:
            if self.auftrag and self.auftrag.zustand in ("laeuft", "wartet"):
                raise s2.Abbruch("Es entsteht gerade schon ein Film.")
            self.auftrag = Auftrag(quelle, angaben, schluessel, daten.get("fotos_zeigen") is True)
            self.auftrag.starte()
        s2.speichere(merkordner() / "zuletzt.json", {"quelle": str(quelle)})
        return self.auftrag.zeige()

    def korrigiere(self, daten: dict) -> dict:
        """Merkt sich richtiggestellte Orte im Quellordner; sie gelten für jeden Film daraus."""
        auftrag = self.auftrag
        if not auftrag or auftrag.zustand in ("laeuft", "wartet"):
            raise s2.Abbruch("Im Moment lassen sich keine Orte ändern.")
        datei = auftrag.quelle / KORREKTUREN
        alle = {k["datei"]: k for k in lies_json(datei, [])}
        for k in daten.get("orte", []):
            alle[str(k["datei"])] = {f: " ".join(str(k[f]).replace("|", " ").split())
                                     for f in ("datei", "ort", "stadt")}
        s2.speichere(datei, list(alle.values()))
        return {}

    def wartender(self) -> Auftrag:
        if not self.auftrag or self.auftrag.zustand != "wartet" or self.auftrag.freigabe.is_set():
            raise s2.Abbruch("Im Moment gibt es keine Fotos zu prüfen.")
        return self.auftrag

    def fotos(self) -> dict:
        auftrag = self.wartender()
        with self.fotosperre:  # eine Sichtung nach der anderen; das Fenster fragt alle zwei Sekunden
            return auftrag.sichtung.sichte()

    def ordne_zu(self, daten: dict) -> dict:
        """Merkt sich, zu welchem Foto ein nicht erkannter Clip gehört."""
        datei = self.wartender().film / f9.FILMDATEI
        with self.fotosperre:
            stand = lies_json(datei, {})
            if daten["foto"] not in {f["name"] for f in stand["wahl"]}:
                raise s2.Abbruch("Dieses Foto gehört nicht zum Film.")
            s2.speichere(datei, {**stand, "zuordnung": {**stand.get("zuordnung", {}),
                                                        str(daten["clip"]): daten["foto"]}})
        return {}

    def weiter(self, daten: dict) -> dict:
        auftrag = self.wartender()
        with self.fotosperre:
            if any(not o["lesbar"] for o in auftrag.sichtung.sichte()["offen"]):
                raise s2.Abbruch("Ein Clip lässt sich noch nicht lesen. Wird er noch kopiert? "
                                 "Sonst bitte aus dem Ordner entfernen.")
            auftrag.gib_frei([str(n) for n in daten.get("weg", [])])
        return {}

    def video(self, pfad: str) -> bytes:
        """Ein Foto-Clip zum Abspielen im Fenster."""
        datei = Path(pfad).resolve()
        if not self.auftrag or datei.parent != (self.auftrag.quelle / f9.ORDNER).resolve() \
                or datei.suffix.lower() not in s2.ENDUNGEN or datei.stat().st_size > 500e6:
            raise s2.Abbruch("Kein Video")
        return datei.read_bytes()

    def oeffne(self, was: str) -> dict:
        if was == "flow":  # im gewohnten Browser, dort besteht die Anmeldung bei Google
            webbrowser.open(FLOW)
            return {}
        if not self.auftrag:
            raise s2.Abbruch("Es gibt noch keinen Film.")
        ziele = {"film": "", "szenen": "Szenen_Zuschnitt", "titel": "Titelspur",
                 "kommentar": k5.TEXTDATEI, "titeltext": "Titelspur/Titel.txt"}
        ziel = self.auftrag.quelle / f9.ORDNER if was == "fotos" else self.auftrag.film / ziele[was]
        if not ziel.exists():
            raise s2.Abbruch(f"Nicht gefunden: {ziel}")
        if os.name == "nt":
            os.startfile(ziel)
        return {}

    def bild(self, pfad: str, breite: int) -> bytes:
        """Kleines Standbild einer Aufnahme aus dem gewählten Quellordner, nur aus diesem."""
        datei = Path(pfad).resolve()
        erlaubt = [x.quelle for x in (self.pruefung, self.auftrag) if x]
        if datei.suffix.lower() not in s2.ENDUNGEN | FOTOS or not datei.is_file() \
                or not any(datei.is_relative_to(q) for q in erlaubt):
            raise s2.Abbruch("Kein Bild")
        breite = min(1600, max(80, breite))
        ziel = self.bilder / (hashlib.sha256(f"{datei}|{s2.kennung(datei)}|{breite}".encode()).hexdigest()
                              + ".jpg")
        with self.bildsperre:
            if not ziel.exists():
                ffmpeg = hole_werkzeuge()[0]
                dauer = self.pruefung.dauer.get(str(datei), 0) if self.pruefung else 0
                stellen = [[]] if datei.suffix.lower() in FOTOS else [["-ss", f"{dauer / 2 or 2:.2f}"], []]
                for ab in stellen:
                    temp = ziel.with_name(f"{ziel.stem}_{threading.get_ident()}.jpg")
                    subprocess.run([ffmpeg, "-loglevel", "error", "-y", *ab, "-i", str(datei), "-map", "0:v:0",
                                    "-frames:v", "1", "-vf", f"scale='min({breite},iw)':-2", "-q:v", "4",
                                    str(temp)], capture_output=True, stdin=subprocess.DEVNULL, **VERSTECKT)
                    if temp.exists():
                        os.replace(temp, ziel)
                        break
        return ziel.read_bytes()


def baue_server(programm: Programm) -> ThreadingHTTPServer:
    class Anfrage(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_):
            pass

        def antworte(self, inhalt: bytes, art: str, code: int = 200, merken: bool = False) -> None:
            self.send_response(code)
            self.send_header("Content-Type", art)
            self.send_header("Content-Length", str(len(inhalt)))
            self.send_header("Cache-Control", "max-age=3600" if merken else "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(inhalt)

        def json(self, daten, code: int = 200) -> None:
            self.antworte(json.dumps(daten, ensure_ascii=False).encode(), "application/json", code)

        def bearbeite(self, koerper: dict | None) -> None:
            ort = urlsplit(self.path)
            werte = {k: v[0] for k, v in parse_qs(ort.query).items()}
            # Nur das eigene Fenster: fremde Webseiten kennen weder die Marke noch den Hostnamen
            marke = self.headers.get("X-Marke") or werte.get("marke", "")
            if (self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}"
                    or not secrets.compare_digest(marke.encode(), programm.marke.encode())):
                self.json({"fehler": "Kein Zugriff"}, 403)
                return
            programm.gesehen = time.time()
            try:
                if koerper is None and ort.path == "/":
                    seite = (HIER / "oberflaeche.html").read_text("utf-8").replace("@MARKE@", programm.marke)
                    self.antworte(seite.encode(), "text/html; charset=utf-8")
                elif koerper is None and ort.path == "/schrift":
                    self.antworte((HIER / "EBGaramond-SemiBold.ttf").read_bytes(), "font/ttf", merken=True)
                elif koerper is None and ort.path == "/bild":
                    self.antworte(programm.bild(werte["pfad"], int(werte.get("b", 480))), "image/jpeg",
                                  merken=True)
                elif koerper is None and ort.path == "/video":
                    self.antworte(programm.video(werte["pfad"]), "video/mp4")
                elif koerper is None and ort.path == "/api/fotos":
                    self.json(programm.fotos())
                elif koerper is not None and ort.path == "/api/zuordnen":
                    self.json(programm.ordne_zu(koerper))
                elif koerper is not None and ort.path == "/api/weiter":
                    self.json(programm.weiter(koerper))
                elif koerper is None and ort.path == "/api/start":
                    self.json(programm.start())
                elif koerper is None and ort.path == "/api/stand":
                    self.json(programm.auftrag.zeige() if programm.auftrag else None)
                elif koerper is None and ort.path == "/api/ordner":
                    self.json(programm.ordner(werte.get("pfad", "")))
                elif koerper is None and ort.path == "/api/pruefen":
                    self.json(programm.pruefe(werte.get("pfad", ""), "neu" in werte))
                elif koerper is not None and ort.path == "/api/starten":
                    self.json(programm.starte(koerper))
                elif koerper is not None and ort.path == "/api/anhalten":
                    if programm.auftrag:
                        programm.auftrag.stoppe()
                    self.json({})
                elif koerper is not None and ort.path == "/api/korrigieren":
                    self.json(programm.korrigiere(koerper))
                elif koerper is not None and ort.path == "/api/oeffnen":
                    self.json(programm.oeffne(koerper["was"]))
                else:
                    self.json({"fehler": "Unbekannt"}, 404)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
            except (s2.Abbruch, s2.ClipFehler, OSError, KeyError, ValueError, TypeError) as e:
                text = "Kein Zugriff auf diesen Ordner." if isinstance(e, PermissionError) else str(e)
                self.json({"fehler": text}, 400)

        def do_GET(self):
            self.bearbeite(None)

        def do_POST(self):
            try:
                laenge = int(self.headers.get("Content-Length", 0))
                daten = json.loads(self.rfile.read(min(laenge, 1_000_000)) or b"{}")
                if not isinstance(daten, dict):
                    raise ValueError
            except ValueError:
                self.close_connection = True
                self.json({"fehler": "Ungültige Anfrage"}, 400)
                return
            self.bearbeite(daten)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Anfrage)
    server.daemon_threads = True
    return server


def oeffne_fenster(url: str) -> None:
    """Edge als App-Fenster ohne Adressleiste; sonst der Standardbrowser."""
    if os.name == "nt":
        for variable in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
            edge = Path(os.environ.get(variable, ""), "Microsoft/Edge/Application/msedge.exe")
            if edge.is_file():
                subprocess.Popen([str(edge), f"--app={url}", f"--user-data-dir={merkordner() / 'fenster'}",
                                  "--no-first-run", "--no-default-browser-check", "--window-size=1360,900"])
                return
    webbrowser.open(url)


def laeuft_schon() -> str | None:
    """Adresse eines schon laufenden Programms, damit nie zwei am selben Film arbeiten."""
    url = lies_json(merkordner() / "instanz.json", {}).get("url", "")
    if not url:
        return None
    try:
        ohne_proxy = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        ohne_proxy.open(url.replace("/?", "/api/stand?"), timeout=3).read()
        return url
    except (OSError, ValueError):
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Erstellt das Material für einen Reisefilm.")
    parser.add_argument("--kein-fenster", action="store_true", help="nur die Adresse ausgeben")
    args = parser.parse_args()
    if url := laeuft_schon():
        print(url, flush=True)
        if not args.kein_fenster:
            oeffne_fenster(url)
        return 0

    programm = Programm()
    server = baue_server(programm)
    url = f"http://127.0.0.1:{server.server_port}/?marke={programm.marke}"
    instanz = merkordner() / "instanz.json"
    s2.speichere(instanz, {"url": url})
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(url, flush=True)
    if not args.kein_fenster:
        oeffne_fenster(url)
    try:
        # Das Fenster meldet sich jede Sekunde, minimiert mindestens jede Minute. Gezählt werden
        # Takte statt Uhrzeit: Nach dem Ruhezustand des PCs wäre die Frist sonst sofort vorbei.
        takte, zuletzt = 0, 0.0
        while (programm.auftrag and programm.auftrag.zustand == "laeuft") or takte < RUHE:
            time.sleep(1)
            takte = takte + 1 if programm.gesehen == zuletzt else 0
            zuletzt = programm.gesehen
    except KeyboardInterrupt:
        pass
    finally:
        if programm.auftrag:
            programm.auftrag.stoppe()
        instanz.unlink(missing_ok=True)
        shutil.rmtree(programm.bilder, ignore_errors=True)
    return 0


if __name__ == "__main__":
    if sys.stdout is None:  # pythonw.exe hat keine Ausgabe
        sys.stdout = sys.stderr = open(merkordner() / "reisefilm.log", "w", encoding="utf-8", buffering=1)
    try:
        sys.exit(main())
    except Exception as e:
        traceback.print_exc()
        if os.name == "nt" and Path(sys.executable).name.lower() == "pythonw.exe":
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, f"Das Programm konnte nicht starten:\n\n{e}",
                                             "Reisefilm", 0x10)
        sys.exit(1)
