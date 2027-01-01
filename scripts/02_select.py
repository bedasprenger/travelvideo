#!/usr/bin/env python3
"""
02_select.py - Wählt mit Gemini die besten Reiseclips aus.

Bewertet jeden Clip aus "Vorbereitet" (Ergebnis von 01_split.py) und kopiert die
besten nach "Szenen_Auswahl". Originale und vorbereitete Clips werden nur gelesen.

  1. Jeder Clip wird lokal verkleinert (ohne Ton) und einzeln bewertet:
     Ästhetik, Perspektive, Motion. Die Kopie bei Google wird danach gelöscht.
  2. Eine kurze Textanfrage fasst Clips derselben Szene zusammen (Abwechslung).
  3. Die Auswahl selbst läuft lokal: jeder Reisetag bekommt gleich viel Zeit,
     weitere Clips derselben Szene verlieren Punkte, und hin und wieder ist ein
     gutes Porträt oder Selfie einer einzelnen Person gesetzt. Von einem geteilten
     Clip kommt nur der bessere Teil hinein, außer beide sind hervorragend.

Aufruf:
  python 02_select.py "E:\\Videoquelle"
  python 02_select.py "E:\\Videoquelle" --minuten 20

Bewertungen werden gespeichert. Ein zweiter Lauf, etwa mit anderer Ziellänge,
kostet deshalb nichts mehr.

Voraussetzungen: ffmpeg/ffprobe, "pip install google-genai" und der API-Schlüssel
in der Umgebungsvariable GEMINI_API_KEY_TRAVELVIDEO.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

SCHLUESSEL_NAME = "GEMINI_API_KEY_TRAVELVIDEO"
STANDARDMODELL = "gemini-helium"  # günstiger: --modell gemini-3.5-flash-lite
# US-Dollar pro 1 Mio. Token (Eingabe, Ausgabe), Stand Dezember 2026:
# https://aistudio.google.com/docs/pricing
PREISE = {"gemini-helium": (1.50, 7.50), "gemini-3.5-flash-lite": (0.30, 2.50)}

ENDUNGEN = {".mp4", ".mov"}
# Ohne dies blitzt für jeden ffmpeg-Aufruf ein Fenster auf, wenn das Gesamtprogramm selbst keines hat
VERSTECKT = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
EINGANG = "Vorbereitet"
AUSGANG = "Szenen_Auswahl"
# Liegen bewusst neben "Szenen_Auswahl": Dort soll Strg+A nur Clips erfassen.
SPEICHERDATEI = "Auswahl_Bewertung.json"
TABELLE = "Auswahl_Bewertung.xlsx"
KOPIENLISTE = "Auswahl_Kopien.json"  # nur mit --ziel
STANDARDORDNER = Path(r"E:\Videoquelle")

STANDARD_MINUTEN = 30.0
STANDARD_MINDESTNOTE = 5.0
GEWICHTE = {"aesthetik": 0.45, "motion": 0.35, "perspektive": 0.20}
ABZUG_SZENE = 1.5        # pro schon gewähltem Clip derselben Szene
ABZUG_PERSPEKTIVE = 1.0  # zusätzlich, wenn auch die Perspektive dieselbe ist

# Porträts sind dem Film wichtiger, als ihre Note vermuten lässt. Deshalb ist pro Reisetag
# eines gesetzt (bei langen Tagen eines je 2 Minuten), sofern die Note reicht.
PORTRAET_ABSTAND = 120.0
PORTRAET_MINDESTNOTE = 6.0
# Von einem geteilten Clip kommt nur der bessere Teil in den Film. Ausnahme: Beide Teile
# sind für sich hervorragend, haben also mindestens diese Note (--beide-teile).
BEIDE_TEILE_AB = 8.0

BILDER_PRO_SEKUNDE = 4   # Gemini nimmt sonst 1 Bild/s, zu wenig, um Wackeln zu sehen
TOKEN_PRO_BILD = 66      # bei Auflösung "low", nur für die Kostenschätzung
GLEICHZEITIG = 4

ZEITSTEMPEL = r"(?<!\d)(\d{8}_\d{6})(?!\d)"  # YYYYMMDD_HHMMSS
PERSPEKTIVEN = ["Totale", "Detail", "Bewegt", "Augenhöhe"]

AUFTRAG_CLIP = """Du bist Cutter eines Reisefilms und bewertest einen einzelnen Clip,
aufgenommen mit einem Smartphone. Vergib ganze Noten von 1 (schlecht) bis 10 (hervorragend)
und nutze die ganze Skala; ein durchschnittlicher Urlaubsclip bekommt 5.

- aesthetik: Licht, Bildaufbau, Schärfe und Klarheit
- perspektive: Wie reizvoll ist der gewählte Blickwinkel?
- motion: Ruhige, fließende Kamera oder gutes stehendes Bild = hoch; Wackeln, Reißschwenks = tief
- perspektive_art: Totale (weiter Blick), Detail (Nahaufnahme), Bewegt (Kamera fährt, geht
  oder schwenkt), Augenhöhe (normale Sicht auf Personen oder Objekte)
- portraet: true, wenn genau eine Person das Hauptmotiv im Vordergrund ist und den Clip prägt,
  z. B. ein Selfie oder jemand, der für die Kamera posiert, auch vor einer Sehenswürdigkeit.
  Die Person ist etwa ab Hüfte oder näher zu sehen und füllt mindestens die halbe Bildhöhe.
  Sonst false, auch bei Gruppen, zufälligen Passanten und Personen in der Ferne
- brauchbar: false nur bei klarem Ausschuss, z. B. Aufnahme in der Hosentasche, Finger vor der
  Linse, fast schwarz, durchgehend unscharf oder heftig verwackelt
