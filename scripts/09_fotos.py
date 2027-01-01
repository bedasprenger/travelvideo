#!/usr/bin/env python3
"""
09_fotos.py - Verwandelt Fotos in kurze Clips und baut sie samt den Selfies in den Film ein.

Schritt 1 (ohne --einbauen): Gemini beurteilt kleine Kopien der JPG-Fotos im Quellordner. Aus den
besten rechnet dieser PC eine sanfte Kamerafahrt, in Auflösung und Bildrate der Videos. Die Clips
liegen danach im Unterordner "Foto_Clips" des Quellordners, daneben eine Kopie jedes Fotos.
Mit --selfies kommen alle Selfies aus 08_selfies.py dazu, aus Videos bildgenau geschnitten.
Was dort gelöscht wird, kommt nicht wieder, solange der Ordner selbst besteht.

Eigene Clips, z. B. aus Google Flow: einfach in "Foto_Clips" kopieren. Zu welchem Foto ein Clip
gehört, erkennt das Programm am ersten Bild; der Dateiname ist egal. Wer den Clip des Programms
unter gleichem Namen überschreibt, ersetzt ihn ebenfalls. Eigene Clips werden nie verändert.

Schritt 2 (--einbauen): Die Clips kommen nach Aufnahmezeit in "Szenen_Zuschnitt" des Films. Eigene
Clips werden dafür ohne Ton auf Auflösung und Bildrate des Films gebracht.

Aufruf:
  python 09_fotos.py "E:\\Videoquelle" --film "E:\\Videoquelle\\Film" --anzahl 20
  python 09_fotos.py "E:\\Videoquelle" --film "E:\\Videoquelle\\Film" --einbauen

Voraussetzungen: ffmpeg/ffprobe, "pip install google-genai pillow" und der API-Schlüssel in der
Umgebungsvariable GEMINI_API_KEY_TRAVELVIDEO. 04_route.py und 02_select.py im selben Ordner.
"""

from __future__ import annotations

import argparse
import base64
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

from PIL import Image, ImageEnhance, ImageFilter, ImageOps


def lade(name: str):
    """Lädt ein Nachbarskript, dessen Name mit einer Ziffer beginnt."""
    pfad = Path(__file__).resolve().with_name(f"{name}.py")
    spec = importlib.util.spec_from_file_location(name, pfad)
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    return modul


f8 = lade("08_selfies")
t3 = lade("03_trim")
r4 = f8.r4
s2 = r4.s2
Abbruch = s2.Abbruch
ClipFehler = (s2.ClipFehler, t3.ClipFehler)  # jedes Skript lädt 02_select für sich

ORDNER = "Foto_Clips"
ZUSCHNITT = "Szenen_Zuschnitt"
SPEICHERDATEI = "Fotos_Bewertung.json"  # im Quellordner: Noten und selbst erstellte Clips
FILMDATEI = "Fotos.json"                # im Filmordner: welche Fotos dieser Film zeigt
ENDE = "_Foto"                          # daran ist ein Foto-Clip im Film erkennbar
ENDE_SELFIE = "_Selfie"                 # und daran ein Selfie aus einem Video
KURZ_GENUG = 0.5    # Selfie-Videos, die nur so viel länger sind, bleiben ganz
SCHWACH = 6         # Selfies unter dieser Note sind in der Kontrolle gekennzeichnet
MAX_FOTOS = 600
BILDER_PRO_ANFRAGE = 20
MINDESTNOTE = 6
ABSTAND = 180       # Sekunden; aus derselben Situation kommt nur das beste Foto
ZOOM = 1.14         # so viel näher ist die Kamera am Ende der Fahrt
CRF = 17
RATE = "30000/1001"
VERSION = 1         # erhöhen, wenn sich die Kamerafahrt ändert: dann entstehen die Clips neu
AEHNLICH = 0.80     # ab dieser Übereinstimmung gehört ein eigener Clip zu einem Foto
VORSPRUNG = 0.04    # so viel besser als das zweitbeste Foto muss sie sein

AUFTRAG = """Diese Fotos einer Reise sollen als kurze Clips zwischen den Videos eines Reisefilms
stehen. Beurteile jedes Foto unter seiner Nummer.
- geeignet: false bei Ausschuss, z. B. unscharf, verwackelt, falsch belichtet, Finger vor der
  Linse, und bei Dokumenten, Bildschirmfotos, Tickets, Speisekarten und Schnappschüssen ohne Motiv
- note: 1 bis 10 für Motiv, Bildaufbau, Licht und Schärfe. Nutze die ganze Skala; ein
  durchschnittliches Urlaubsfoto bekommt 5, erst ab 6 gehört es in einen Film
- x, y: Mitte des Hauptmotivs in Prozent der Bildbreite (von links) und der Bildhöhe (von oben);
  bei Personen das Gesicht
- motiv: Ort und Hauptmotiv in höchstens 12 deutschen Wörtern"""