- motiv: Ort und Hauptmotiv in höchstens 12 deutschen Wörtern, so konkret, dass sich Clips
  derselben Szene daran erkennen lassen
- begruendung: ein kurzer deutscher Satz zur Note"""

SCHEMA_CLIP = {
    "type": "object",
    "properties": {
        "aesthetik": {"type": "integer", "minimum": 1, "maximum": 10},
        "perspektive": {"type": "integer", "minimum": 1, "maximum": 10},
        "motion": {"type": "integer", "minimum": 1, "maximum": 10},
        "perspektive_art": {"type": "string", "enum": PERSPEKTIVEN},
        "portraet": {"type": "boolean"},
        "brauchbar": {"type": "boolean"},
        "motiv": {"type": "string"},
        "begruendung": {"type": "string"},
    },
    "required": ["aesthetik", "perspektive", "motion", "perspektive_art",
                 "portraet", "brauchbar", "motiv", "begruendung"],
}

AUFTRAG_SZENEN = """Unten steht die zeitlich geordnete Clip-Liste einer Reise:
Nummer | Aufnahmezeit | Perspektive | Motiv.
Gib jedem Clip eine Szenennummer. Clips, die für Zuschauer praktisch dasselbe zeigen
(gleicher Ort und gleiches Motiv), bekommen dieselbe Nummer. Verschiedene Motive am selben Ort
sind verschiedene Szenen. Führe jeden Clip genau einmal auf.