SCHEMA = {"type": "object", "properties": {"bilder": {"type": "array", "items": {
    "type": "object", "properties": {
        "nr": {"type": "integer"}, "geeignet": {"type": "boolean"},
        "note": {"type": "integer", "minimum": 1, "maximum": 10},
        "x": {"type": "integer", "minimum": 0, "maximum": 100},
        "y": {"type": "integer", "minimum": 0, "maximum": 100}, "motiv": {"type": "string"}},
    "required": ["nr", "geeignet", "note", "x", "y", "motiv"]}}}, "required": ["bilder"]}


def lies_json(datei: Path, sonst):
    try:
        return json.loads(datei.read_text("utf-8"))
    except (OSError, ValueError):
        return sonst


def lade_speicher(quelle: Path) -> dict:
    return {"noten": {}, "clips": {}} | lies_json(quelle / SPEICHERDATEI, {})


def merkmal(datei: Path) -> str:
    """Genauer als s2.kennung: Auch ein sofort überschriebener Clip gleicher Grösse fällt auf."""
    s = datei.stat()
    return f"{s.st_size}|{s.st_mtime_ns}"


# --------------------------------------------------------------------------
# Auswahl
# --------------------------------------------------------------------------

def fotozeit(datei: Path) -> datetime:
    """
    Aufnahmezeit wie bei den Clips: Zeitstempel im Namen, sonst Dateidatum. Liegt das mehr als
    36 Stunden neben der Angabe der Kamera, wurde die Datei später bearbeitet; dann gilt die Kamera.
    """
    zeit = s2.aufnahmezeit(datei)
    if not re.search(s2.ZEITSTEMPEL, datei.name):
        try:
            kamera = datetime.strptime(r4.lies_exif(datei)["exif", 0x9003], "%Y:%m:%d %H:%M:%S")
            if abs(kamera - zeit) > timedelta(hours=36):
                return kamera
        except (KeyError, ValueError, TypeError, OSError):
            pass
    return zeit


def clipname(datei: Path) -> str:
    """Name ohne Endung; der Zeitstempel vorn reiht das Foto zwischen die Videos ein."""
    if re.search(s2.ZEITSTEMPEL, datei.name):
        return datei.stem + ENDE
    return f"{fotozeit(datei):%Y%m%d_%H%M%S}_{datei.stem}{ENDE}"


def oeffne_foto(datei: Path, hoechstens: int = 0) -> Image.Image:
    """Aufrecht gedrehtes Foto; mit hoechstens schneller und kleiner gelesen."""
    with Image.open(datei) as bild:
        if hoechstens:
            bild.draft("RGB", (hoechstens, hoechstens))
        bild = ImageOps.exif_transpose(bild).convert("RGB")
    if hoechstens:
        bild.thumbnail((hoechstens, hoechstens))
    return bild


def beurteile(gemini, offen: list[dict], speicher: dict, modell: str, sichere) -> None:
    def verkleinere(foto: dict) -> str | None:
        puffer = io.BytesIO()
        try:  # neu gespeichert, also ohne Metadaten und ohne GPS
            oeffne_foto(foto["datei"], 768).save(puffer, "JPEG", quality=85)
        except (OSError, ValueError, SyntaxError):
            return None
        return base64.b64encode(puffer.getvalue()).decode()

    gruppen = [offen[i:i + BILDER_PRO_ANFRAGE] for i in range(0, len(offen), BILDER_PRO_ANFRAGE)]
    with ThreadPoolExecutor(4) as pool:
        for lauf, gruppe in enumerate(gruppen, 1):
            inhalt = [{"type": "text", "text": AUFTRAG}]
            for nr, daten in enumerate(pool.map(verkleinere, gruppe), 1):
                if daten:
                    inhalt += [{"type": "text", "text": f"Foto {nr}:"},
                               {"type": "image", "mime_type": "image/jpeg", "resolution": "low",
                                "data": daten}]
            noten = {}
            if len(inhalt) > 1:
                try:
                    for b in gemini.frage(inhalt, SCHEMA, "low")["bilder"]:
                        noten[int(b["nr"])] = {
                            "geeignet": bool(b["geeignet"]), "note": int(b["note"]),
                            "x": min(100, max(0, int(b["x"]))), "y": min(100, max(0, int(b["y"]))),
                            "motiv": " ".join(str(b["motiv"]).split())}
                except (KeyError, TypeError, ValueError):
                    raise s2.ClipFehler("unvollständige Antwort von Gemini") from None
            for nr, foto in enumerate(gruppe, 1):  # Ausgelassenes nicht jedes Mal neu bezahlen
                speicher["noten"][foto["kennung"]] = {"modell": modell, **noten.get(
                    nr, {"geeignet": False, "note": 1, "x": 50, "y": 50, "motiv": ""})}
            sichere()
            print(f"[{lauf}/{len(gruppen)}] {gruppe[0]['datei'].name}", flush=True)