"""

SCHEMA_SZENEN = {
    "type": "object",
    "properties": {"clips": {"type": "array", "items": {
        "type": "object",
        "properties": {"nr": {"type": "integer"}, "szene": {"type": "integer"}},
        "required": ["nr", "szene"]}}},
    "required": ["clips"],
}


class ClipFehler(Exception):
    """Ein einzelner Clip konnte nicht verarbeitet werden."""


class Abbruch(Exception):
    """Weitermachen ist sinnlos (z. B. Schlüssel ungültig, Kontingent verbraucht)."""


# --------------------------------------------------------------------------
# ffmpeg / ffprobe
# --------------------------------------------------------------------------

def finde_programm(name: str) -> str | None:
    """
    Sucht ein Programm im PATH, neben dem Skript bzw. der exe und dort, wo winget es ablegt.
    Nach einem Update durch winget kennt Windows oft noch den alten PATH, bis zur Neuanmeldung.
    """
    eigene_datei = sys.executable if getattr(sys, "frozen", False) else __file__
    orte = [os.environ.get("PATH", ""), str(Path(eigene_datei).resolve().parent)]
    for variable, ordner in (("LOCALAPPDATA", "Microsoft/WinGet"), ("ProgramFiles", "WinGet")):
        if basis := os.environ.get(variable):
            winget = Path(basis) / ordner
            orte.append(str(winget / "Links"))
            orte += sorted(map(str, winget.glob("Packages/*FFmpeg*/**/bin")), reverse=True)
    if os.name == "nt":  # der gespeicherte PATH kann neuer sein als der dieses Fensters
        import winreg
        for wurzel, pfad in ((winreg.HKEY_CURRENT_USER, "Environment"), (
                winreg.HKEY_LOCAL_MACHINE,
                r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment")):
            try:
                with winreg.OpenKey(wurzel, pfad) as schluessel:
                    orte.append(os.path.expandvars(winreg.QueryValueEx(schluessel, "Path")[0]))
            except OSError:
                pass
    return next((treffer for ort in orte if ort and (treffer := shutil.which(name, path=ort))), None)


def starte(befehl: list[str]) -> str:
    """Führt ffmpeg/ffprobe aus und liefert die Ausgabe, sonst ClipFehler."""
    ergebnis = subprocess.run(
        befehl, stdin=subprocess.DEVNULL, capture_output=True,
        encoding="utf-8", errors="replace", **VERSTECKT,
    )
    if ergebnis.returncode != 0:
        zeilen = ergebnis.stderr.strip().splitlines()
        raise ClipFehler(zeilen[-1] if zeilen else f"Fehlercode {ergebnis.returncode}")
    return ergebnis.stdout


def lies_dauer(ffprobe: str, datei: Path) -> float:
    ausgabe = starte([ffprobe, "-v", "error", "-show_entries", "format=duration",
                      "-of", "default=noprint_wrappers=1:nokey=1", str(datei)])
    try:
        return float(ausgabe.strip())
    except ValueError:
        raise ClipFehler("Dauer konnte nicht gelesen werden") from None


def verkleinere(ffmpeg: str, quelle: Path, ziel: Path) -> None:
    """
    Erstellt eine kleine Kopie nur für die Bewertung (max. 960 Pixel, ohne Ton).

    Gemini sieht ohnehin nur wenige verkleinerte Bilder pro Sekunde. So werden pro
    Clip wenige MB statt oft über 100 MB hochgeladen. Die feste Bildrate macht
    aus VFR-Aufnahmen gleichmäßige Bilder; der echte Clip bleibt unberührt.
    """
    starte([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(quelle),
            "-map", "0:v:0",
            "-vf", "fps=12,scale='min(960,iw)':'min(960,ih)'"
                   ":force_original_aspect_ratio=decrease:force_divisible_by=2",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-pix_fmt", "yuv420p",
            "-movflags", "+faststart", str(ziel)])


# --------------------------------------------------------------------------
# Gemini
# --------------------------------------------------------------------------

class Gemini:
    """Kapselt alle Aufrufe der Gemini API und zählt die verbrauchten Token."""

    def __init__(self, schluessel: str, modell: str):
        from google import genai  # erst hier: --help und Prüfungen starten schnell
        from google.genai import types
        self.modell = modell
        self.token = [0, 0]  # Eingabe, Ausgabe
        self.client = genai.Client(api_key=schluessel, http_options=types.HttpOptions(
            timeout=300_000, retry_options=types.HttpRetryOptions(attempts=5, initial_delay=2)))

    def frage(self, inhalt: list[dict], schema: dict, denken: str) -> dict:
        """Stellt eine Anfrage und liefert die Antwort als geprüftes JSON-Objekt."""
        antwort = self.client.interactions.create(
            model=self.modell, input=inhalt,
            response_format={"type": "text", "mime_type": "application/json", "schema": schema},
            generation_config={"thinking_level": denken},
            store=False,  # Anfrage und Antwort nicht bei Google aufbewahren
        )
        self.zaehle(antwort.usage)
        try:
            daten = json.loads(antwort.output_text or "")
        except json.JSONDecodeError:
            daten = None
        if not isinstance(daten, dict):
            raise ClipFehler(f"keine verwertbare Antwort von Gemini (Status: {antwort.status})")
        return daten

    def zaehle(self, verbrauch) -> None:
        if not verbrauch:
            return
        ein = verbrauch.total_input_tokens or 0
        aus = (verbrauch.total_output_tokens or 0) + (verbrauch.total_thought_tokens or 0)
        self.token[0] += ein
        self.token[1] += aus
        preis_ein, preis_aus = PREISE.get(self.modell, (0, 0))
        melde_kosten((ein * preis_ein + aus * preis_aus) / 1e6)

    def bewerte(self, kopie: Path) -> dict:
        """Lädt die kleine Kopie hoch, lässt sie bewerten und löscht sie wieder."""
        datei = self.client.files.upload(file=str(kopie), config={"mime_type": "video/mp4"})
        try:
            ende = time.monotonic() + 180
            while not datei.state or datei.state.name != "ACTIVE":
                if datei.state and datei.state.name == "FAILED":
                    raise ClipFehler("Gemini konnte das Video nicht lesen")
                if time.monotonic() > ende:
                    raise ClipFehler("Gemini hat das Video nicht rechtzeitig verarbeitet")
                time.sleep(1)
                datei = self.client.files.get(name=datei.name)
            daten = self.frage([
                {"type": "video", "uri": datei.uri, "mime_type": "video/mp4",
                 "resolution": "low",
                 "processing": {"type": "static", "fps": BILDER_PRO_SEKUNDE}},
                {"type": "text", "text": AUFTRAG_CLIP},
            ], SCHEMA_CLIP, "low")
        finally:
            try:
                self.client.files.delete(name=datei.name)
            except Exception:
                pass  # Google löscht hochgeladene Dateien sonst selbst nach 48 Stunden
        try:
            for feld in GEWICHTE:
                daten[feld] = min(10, max(1, int(daten[feld])))
            if (daten["perspektive_art"] not in PERSPEKTIVEN
                    or type(daten["brauchbar"]) is not bool or type(daten["portraet"]) is not bool):
                raise ValueError
            return {feld: daten[feld] for feld in SCHEMA_CLIP["properties"]}
        except (KeyError, TypeError, ValueError):
            raise ClipFehler("unvollständige Bewertung von Gemini") from None

    def kosten(self) -> str:
        return kostentext(self.modell, *self.token)


def melde_kosten(usd: float) -> None:
    """Meldet dem Gesamtprogramm jede bezahlte Anfrage sofort, auch wenn der Lauf später abbricht."""
    if datei := os.environ.get("TRAVELVIDEO_KOSTENDATEI"):
        with open(datei, "a", encoding="ascii") as f:
            f.write(f"{usd:.6f}\n")


def kostentext(modell: str, ein: float, aus: float) -> str:
    if modell not in PREISE:
        return "unbekannt (kein Preis für dieses Modell hinterlegt)"
    preis_ein, preis_aus = PREISE[modell]
    return f"{komma((ein * preis_ein + aus * preis_aus) / 1e6, 2)} USD"


def deute_fehler(e: Exception) -> Exception:
    """Übersetzt API-Fehler; Abbruch, wenn auch alle weiteren Clips scheitern würden."""
    if isinstance(e, (ClipFehler, Abbruch)):
        return e
    code = getattr(e, "status_code", None) or getattr(e, "code", None)
    text = " ".join(str(e).split())[:300]
    if code in (401, 403) or "api key" in text.lower():
        return Abbruch(f"Gemini lehnt den Schlüssel in {SCHLUESSEL_NAME} ab. {text}")
    if code == 404:
        return Abbruch(f"Modell nicht gefunden, bitte --modell prüfen. {text}")
    if code == 429:
        return Abbruch("Das Gemini-Kontingent oder Guthaben ist im Moment aufgebraucht. "
                       f"Später einfach neu starten. {text}")
    return ClipFehler(text or type(e).__name__)


# --------------------------------------------------------------------------
# Auswahl (rein lokal)
# --------------------------------------------------------------------------

def aufnahmezeit(datei: Path) -> datetime:
    """Zeitstempel YYYYMMDD_HHMMSS aus dem Namen, sonst das Dateidatum."""
    treffer = re.search(ZEITSTEMPEL, datei.name)
    if treffer:
        try:
            return datetime.strptime(treffer[1], "%Y%m%d_%H%M%S")
        except ValueError:
            pass
    return datetime.fromtimestamp(datei.stat().st_mtime)


def zielname(datei: Path) -> str:
    """
    Name in "Szenen_Auswahl". Fehlt der Zeitstempel im Namen (z. B. DJI_0001.MP4), wird er
    vorangestellt. Sonst käme in PowerDirector DJI_0001 vor DJI_0804, auch wenn die Drohne
    nach DJI_0999 wieder bei 0001 zu zählen begann.
    """
    if re.search(ZEITSTEMPEL, datei.name):
        return datei.name
    return f"{aufnahmezeit(datei):%Y%m%d_%H%M%S}_{datei.name}"


def gesamtnote(bewertung: dict) -> float:
    return sum(bewertung[feld] * gewicht for feld, gewicht in GEWICHTE.items())


def tagesbudgets(vorrat: dict, ziel: float) -> dict:
    """Gleich viel Zeit pro Tag; was ein Tag nicht füllen kann, erhalten die anderen."""
    budgets, rest = {}, ziel
    for i, tag in enumerate(sorted(vorrat, key=vorrat.get)):
        budgets[tag] = min(vorrat[tag], rest / (len(vorrat) - i))
        rest -= budgets[tag]
    return budgets


def ohne_zweite_teile(clips: list[dict], beide_ab: float) -> list[dict]:
    """Behält von _part1 und _part2 nur den besseren, außer beide erreichen beide_ab."""
    gruppen = defaultdict(list)
    for clip in clips:
        gruppen[re.sub(r"_part[12]$", "", clip["datei"].stem, flags=re.I)].append(clip)
    behalten = []
    for gruppe in gruppen.values():
        if len(gruppe) > 1 and min(c["note"] for c in gruppe) < beide_ab:
            # Ein gutes Porträt geht vor: Es ist im Film ohnehin seltener.
            gruppe = [max(gruppe, key=lambda c: (
                c["portraet"] and c["note"] >= PORTRAET_MINDESTNOTE, c["note"]))]
        behalten += gruppe
    return behalten


def setze_portraets(clips: list[dict], budgets: dict, ziel: float) -> list[dict]:
    """Beste Porträts, die vorab gesetzt sind: höchstens eines pro Szene, verteilt auf die Tage."""
    gesetzt, szenen, pro_tag = [], set(), defaultdict(int)
    kandidaten = [c for c in clips if c["portraet"] and c["note"] >= PORTRAET_MINDESTNOTE]
    for clip in sorted(kandidaten, key=lambda c: -c["note"]):
        tag = clip["zeit"].date()
        if (len(gesetzt) < round(ziel / 60) and clip["szene"] not in szenen
                and pro_tag[tag] < max(1, round(budgets[tag] / PORTRAET_ABSTAND))
                and clip["dauer"] / 2 <= budgets[tag]):
            gesetzt.append(clip)
            szenen.add(clip["szene"])
            pro_tag[tag] += 1
    return gesetzt


def waehle_aus(clips: list[dict], ziel: float) -> list[dict]:
    """Wählt pro Tag die besten Clips und bevorzugt dabei noch nicht gezeigte Szenen."""
    tage = defaultdict(list)
    for clip in clips:
        tage[clip["zeit"].date()].append(clip)
    budgets = tagesbudgets({t: sum(c["dauer"] for c in cs) for t, cs in tage.items()}, ziel)

    auswahl = []
    gesetzt = setze_portraets(clips, budgets, ziel)
    uebertrag = 0.0  # Rundungsrest eines Tages, damit die Gesamtlänge stimmt
    szenen, blickwinkel = defaultdict(int), defaultdict(int)

    def nimm(clip: dict) -> float:
        auswahl.append(clip)
        szenen[clip["szene"]] += 1
        blickwinkel[clip["szene"], clip["perspektive_art"]] += 1
        return clip["dauer"]

    def punkte(c: dict) -> float:
        return (c["note"] - ABZUG_SZENE * szenen[c["szene"]]
                - ABZUG_PERSPEKTIVE * blickwinkel[c["szene"], c["perspektive_art"]])

    for clip in gesetzt:
        budgets[clip["zeit"].date()] -= nimm(clip)
    for tag in sorted(tage):
        offen = [c for c in tage[tag] if c not in gesetzt]
        rest = budgets[tag] + uebertrag
        while offen:
            bester = max(offen, key=punkte)
            if bester["dauer"] / 2 > rest:
                break
            offen.remove(bester)
            rest -= nimm(bester)
        uebertrag = rest
    return sorted(auswahl, key=lambda c: (c["zeit"], c["datei"].name.lower()))


# --------------------------------------------------------------------------
# Dateien
# --------------------------------------------------------------------------

def lade_speicher(datei: Path) -> dict:
    leer = {"bewertungen": {}, "szenen": {}, "kopiert": []}
    if not datei.exists():
        return leer
    try:
        return leer | json.loads(datei.read_text(encoding="utf-8"))
    except (ValueError, TypeError):
        raise Abbruch(f"{datei} ist beschädigt. Bitte umbenennen oder löschen; "
                      "danach werden alle Clips neu bewertet.") from None


def speichere(datei: Path, speicher: dict) -> None:
    temp = datei.with_name(datei.name + ".tmp")
    temp.write_text(json.dumps(speicher, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temp, datei)


def schreibe_xlsx(datei: Path, zeilen: list[list], breiten: list[int]) -> None:
    """
    Schreibt eine Tabelle, deren erste Zeile die Überschriften enthält.

    Bewusst kein CSV: LibreOffice und Excel trennen CSV je nach Einstellung verschieden, und
    das deutsche Dezimalkomma gilt dann als Spaltengrenze. In einer xlsx-Datei sind Spalten,
    Zahlen und Texte eindeutig; ein Text wird auch mit "=" am Anfang nie zur Formel.
    """
    def zelle(wert, stil: int) -> str:
        if isinstance(wert, (int, float)):
            # Stil 2: eine Nachkommastelle, ganze Zahlen ohne
            return f'<c s="{2 if isinstance(wert, float) else 0}"><v>{wert}</v></c>'
        text = re.sub(r"[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]", "", str(wert))
        text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        return f'<c s="{stil}" t="inlineStr"><is><t xml:space="preserve">{text}</t></is></c>'

    kopf = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    haupt = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    bezug = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    paket = "http://schemas.openxmlformats.org/package/2006"
    typ = "application/vnd.openxmlformats-officedocument.spreadsheetml"
    schrift = '<sz val="11"/><name val="Calibri"/>'
    basis_stil = 'numFmtId="0" fontId="0" fillId="0" borderId="0"'
    inhalt = {
        "[Content_Types].xml":
            f'<Types xmlns="{paket}/content-types">'
            '<Default Extension="rels" '
            'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            f'<Override PartName="/xl/workbook.xml" ContentType="{typ}.sheet.main+xml"/>'
            f'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="{typ}.worksheet+xml"/>'
            f'<Override PartName="/xl/styles.xml" ContentType="{typ}.styles+xml"/></Types>',
        "_rels/.rels":
            f'<Relationships xmlns="{paket}/relationships"><Relationship Id="rId1" '
            f'Type="{bezug}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        "xl/workbook.xml":
            f'<workbook xmlns="{haupt}" xmlns:r="{bezug}"><sheets>'
            f'<sheet name="{datei.stem}" sheetId="1" r:id="rId1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels":
            f'<Relationships xmlns="{paket}/relationships">'
            f'<Relationship Id="rId1" Type="{bezug}/worksheet" Target="worksheets/sheet1.xml"/>'
            f'<Relationship Id="rId2" Type="{bezug}/styles" Target="styles.xml"/></Relationships>',
        "xl/styles.xml":  # Stile: 0 normal, 1 fett (Überschrift), 2 Zahl mit einer Nachkommastelle
            f'<styleSheet xmlns="{haupt}"><numFmts count="1">'
            '<numFmt numFmtId="164" formatCode="0.0"/></numFmts>'
            f'<fonts count="2"><font>{schrift}</font><font><b/>{schrift}</font></fonts>'
            '<fills count="2"><fill><patternFill patternType="none"/></fill>'
            '<fill><patternFill patternType="gray125"/></fill></fills>'
            '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
            f'<cellStyleXfs count="1"><xf {basis_stil}/></cellStyleXfs><cellXfs count="3">'
            f'<xf {basis_stil} xfId="0"/>'
            '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
            '<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
            '</cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/>'
            "</cellStyles></styleSheet>",
        "xl/worksheets/sheet1.xml":
            f'<worksheet xmlns="{haupt}"><sheetViews><sheetView workbookViewId="0">'
            '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
            "</sheetView></sheetViews><cols>"
            + "".join(f'<col min="{n}" max="{n}" width="{b}" customWidth="1"/>'
                      for n, b in enumerate(breiten, 1))
            + "</cols><sheetData>"
            + "".join("<row>" + "".join(zelle(w, 0 if nr else 1) for w in zeile) + "</row>"
                      for nr, zeile in enumerate(zeilen))
            + "</sheetData></worksheet>",
    }
    temp = datei.with_name(datei.name + ".tmp")
    try:
        with zipfile.ZipFile(temp, "w", zipfile.ZIP_DEFLATED) as z:
            for name, text in inhalt.items():
                z.writestr(name, kopf + text)
        os.replace(temp, datei)
    finally:
        temp.unlink(missing_ok=True)


def schreibe_tabelle(datei: Path, clips: list[dict], gewaehlt: set[str]) -> None:
    """Übersicht aller Bewertungen für LibreOffice und Excel."""
    zeilen = [["Datei", "Ausgewählt", "Note", "Ästhetik", "Perspektive", "Motion", "Art", "Szene",
               "Porträt", "Brauchbar", "Dauer (s)", "Motiv", "Begründung"]]
    for c in clips:
        zeilen.append([
            c["datei"].name, "ja" if c["datei"].name in gewaehlt else "nein",
            round(c["note"], 1), c["aesthetik"], c["perspektive"], c["motion"],
            c["perspektive_art"], c["szene"] if c["brauchbar"] else "",
            "ja" if c["portraet"] else "nein", "ja" if c["brauchbar"] else "nein",
            round(c["dauer"], 1), c["motiv"], c["begruendung"]])
    schreibe_xlsx(datei, zeilen, [36, 12, 7, 10, 12, 8, 12, 8, 9, 11, 10, 60, 120])


def uebernehme(auswahl: list[dict], eingang: Path, ausgang: Path,
               frueher: list[str]) -> list[str]:
    """
    Kopiert die Auswahl und entfernt Kopien eines früheren Laufs, die nicht mehr
    dazugehören. Gelöscht wird nur, was dieses Programm selbst kopiert hat und
    dessen Vorlage noch gleich groß vorhanden ist. Rückgabe: eigene Kopien.
    """
    ausgang.mkdir(exist_ok=True)
    namen = {zielname(c["datei"]) for c in auswahl}
    vorlagen = {zielname(p): p for p in eingang.iterdir() if p.is_file()}
    eigene = set()
    for name in set(frueher) - namen:
        kopie, vorlage = ausgang / name, vorlagen.get(name)
        if kopie.is_file():
            if vorlage and vorlage.stat().st_size == kopie.stat().st_size:
                kopie.unlink()
            else:
                eigene.add(name)
                print(f"Hinweis: {name} gehört nicht mehr zur Auswahl, wurde aber "
                      "nicht gelöscht, weil die Vorlage fehlt oder anders ist.")
    for clip in auswahl:
        quelle, ziel = clip["datei"], ausgang / zielname(clip["datei"])
        if ziel.exists():
            if ziel.stat().st_size == quelle.stat().st_size:
                eigene |= {ziel.name} & set(frueher)
                continue
            if ziel.name not in frueher:
                print(f"Hinweis: {ziel.name} liegt schon mit anderem Inhalt in {ausgang.name} "
                      "und bleibt unverändert.")
                continue
        temp = ziel.with_name(ziel.stem + ".tmp" + ziel.suffix)
        try:
            shutil.copyfile(quelle, temp)
            shutil.copystat(quelle, temp)
            os.replace(temp, ziel)
        finally:
            temp.unlink(missing_ok=True)
        eigene.add(ziel.name)
    return sorted(eigene)


# --------------------------------------------------------------------------
# Ablauf
# --------------------------------------------------------------------------

def zeit(sekunden: float) -> str:
    """Formatiert Sekunden als H:MM:SS."""
    s = round(sekunden)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def komma(wert: float, stellen: int = 1) -> str:
    """Zahl mit deutschem Dezimalkomma."""
    return f"{wert:.{stellen}f}".replace(".", ",")


def zahl(text: str) -> float:
    """Zahl mit Punkt oder Komma, größer als 0."""
    wert = float(text.replace(",", "."))
    if not 0 < wert < 10_000:
        raise ValueError
    return wert


def kennung(datei: Path) -> str:
    """Erkennt einen unveränderten Clip wieder, ohne ihn ganz zu lesen."""
    s = datei.stat()
    return f"{datei.name}|{s.st_size}|{int(s.st_mtime)}"


def bewerte_alle(gemini: Gemini, ffmpeg: str, offen: list[dict], modell: str,
                 speicher: dict, speicherdatei: Path) -> int:
    """Bewertet die offenen Clips und sichert jedes Ergebnis sofort. Rückgabe: Fehler."""
    fehler = 0
    with tempfile.TemporaryDirectory(prefix="travelvideo_") as tmp:
        def aufgabe(nr: int, clip: dict) -> dict:
            kopie = Path(tmp) / f"clip_{nr}.mp4"
            try:
                verkleinere(ffmpeg, clip["datei"], kopie)
                return gemini.bewerte(kopie)
            finally:
                kopie.unlink(missing_ok=True)

        pool = ThreadPoolExecutor(GLEICHZEITIG)
        try:
            laeufe = {pool.submit(aufgabe, nr, c): c for nr, c in enumerate(offen, 1)}
            for fertig, lauf in enumerate(as_completed(laeufe), 1):
                clip = laeufe[lauf]
                anfang = f"[{fertig}/{len(offen)}] {clip['datei'].name}"
                try:
                    b = lauf.result()
                except Exception as e:
                    e = deute_fehler(e)
                    if isinstance(e, Abbruch):
                        raise e from None
                    fehler += 1
                    print(f"{anfang}: FEHLER - {e}", flush=True)
                    continue
                speicher["bewertungen"][clip["kennung"]] = {"modell": modell, **b}
                speichere(speicherdatei, speicher)
                note = f"Note {komma(gesamtnote(b))}" if b["brauchbar"] else "unbrauchbar"
                print(f"{anfang}: {note}, {b['motiv']}", flush=True)
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
    return fehler


def bestimme_szenen(gemini_holen, clips: list[dict], modell: str, speicher: dict,
                    speicherdatei: Path) -> None:
    """Trägt bei jedem Clip die Szenennummer ein (gespeichert, solange nichts ändert)."""
    liste = "\n".join(f"{nr} | {c['zeit']:%d.%m.%Y %H:%M:%S} | {c['perspektive_art']} | "
                      f"{' '.join(c['motiv'].split())}" for nr, c in enumerate(clips, 1))
    pruefsumme = hashlib.sha256(f"{modell}\n{liste}".encode()).hexdigest()
    if speicher["szenen"].get("pruefsumme") != pruefsumme:
        print("\nErkenne gleiche Szenen ...", flush=True)
        try:
            daten = gemini_holen().frage([{"type": "text", "text": AUFTRAG_SZENEN + liste}],
                                         SCHEMA_SZENEN, "low")
            nummern = {str(e["nr"]): int(e["szene"]) for e in daten["clips"]}
        except (KeyError, TypeError, ValueError):
            raise Abbruch("Die Szenen konnten nicht erkannt werden. Bitte neu starten; "
                          "die Bewertungen sind gespeichert.") from None
        except Exception as e:
            raise Abbruch(f"Szenenerkennung fehlgeschlagen: {deute_fehler(e)}\n"
                          "Bitte neu starten; die Bewertungen sind gespeichert.") from None
        speicher["szenen"] = {"pruefsumme": pruefsumme, "nummern": nummern}
        speichere(speicherdatei, speicher)
    nummern = speicher["szenen"]["nummern"]
    for nr, clip in enumerate(clips, 1):
        clip["szene"] = nummern.get(str(nr), -nr)  # vergessene Clips: eigene Szene


def lass_weg(kandidaten: list[dict], liste: str | None) -> list[dict]:
    """Ohne die Clips, die der Film schon als Selfie zeigt oder die dort abgewählt wurden."""
    try:
        ohne = set(json.loads(Path(liste).read_text("utf-8")).get("ohne", [])) if liste else set()
    except (OSError, ValueError):
        return kandidaten
    # Besteht eine Reise nur aus Selfies, bleibt es bei allen: Ohne Szenen gibt es keinen Film
    return [c for c in kandidaten if c["datei"].name not in ohne] or kandidaten


def verarbeite(basis: Path, args, ffmpeg: str, ffprobe: str) -> int:
    eingang = basis / EINGANG
    if not eingang.is_dir():
        raise Abbruch(f"Ordner nicht gefunden: {eingang}\n"
                      "Bitte zuerst 01_split ausführen.")
    dateien = [p for p in eingang.iterdir()
               if p.is_file() and p.suffix.lower() in ENDUNGEN and ".tmp." not in p.name]
    if not dateien:
        raise Abbruch(f"Keine .mp4- oder .mov-Dateien in: {eingang}")

    clips, fehler = [], 0
    for datei in dateien:
        try:
            clips.append({"datei": datei, "zeit": aufnahmezeit(datei),
                          "kennung": kennung(datei), "dauer": lies_dauer(ffprobe, datei)})
        except ClipFehler as e:
            fehler += 1
            print(f"{datei.name}: FEHLER - {e}")
    clips.sort(key=lambda c: (c["zeit"], c["datei"].name.lower()))

    speicherdatei = basis / SPEICHERDATEI
    speicher = lade_speicher(speicherdatei)
    bewertungen = speicher["bewertungen"]

    def gueltig(clip: dict) -> bool:
        """Bewertung vom gewählten Modell und mit allen heutigen Merkmalen vorhanden?"""
        b = bewertungen.get(clip["kennung"], {})
        return b.get("modell") == args.modell and b.keys() >= SCHEMA_CLIP["properties"].keys()

    offen = [c for c in clips if args.neu or not gueltig(c)]
    material = sum(c["dauer"] for c in clips)
    print(f"{len(clips)} Clips gefunden ({zeit(material)}), davon neu zu bewerten: {len(offen)}")

    gemini = None

    def gemini_holen() -> Gemini:
        nonlocal gemini
        if gemini is None:
            schluessel = os.environ.get(SCHLUESSEL_NAME, "").strip()
            if not schluessel:
                raise Abbruch(f"Die Umgebungsvariable {SCHLUESSEL_NAME} ist nicht gesetzt.\n"
                              "Falls du sie gerade erst angelegt hast: Terminal schließen und "
                              "neu öffnen.")
            gemini = Gemini(schluessel, args.modell)
        return gemini

    if offen:
        gemini_holen()
        ein = sum(c["dauer"] * BILDER_PRO_SEKUNDE * TOKEN_PRO_BILD + 700 for c in offen)
        print(f"Modell: {args.modell}. Geschätzte Kosten: "
              f"{kostentext(args.modell, ein, 700 * len(offen))}")
        if not args.ja:
            print("Verkleinerte Kopien der Clips (ohne Ton) werden zur Bewertung an Google "
                  "gesendet.")
            if input("Starten? [J/n]: ").strip().lower() not in ("", "j", "ja"):
                print("Nichts gesendet.")
                return 0
        print()
        fehler += bewerte_alle(gemini, ffmpeg, offen, args.modell, speicher, speicherdatei)

    if args.nur_bewerten:
        print(f"{sum(map(gueltig, clips))} von {len(clips)} Clips sind bewertet.")
        if gemini:
            print(f"Kosten dieses Laufs: {gemini.kosten()}")
        return 1 if fehler else 0

    # Nur Clips mit einer Bewertung des gewählten Modells, damit Noten vergleichbar sind
    bewertet = []
    for c in clips:
        if gueltig(c):
            b = bewertungen[c["kennung"]]
            bewertet.append({**c, **b, "note": gesamtnote(b), "szene": 0})
    brauchbar = [c for c in bewertet if c["brauchbar"]]
    if not brauchbar:
        raise Abbruch("Kein brauchbarer Clip bewertet, deshalb keine Auswahl erstellt.")
    bestimme_szenen(gemini_holen, brauchbar, args.modell, speicher, speicherdatei)

    gut = [c for c in brauchbar if c["note"] >= args.mindestnote]
    kandidaten = lass_weg(ohne_zweite_teile(gut, args.beide_teile), args.ohne)
    ziel = args.minuten * 60
    auswahl = waehle_aus(kandidaten, ziel)
    if args.ziel:  # eigener Ordner je Film: Auswahl und Liste der Kopien gehören zusammen
        ziel_basis = Path(args.ziel).resolve()
        ziel_basis.mkdir(parents=True, exist_ok=True)
        ausgang, merkdatei = ziel_basis / AUSGANG, ziel_basis / KOPIENLISTE
        # Vorher merken, was kopiert wird: Sonst gälten Kopien nach einem Abbruch als fremd und
        # blieben bei einer anderen Auswahl im Film liegen.
        eigene = sorted({*lade_speicher(merkdatei)["kopiert"], *(zielname(c["datei"]) for c in auswahl)})
        speichere(merkdatei, {"kopiert": eigene})
        speichere(merkdatei, {"kopiert": uebernehme(auswahl, eingang, ausgang, eigene)})
        tabelle = ziel_basis / TABELLE
    else:
        ausgang, tabelle = basis / AUSGANG, basis / TABELLE
        speicher["kopiert"] = uebernehme(auswahl, eingang, ausgang, speicher["kopiert"])
        speichere(speicherdatei, speicher)

    try:
        schreibe_tabelle(tabelle, bewertet, {c["datei"].name for c in auswahl})
    except PermissionError:
        print(f"Hinweis: {TABELLE} ist noch geöffnet und wurde nicht aktualisiert.")

    laenge = sum(c["dauer"] for c in auswahl)
    print("\n" + "=" * 46)
    print("Zusammenfassung")
    print("=" * 46)
    print(f"Bewertete Clips:      {len(bewertet)} von {len(dateien)}")
    print(f"Unbrauchbar:          {len(bewertet) - len(brauchbar)}")
    print(f"Unter Mindestnote:    {len(brauchbar) - len(gut)} "
          f"(Grenze {komma(args.mindestnote)})")
    print(f"Zweite Teile:         {len(gut) - len(kandidaten)} weggelassen "
          f"(beide nur ab Note {komma(args.beide_teile)})")
    print(f"Ausgewählt:           {len(auswahl)} Clips, {zeit(laenge)} (h:mm:ss)")
    print(f"  davon Porträts:     {sum(c['portraet'] for c in auswahl)} "
          f"von {sum(c['portraet'] for c in kandidaten)} möglichen")
    print(f"Fehler:               {fehler}")
    if gemini:
        print(f"Kosten dieses Laufs:  {gemini.kosten()}")
    je_tag = defaultdict(lambda: [0, 0.0])
    for c in auswahl:
        je_tag[c["zeit"].date()][0] += 1
        je_tag[c["zeit"].date()][1] += c["dauer"]
    for tag, (anzahl, sekunden) in je_tag.items():
        print(f"  {tag:%d.%m.%Y}: {anzahl} Clips, {zeit(sekunden)}")
    if laenge < ziel - 30:
        print(f"\nHinweis: Das Ziel von {komma(args.minuten)} Minuten wurde nicht erreicht. Es gibt "
              "nicht genug passende Clips. Mehr Auswahl geben --mindestnote und --beide-teile "
              "mit tieferen Werten.")
    if fehler:
        print("\nHinweis: Clips mit Fehler fehlen in der Auswahl. Ein neuer Start "
              "bewertet nur diese noch einmal.")
    print(f"\nAuswahl:      {ausgang}\nBewertungen:  {tabelle}")
    return 1 if fehler else 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Bewertet die Clips in 'Vorbereitet' mit Gemini und kopiert die besten "
                    "nach 'Szenen_Auswahl'.")
    parser.add_argument("quellordner", nargs="?", help='z. B. "E:\\Videoquelle"')
    parser.add_argument("--minuten", type=zahl, help="Ziellänge (Standard: 30)")
    parser.add_argument("--mindestnote", type=zahl, default=STANDARD_MINDESTNOTE,
                        help="schlechtere Clips nie wählen, 1 bis 10 (Standard: 5)")
    parser.add_argument("--beide-teile", type=zahl, default=BEIDE_TEILE_AB, metavar="NOTE",
                        help="beide Teile eines geteilten Clips nur, wenn jeder mindestens "
                             "diese Note hat; 11 = nie (Standard: 8)")
    parser.add_argument("--modell", default=STANDARDMODELL,
                        help=f"Standard: {STANDARDMODELL}, günstiger: gemini-3.5-flash-lite")
    parser.add_argument("--ziel", help="Ordner für die Auswahl (Standard: der Quellordner)")
    parser.add_argument("--ohne", help="JSON-Datei mit Clips, die nicht gewählt werden sollen")
    parser.add_argument("--nur-bewerten", action="store_true", help="bewerten, aber noch nicht wählen")
    parser.add_argument("--neu", action="store_true",
                        help="gespeicherte Bewertungen ignorieren (kostet erneut)")
    parser.add_argument("--ja", action="store_true", help="ohne Rückfrage starten")
    args = parser.parse_args()

    ffmpeg, ffprobe = finde_programm("ffmpeg"), finde_programm("ffprobe")
    if not ffmpeg or not ffprobe:
        raise Abbruch("ffmpeg oder ffprobe nicht gefunden.\n"
                      "So installierst du beide: Terminal öffnen und eingeben:\n"
                      "    winget install Gyan.FFmpeg\n"
                      "Danach dieses Programm in einem neuen Fenster starten.")

    eingabe = args.quellordner
    if not eingabe:
        if STANDARDORDNER.is_dir():
            eingabe = (input(f"Quellordner [Enter = {STANDARDORDNER}]: ").strip()
                       or str(STANDARDORDNER))
        else:
            eingabe = input("Quellordner mit den Rohdaten: ")
        if args.minuten is None:
            try:
                args.minuten = zahl(input("Ziellänge in Minuten [Enter = 30]: ").strip() or "30")
            except ValueError:
                raise Abbruch("Die Ziellänge muss eine Zahl größer als 0 sein.") from None
    if args.minuten is None:
        args.minuten = STANDARD_MINUTEN
    # Windows übergibt bei "E:\Ordner\" ein überzähliges Anführungszeichen
    eingabe = eingabe.strip().strip('"').strip()
    if not eingabe or not Path(eingabe).is_dir():
        raise Abbruch(f"Ordner nicht gefunden: {eingabe or '(keine Eingabe)'}")
    basis = Path(eingabe).resolve()
    if basis.name.lower() == EINGANG.lower():
        basis = basis.parent  # auch "E:\Videoquelle\Vorbereitet" ist erlaubt
    return verarbeite(basis, args, ffmpeg, ffprobe)


def fenster_offen_halten() -> None:
    """Wartet auf Enter, wenn die exe per Doppelklick ein eigenes Fenster bekam."""
    if not getattr(sys, "frozen", False) or os.name != "nt" or not sys.stdin.isatty():
        return
    import ctypes
    # An einem eigenen Fenster hängen nur die zwei Prozesse der exe selbst,
    # bei einem Start aus dem Terminal zusätzlich dessen Shell.
    prozesse = ctypes.windll.kernel32.GetConsoleProcessList((ctypes.c_uint * 8)(), 8)
    if prozesse <= 2:
        input("\nEnter drücken zum Beenden ...")


if __name__ == "__main__":
    for ausgabe in (sys.stdout, sys.stderr):
        ausgabe.reconfigure(errors="replace")  # Sonderzeichen in Namen: kein Absturz
    try:
        code = main()
    except (Abbruch, OSError) as e:
        print(f"\nFEHLER: {e}")
        code = 2
    except (KeyboardInterrupt, EOFError):
        print("\nAbgebrochen. Fertige Bewertungen sind gespeichert.")
        code = 130
    try:
        fenster_offen_halten()
    except (KeyboardInterrupt, EOFError):
        pass
    sys.exit(code)