def waehle(fotos: list[dict], noten: dict, anzahl: int) -> list[dict]:
    """Die besten Fotos, reihum über die Reisetage verteilt."""
    tage = defaultdict(list)
    for f in fotos:
        n = noten.get(f["kennung"])
        if n and n["geeignet"] and n["note"] >= MINDESTNOTE:
            tage[f["zeit"].date()].append({**f, **n})
    wahl: list[dict] = []
    for tag in tage.values():
        tag.sort(key=lambda f: (-f["note"], f["zeit"], f["datei"].name))
    while len(wahl) < anzahl and any(tage.values()):
        # Je Runde ein Foto pro Tag; reicht der Platz nicht für alle Tage, zuerst die besten
        runde = []
        for tag in tage.values():
            while tag:
                f = tag.pop(0)
                if all(abs((f["zeit"] - w["zeit"]).total_seconds()) > ABSTAND for w in wahl + runde):
                    runde.append(f)
                    break
        wahl += sorted(runde, key=lambda f: -f["note"])[:anzahl - len(wahl)]
    return sorted(wahl, key=lambda f: (f["zeit"], f["datei"].name))


# --------------------------------------------------------------------------
# Kamerafahrt
# --------------------------------------------------------------------------

def bestimme_format(ffprobe: str, quelle: Path) -> tuple[int, int, str]:
    """Häufigste Auflösung (Querformat) und Bildrate der Videos, aus einer Stichprobe."""
    videos = sorted(p for p in quelle.iterdir() if p.is_file() and p.suffix.lower() in s2.ENDUNGEN)
    probe = [videos[i * len(videos) // 40] for i in range(40)] if len(videos) > 40 else videos

    def lies(datei: Path):
        try:
            s = json.loads(s2.starte([ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries",
                                      "stream=width,height,r_frame_rate", "-of", "json",
                                      str(datei)]))["streams"][0]
            return s["width"], s["height"], s["r_frame_rate"]
        except (*ClipFehler, KeyError, IndexError, ValueError):
            return None

    with ThreadPoolExecutor(8) as pool:
        werte = [w for w in pool.map(lies, probe) if w]
    masse = Counter((b, h) for b, h, _ in werte if b > h)
    breite, hoehe = masse.most_common(1)[0][0] if masse else (1920, 1080)
    raten = Counter(r for _, _, r in werte if 23 <= bruch(r) <= 61)
    return breite // 2 * 2, hoehe // 2 * 2, raten.most_common(1)[0][0] if raten else RATE


def bruch(rate: str) -> float:
    zaehler, _, nenner = rate.partition("/")
    return int(zaehler) / int(nenner or 1) if int(nenner or 1) else 0.0


def ausschnitt(mitte_x: float, mitte_y: float, breite: float, hoehe: float, bild: tuple) -> tuple:
    """Rechteck um die Mitte, das ganz im Foto bleibt."""
    x = min(max(mitte_x - breite / 2, 0.0), bild[0] - breite)
    y = min(max(mitte_y - hoehe / 2, 0.0), bild[1] - hoehe)
    return x, y, x + breite, y + hoehe


def plane_fahrt(bild: tuple, rahmen: tuple, x: float, y: float, nr: int) -> tuple[tuple, tuple]:
    """Erster und letzter Ausschnitt. x und y sagen, wo das Motiv liegt (0 bis 1)."""
    form = rahmen[0] / rahmen[1]
    breite = min(bild[0], bild[1] * form)
    hoehe = breite / form
    mx, my = x * bild[0], y * bild[1]
    if bild[0] / bild[1] > form * 1.25:  # Panorama: seitwärts schwenken, am Motiv enden
        weg = min(bild[0] - breite, breite * 0.35)
        ziel = ausschnitt(mx, bild[1] / 2, breite, hoehe, bild)
        links = ziel[0] - weg if ziel[0] >= weg else min(ziel[0] + weg, bild[0] - breite)
        return (links, ziel[1], links + breite, ziel[3]), ziel
    weit = ausschnitt(bild[0] / 2, my, breite, hoehe, bild)
    nah = ausschnitt(mx, my, breite / ZOOM, hoehe / ZOOM, bild)
    return (weit, nah) if nr % 2 == 0 else (nah, weit)


def rechne_bilder(foto: Image.Image, breite: int, hoehe: int, x: float, y: float, nr: int, anzahl: int):
    """Liefert die fertigen Bilder der Reihe nach."""
    if foto.width / foto.height < 1.2:
        # Hochformat: ganz zeigen, vor einem weichgezeichneten Hintergrund aus dem Foto selbst.
        # Füllend beschnitten bliebe nur ein schmaler Streifen übrig.
        rahmen = (round(hoehe * foto.width / foto.height / 2) * 2, hoehe)
        klein = ImageOps.fit(foto, (max(2, breite // 16), max(2, hoehe // 16)), Image.Resampling.BICUBIC)
        grund = ImageEnhance.Brightness(klein.filter(ImageFilter.GaussianBlur(breite / 16 / 40))).enhance(0.6)
        grund = grund.resize((breite, hoehe), Image.Resampling.BICUBIC)
        stelle = ((breite - rahmen[0]) // 2, 0)
    else:
        rahmen, grund, stelle = (breite, hoehe), None, None
    a, b = plane_fahrt(foto.size, rahmen, x, y, nr)

    def zeichne(i: int) -> bytes:
        t = i / max(1, anzahl - 1)
        # Bruchteile von Pixeln sind hier wichtig: Ganzzahlig gerechnet zittert eine langsame Fahrt
        box = tuple(v + (w - v) * t for v, w in zip(a, b))
        teil = foto.resize(rahmen, Image.Resampling.BICUBIC, box=box)
        if grund is None:
            return teil.tobytes()
        bild = grund.copy()
        bild.paste(teil, stelle)
        return bild.tobytes()

    faeden = min(12, os.cpu_count() or 4)
    with ThreadPoolExecutor(faeden) as pool:
        for i in range(0, anzahl, faeden * 2):  # in Portionen, 4K-Bilder füllen sonst den Speicher
            yield from pool.map(zeichne, range(i, min(anzahl, i + faeden * 2)))


def kodierer(rate: str) -> list[str]:
    return ["-an", "-map_metadata", "-1", "-c:v", "libx264", "-preset", "fast", "-crf", str(CRF),
            "-pix_fmt", "yuv420p", "-colorspace", "bt709", "-color_primaries", "bt709",
            "-color_trc", "bt709", "-color_range", "tv",
            "-video_track_timescale", rate.split("/")[0], "-movflags", "+faststart"]


def drehe_clip(ffmpeg: str, foto: Path, ziel: Path, masse: tuple, sekunden: float, x: float, y: float,
               nr: int) -> None:
    breite, hoehe, rate = masse
    temp = ziel.with_name(ziel.stem + ".tmp.mp4")
    try:
        bild = oeffne_foto(foto)
        p = subprocess.Popen(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
             "-s", f"{breite}x{hoehe}", "-r", rate, "-i", "pipe:0",
             "-vf", "scale=out_color_matrix=bt709:out_range=tv", *kodierer(rate), str(temp)],
            stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            for daten in rechne_bilder(bild, breite, hoehe, x, y, nr, round(sekunden * bruch(rate))):
                p.stdin.write(daten)
        except OSError:
            pass  # ffmpeg ist ausgestiegen; der Grund steht in stderr
        fehler = p.communicate()[1].decode("utf-8", "replace").strip()
        if p.returncode:
            raise s2.ClipFehler(fehler.splitlines()[-1] if fehler else "ffmpeg ist abgebrochen")
        os.replace(temp, ziel)
    except (ValueError, SyntaxError, Image.DecompressionBombError) as e:
        raise s2.ClipFehler(f"Foto nicht lesbar: {e}") from None
    finally:
        temp.unlink(missing_ok=True)


# --------------------------------------------------------------------------
# Eigene Clips erkennen
# --------------------------------------------------------------------------

FELD = (24, 14)


def abdruck(bild: Image.Image) -> list[float]:
    """Winziges Farbbild, um Helligkeit und Kontrast bereinigt."""
    werte = [float(w) for w in bild.convert("RGB").resize(FELD, Image.Resampling.BOX).tobytes()]
    mittel = sum(werte) / len(werte)
    laenge = sum((w - mittel) ** 2 for w in werte) ** 0.5 or 1.0
    return [(w - mittel) / laenge for w in werte]


def gleichheit(a: list[float], b: list[float]) -> float:
    return sum(v * w for v, w in zip(a, b))


def beschnitte(bild: Image.Image, form: float) -> list[Image.Image]:
    """Auf ein Seitenverhältnis beschnitten: oben/links, Mitte, unten/rechts."""
    b, h = bild.size
    if abs(b / h / form - 1) < 0.02:
        return [bild]
    if b / h < form:
        teil = b / form
        return [bild.crop((0, round((h - teil) * t), b, round((h - teil) * t + teil))) for t in (0, 0.5, 1)]
    teil = h * form
    return [bild.crop((round((b - teil) * t), 0, round((b - teil) * t + teil), h)) for t in (0, 0.5, 1)]


def uebereinstimmung(erstes: Image.Image, foto: Image.Image) -> float:
    """
    Wie gut das erste Bild eines Clips zum Foto passt, von -1 bis 1. Der Dienst kann das Foto
    beschnitten, verzerrt oder mit Rand versehen haben; die beste Möglichkeit zählt.
    """
    clip = abdruck(erstes)
    werte = [gleichheit(clip, abdruck(f)) for f in [*beschnitte(foto, erstes.width / erstes.height), foto]]
    mitte = beschnitte(erstes, foto.width / foto.height)
    werte.append(gleichheit(abdruck(mitte[len(mitte) // 2]), abdruck(foto)))
    return max(werte)


def erstes_bild(ffmpeg: str, clip: Path) -> Image.Image:
    r = subprocess.run([ffmpeg, "-loglevel", "error", "-i", str(clip), "-map", "0:v:0", "-frames:v", "1",
                        "-vf", "scale=320:-2", "-f", "image2pipe", "-c:v", "png", "pipe:1"],
                       stdin=subprocess.DEVNULL, capture_output=True, **s2.VERSTECKT)
    if r.returncode or not r.stdout:
        raise s2.ClipFehler("kein Bild lesbar")
    return Image.open(io.BytesIO(r.stdout)).convert("RGB")


class Sichtung:
    """Stand von Foto_Clips für einen Film. Behält Gelesenes, damit der Ordner oft geprüft werden kann."""

    def __init__(self, quelle: Path, film: Path, ffmpeg: str, ffprobe: str):
        self.quelle, self.film, self.ffmpeg, self.ffprobe = quelle, film, ffmpeg, ffprobe
        self.ordner = quelle / ORDNER
        self.fotos: dict[str, Image.Image] = {}
        self.clips: dict[tuple, dict] = {}

    def foto(self, datei: Path) -> Image.Image | None:
        if datei.name not in self.fotos:
            try:
                self.fotos[datei.name] = oeffne_foto(datei, 320)
            except (OSError, ValueError, SyntaxError):
                return None
        return self.fotos[datei.name]

    def lies_clip(self, datei: Path) -> dict:
        """Dauer und bestes Foto eines fremden Clips; Unfertiges gilt als noch nicht lesbar."""
        schluessel = (datei.name, merkmal(datei))
        if schluessel in self.clips:
            return self.clips[schluessel]
        try:
            dauer = s2.lies_dauer(self.ffprobe, datei)
            bild = erstes_bild(self.ffmpeg, datei)
        except (*ClipFehler, OSError):
            return {"dauer": 0.0, "foto": "", "lesbar": False}  # wird wohl noch kopiert
        kopien = sorted(p for p in self.ordner.iterdir() if p.suffix.lower() in r4.FOTOS)
        punkte = sorted(((uebereinstimmung(bild, f), p.stem) for p in kopien if (f := self.foto(p))),
                        reverse=True)
        passt = punkte and punkte[0][0] >= AEHNLICH and (
            len(punkte) < 2 or punkte[0][0] - punkte[1][0] >= VORSPRUNG)
        self.clips[schluessel] = {"dauer": dauer, "foto": punkte[0][1] if passt else "", "lesbar": True}
        return self.clips[schluessel]

    def sichte(self) -> dict:
        """
        Je Foto des Films der Clip, der gilt: der neueste eigene, sonst die Kamerafahrt. Dazu die
        Clips, die zu keinem Foto passen.
        """
        stand = lies_json(self.film / FILMDATEI, {})
        eigene = lade_speicher(self.quelle)["clips"]
        zuordnung, ersatz, offen = stand.get("zuordnung", {}), {}, []
        dateien = [p for p in self.ordner.iterdir() if p.is_file() and p.suffix.lower() in s2.ENDUNGEN
                   and ".tmp." not in p.name] if self.ordner.is_dir() else []
        namen = {p.stem for p in self.ordner.iterdir() if p.suffix.lower() in r4.FOTOS} if dateien else set()
        namen |= {f["name"] for f in stand.get("wahl", [])}
        for p in dateien:
            try:
                zeit = p.stat().st_mtime
                if eigene.get(p.name, {}).get("merkmal") == merkmal(p):
                    continue  # unsere Kamerafahrt, unverändert
                gelesen = self.lies_clip(p)
            except OSError:
                continue  # gerade verschoben oder gelöscht
            # Der Name geht vor: gleicher Name wie der Clip des Programms, auch "..._Foto (1).mp4"
            ziel = zuordnung.get(p.name) or next(
                (n for n in sorted(namen, key=len, reverse=True) if p.stem.startswith(n)), "")
            ziel = ziel or gelesen["foto"]
            if not gelesen["lesbar"] or not ziel:
                offen.append({"name": p.name, "pfad": str(p), "lesbar": gelesen["lesbar"]})
            elif ziel not in ersatz or zeit > ersatz[ziel][0]:
                ersatz[ziel] = (zeit, p, gelesen["dauer"])
        fotos = []
        for f in stand.get("wahl", []):
            fahrt = self.ordner / f"{f['name']}.mp4"
            eigener = ersatz.get(f["name"])
            clip = eigener[1] if eigener else fahrt
            fotos.append({**f, "clip": str(clip), "eigener": bool(eigener), "da": clip.is_file(),
                          "stand": merkmal(clip) if clip.is_file() else "",
                          "sekunden": eigener[2] if eigener else f["sekunden"],
                          "dabei": f["name"] not in stand.get("weg", []) and clip.is_file()})
        return {"ordner": str(self.ordner), "fotos": fotos, "offen": offen}


# --------------------------------------------------------------------------
# Ablauf
# --------------------------------------------------------------------------

def lies_selfies(quelle: Path, film: Path, noten: dict) -> list[dict]:
    """Die Liste aus 08_selfies.py; Videos liegen geteilt in "Vorbereitet"."""
    bewertungen = s2.lade_speicher(quelle / s2.SPEICHERDATEI)["bewertungen"]
    selfies = []
    for s in lies_json(film / f8.FILMDATEI, {}).get("selfies", []):
        video = s["stelle"] is not None
        datei = (quelle / s2.EINGANG if video else quelle) / s["datei"]
        if not datei.is_file():
            continue
        kennung = s2.kennung(datei)
        # Gesichter liegen meist etwas über der Mitte
        n = {"x": 50, "y": 40, "motiv": ""} | ((bewertungen if video else noten).get(kennung, {}))
        selfies.append({"datei": datei, "kennung": kennung, "stelle": s["stelle"], "art": s["art"],
                        "zeit": s2.aufnahmezeit(datei) if video else fotozeit(datei), "note": s["note"],
                        "x": n["x"], "y": n["y"], "motiv": " ".join(n["motiv"].split()) or s["art"]})
    return selfies


def schneide_selfie(ffmpeg: str, ffprobe: str, selfie: dict, ziel: Path, sekunden: float) -> None:
    """Die Sekunden rund um das beste Bild, mit Ton und in der Qualität der übrigen Szenen."""
    dauer = s2.lies_dauer(ffprobe, selfie["datei"])
    if dauer <= sekunden + KURZ_GENUG:
        ab, bis = 0.0, dauer
    else:
        ab = min(max(0.0, selfie["stelle"] - sekunden / 2), dauer - sekunden)
        bis = ab + sekunden
    t3.schneide(ffmpeg, ffprobe, selfie["datei"], ziel, ab, bis)


def nicht_als_szene(fotos: list[dict]) -> list[str]:
    """
    Videos, die 02_select nicht noch einmal wählen soll: alle Selfies, auch abgewählte, und bei
    Selfies im Film die andere Hälfte des geteilten Clips.
    """
    ohne = set()
    for f in fotos:
        if f.get("video"):
            ohne.add(f["datei"])
            if f["dabei"]:
                ohne.add(re.sub(r"_part([12])(?=\.\w+$)", lambda m: f"_part{3 - int(m[1])}", f["datei"], flags=re.I))
    return sorted(ohne)


def waehle_und_drehe(quelle: Path, film: Path, args, ffmpeg: str, ffprobe: str) -> int:
    dateien = sorted(p for p in quelle.iterdir() if p.is_file() and p.suffix.lower() in r4.FOTOS)
    if len(dateien) > MAX_FOTOS:
        print(f"{len(dateien)} Fotos gefunden, geprüft wird eine Stichprobe von {MAX_FOTOS}.")
        dateien = [dateien[i * len(dateien) // MAX_FOTOS] for i in range(MAX_FOTOS)]
    fotos = [{"datei": p, "zeit": fotozeit(p), "kennung": s2.kennung(p)} for p in dateien]
    speicher = lade_speicher(quelle)

    def sichere() -> None:
        s2.speichere(quelle / SPEICHERDATEI, speicher)

    offen = [f for f in fotos if args.anzahl and speicher["noten"].get(f["kennung"], {}).get("modell") != args.modell]
    print(f"{len(fotos)} Fotos, davon neu zu prüfen: {len(offen)}")
    gemini = None
    if offen:
        schluessel = os.environ.get(s2.SCHLUESSEL_NAME, "").strip()
        if not schluessel:
            raise Abbruch(f"Die Umgebungsvariable {s2.SCHLUESSEL_NAME} ist nicht gesetzt.")
        print("Suche die schönsten Fotos ...", flush=True)
        gemini = s2.Gemini(schluessel, args.modell)
        try:
            beurteile(gemini, offen, speicher, args.modell, sichere)
        except OSError:
            raise
        except Exception as e:
            raise Abbruch(f"Die Fotos konnten nicht geprüft werden: {s2.deute_fehler(e)}") from None
    selfies = lies_selfies(quelle, film, speicher["noten"]) if args.selfies else []
    schon = {f["datei"] for f in selfies}
    wahl = waehle([f for f in fotos if f["datei"] not in schon], speicher["noten"], args.anzahl)
    wahl = sorted(wahl + selfies, key=lambda f: (f["zeit"], f["datei"].name))

    ordner = quelle / ORDNER
    war_da = ordner.is_dir()
    fehler, fertig = 0, []
    if wahl:
        ordner.mkdir(exist_ok=True)
        masse = bestimme_format(ffprobe, quelle)
        print("Lege die Clips bereit ...", flush=True)
    for nr, f in enumerate(wahl, 1):
        video = f.get("stelle") is not None
        name = Path(s2.zielname(f["datei"])).stem + ENDE_SELFIE if video else clipname(f["datei"])
        ziel = ordner / f"{name}.mp4"
        kopie = ordner / f"{name}{'.jpg' if video else f['datei'].suffix.lower()}"
        anfang = f"[{nr}/{len(wahl)}] {f['datei'].name}"
        plan = ([VERSION, f["kennung"], args.sekunden, round(f["stelle"], 2), 0] if video else
                [VERSION, f["kennung"], *masse, args.sekunden, f["x"], f["y"], nr % 2])
        alt = speicher["clips"].get(ziel.name, {})
        try:
            vorhanden = ziel.exists()
            geloescht = war_da and alt and not vorhanden
            if not geloescht and not kopie.exists():
                if not video:
                    shutil.copy2(f["datei"], kopie)
                elif not f8.standbild(ffmpeg, f["datei"], f["stelle"], kopie, klein=False):
                    raise s2.ClipFehler("kein Standbild lesbar")
            if geloescht:
                print(f"{anfang}: von dir gelöscht", flush=True)
            elif vorhanden and alt.get("merkmal") != merkmal(ziel):
                print(f"{anfang}: dein eigener Clip bleibt", flush=True)
            elif not vorhanden or alt.get("plan", [])[:-1] != plan[:-1]:
                if video:
                    schneide_selfie(ffmpeg, ffprobe, f, ziel, args.sekunden)
                else:
                    drehe_clip(ffmpeg, f["datei"], ziel, masse, args.sekunden, f["x"] / 100, f["y"] / 100, nr)
                speicher["clips"][ziel.name] = {"merkmal": merkmal(ziel), "plan": plan}
                sichere()
                print(f"{anfang}: {f['motiv']}", flush=True)
            sekunden = s2.lies_dauer(ffprobe, ziel) if video and not geloescht else args.sekunden
            fertig.append({"name": name, "datei": f["datei"].name, "motiv": f["motiv"],
                           "zeit": f["zeit"].isoformat(), "sekunden": sekunden, "foto": str(kopie),
                           "art": f.get("art", ""), "video": video,
                           "schwach": "art" in f and f["note"] < SCHWACH})
        except (*ClipFehler, OSError) as e:
            fehler += 1
            print(f"{anfang}: FEHLER - {e}", flush=True)
    film.mkdir(parents=True, exist_ok=True)
    s2.speichere(film / FILMDATEI, {**lies_json(film / FILMDATEI, {}), "wahl": fertig})
    print(f"\n{len(fertig)} Fotos und Selfies als Clips in {ordner}" if fertig else
          "\nKeine Fotos oder Selfies gefunden, die in den Film passen.")
    if gemini:
        print(f"Kosten dieses Laufs: {gemini.kosten()}")
    return 1 if fehler else 0


def passe_ein(ffmpeg: str, clip: Path, ziel: Path, masse: tuple) -> None:
    """Bringt einen eigenen Clip auf Auflösung und Bildrate des Films, ohne Ton und ohne Beschnitt."""
    breite, hoehe, rate = masse
    bild = erstes_bild(ffmpeg, clip)
    fuellen = f"scale={breite}:{hoehe}:force_original_aspect_ratio=increase:flags=lanczos,crop={breite}:{hoehe}"
    if abs(bild.width / bild.height / (breite / hoehe) - 1) < 0.03:
        filter_ = f"[0:v:0]{fuellen}"
    else:  # anderes Format: wie bei Hochformat-Fotos vor weichem Hintergrund
        filter_ = (f"[0:v:0]split[a][b];[a]{fuellen},scale=iw/16:-2,gblur=sigma=3,eq=brightness=-0.15,"
                   f"scale={breite}:{hoehe}[g];[b]scale={breite}:{hoehe}:force_original_aspect_ratio=decrease"
                   ":flags=lanczos[v];[g][v]overlay=(W-w)/2:(H-h)/2")
    temp = ziel.with_name(ziel.stem + ".tmp.mp4")
    try:
        s2.starte([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(clip), "-filter_complex",
                   f"{filter_},setsar=1,fps={rate},scale=out_color_matrix=bt709:out_range=tv,format=yuv420p[f]",
                   "-map", "[f]", *kodierer(rate), str(temp)])
        os.replace(temp, ziel)
    finally:
        temp.unlink(missing_ok=True)


def baue_ein(quelle: Path, film: Path, ffmpeg: str, ffprobe: str) -> int:
    sicht = Sichtung(quelle, film, ffmpeg, ffprobe).sichte()
    stand = lies_json(film / FILMDATEI, {})
    kopien = stand.get("kopien", {})
    ausgang = film / ZUSCHNITT
    ausgang.mkdir(parents=True, exist_ok=True)
    dabei = [f for f in sicht["fotos"] if f["dabei"]]
    masse = bestimme_format(ffprobe, quelle)
    ohne = nicht_als_szene(sicht["fotos"])

    def sichere() -> None:
        s2.speichere(film / FILMDATEI, {**stand, "kopien": kopien, "ohne": ohne})

    namen = {f"{f['name']}.mp4" for f in dabei}
    for name in sorted(set(kopien) - namen):  # nur eigene Kopien in "Szenen_Zuschnitt"
        (ausgang / name).unlink(missing_ok=True)
        del kopien[name]
    fehler = 0
    for nr, f in enumerate(dabei, 1):
        clip, ziel = Path(f["clip"]), ausgang / f"{f['name']}.mp4"
        anfang = f"[{nr}/{len(dabei)}] {clip.name}"
        try:
            plan = [clip.name, merkmal(clip), *masse]
            alt = kopien.get(ziel.name, {})
            if not ziel.exists() or alt.get("plan") != plan or alt.get("merkmal") != merkmal(ziel):
                if f["eigener"]:
                    passe_ein(ffmpeg, clip, ziel, masse)
                else:
                    temp = ziel.with_name(ziel.stem + ".tmp.mp4")
                    shutil.copyfile(clip, temp)
                    os.replace(temp, ziel)
                kopien[ziel.name] = {"plan": plan, "merkmal": merkmal(ziel)}
                sichere()
            print(f"{anfang}: {f['motiv']}", flush=True)
        except (*ClipFehler, OSError) as e:
            fehler += 1
            print(f"{anfang}: FEHLER - {e}", flush=True)
    sichere()
    for o in sicht["offen"]:
        print(f"Hinweis: {o['name']} passt zu keinem Foto und fehlt im Film.")
    print(f"\n{len(dabei) - fehler} Foto-Clips im Film, davon eigene: {sum(f['eigener'] for f in dabei)}")
    return 1 if fehler else 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Verwandelt Fotos in Clips und baut sie in den Film ein.")
    parser.add_argument("quellordner")
    parser.add_argument("--film", help="Filmordner (Standard: der Quellordner)")
    parser.add_argument("--anzahl", type=int, default=20, help="höchstens so viele Fotos (Standard: 20)")
    parser.add_argument("--sekunden", type=s2.zahl, default=5.0, help="Dauer je Foto (Standard: 5)")
    parser.add_argument("--selfies", action="store_true", help="auch alle Selfies aus 08_selfies.py")
    parser.add_argument("--einbauen", action="store_true", help="Schritt 2: Clips in den Film übernehmen")
    parser.add_argument("--modell", default=s2.STANDARDMODELL)
    args = parser.parse_args()
    ffmpeg, ffprobe = s2.finde_programm("ffmpeg"), s2.finde_programm("ffprobe")
    if not ffmpeg or not ffprobe:
        raise Abbruch("ffmpeg oder ffprobe nicht gefunden.\n"
                      "Im Terminal eingeben: winget install Gyan.FFmpeg")
    quelle = Path(args.quellordner)
    if not quelle.is_dir():
        raise Abbruch(f"Ordner nicht gefunden: {quelle}")
    quelle, film = quelle.resolve(), Path(args.film or quelle).resolve()
    if args.einbauen:
        return baue_ein(quelle, film, ffmpeg, ffprobe)
    return waehle_und_drehe(quelle, film, args, ffmpeg, ffprobe)


if __name__ == "__main__":
    for ausgabe in (sys.stdout, sys.stderr):
        ausgabe.reconfigure(errors="replace")  # Sonderzeichen in Namen: kein Absturz
    try:
        code = main()
    except (Abbruch, *ClipFehler, OSError) as e:
        print(f"\nFEHLER: {e}")
        code = 2
    except KeyboardInterrupt:
        print("\nAbgebrochen.")
        code = 130
    sys.exit(code)
