#!/usr/bin/env python3
"""
03_trim.py - Schneidet die ausgewählten Clips auf ihre beste Stelle zu.

Nimmt die Clips aus "Szenen_Auswahl" (Ergebnis von 02_select.py) und legt gekürzte
Kopien in "Szenen_Zuschnitt" ab. Originale, "Vorbereitet" und "Szenen_Auswahl" werden
nur gelesen.

  1. Gemini sieht eine verkleinerte Kopie ohne Ton mit eingeblendeter Laufzeit und nennt
     die beste zusammenhängende Stelle. Die Kopie bei Google wird danach gelöscht.
  2. Der Schnitt läuft lokal und bildgenau. Dafür wird das Stück in hoher Qualität neu
     kodiert, in Originalauflösung und mit den originalen Bildzeiten.

Aufruf:
  python 03_trim.py "E:\\Videoquelle"
  python 03_trim.py "E:\\Videoquelle" --anzahl 5        (erst einmal 5 Clips probieren)
  python 03_trim.py "E:\\Videoquelle" --min 4 --max 8

Gefundene Stellen werden gespeichert. Ein neuer Lauf bearbeitet nur neue Clips.

Voraussetzungen wie bei 02_select.py. Diese Datei muss im selben Ordner liegen.
"""

from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path


def lade_select():
    """Lädt 02_select.py (der Name beginnt mit einer Ziffer, "import" geht daher nicht)."""
    datei = Path(__file__).resolve().with_name("02_select.py")
    if not datei.exists():
        sys.exit(f"FEHLER: {datei.name} fehlt. Es muss im selben Ordner liegen: {datei.parent}")
    spec = importlib.util.spec_from_file_location("select02", datei)
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    return modul


s2 = lade_select()
Abbruch, ClipFehler, komma, zeit = s2.Abbruch, s2.ClipFehler, s2.komma, s2.zeit

EINGANG = s2.AUSGANG  # "Szenen_Auswahl"
AUSGANG = "Szenen_Zuschnitt"
# Wie bei 02_select neben dem Ordner, damit Strg+A darin nur Clips erfasst
SPEICHERDATEI = "Zuschnitt_Stellen.json"
TABELLE = "Zuschnitt_Stellen.csv"

STANDARD_MIN = 5.0
STANDARD_MAX = 10.0
KAUM_KUERZER = 0.5  # spart der Schnitt weniger Sekunden, bleibt der Clip unverändert
CRF = 17            # Qualität der Neukodierung; kleiner = besser und größer

AUFTRAG = """Du bist Cutter eines Reisefilms. Suche in diesem einzelnen Clip die beste
zusammenhängende Stelle, die in den Film kommt. Der Balken unter dem Bild zeigt die Laufzeit
in Sekunden; lies die Zeiten dort ab. Der Balken gehört nicht zur Aufnahme.
Der Clip dauert @DAUER@ Sekunden. Die Stelle muss zwischen @MIN@ und @MAX@ Sekunden lang sein.

- Zeige den Höhepunkt: den stärksten Moment, z. B. wenn das Motiv am schönsten im Bild steht,
  die Aussicht sich öffnet, etwas geschieht oder eine Person in die Kamera schaut oder lacht.
- Kamerabewegungen und Handlungen nicht mittendrin abbrechen. Lass etwas Luft vor und nach dem
  Höhepunkt.
- Meide Wackeln, Ruckeln, Suchen nach dem Motiv, Unschärfe und verdeckte Sicht, die oft am
  Anfang und Ende eines Clips vorkommen.
- Ist der Clip überall gleich gut, nimm die ruhigste Stelle und nutze die erlaubte Länge aus.

Antworte mit:
- start, ende: Laufzeit in Sekunden, mit einer Nachkommastelle
- hoehepunkt: Laufzeit des stärksten Moments, zwischen start und ende
- grund: ein kurzer deutscher Satz, was an der Stelle zu sehen ist und warum sie die beste ist"""

SCHEMA = {
    "type": "object",
    "properties": {
        "start": {"type": "number"},
        "ende": {"type": "number"},
        "hoehepunkt": {"type": "number"},
        "grund": {"type": "string"},
    },
    "required": ["start", "ende", "hoehepunkt", "grund"],
}


# --------------------------------------------------------------------------
# Beste Stelle suchen
# --------------------------------------------------------------------------

def schriftart() -> str:
    """Schrift für die Laufzeit. Unter Windows fest angegeben, sonst sucht ffmpeg lange."""
    if os.name != "nt":
        return ""
    datei = Path(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", "arial.ttf")
    return f"fontfile='{datei.as_posix()}':".replace(":/", r"\:/", 1)


def vorschau(ffmpeg: str, quelle: Path, ziel: Path) -> None:
    """Kleine Kopie ohne Ton mit der Laufzeit in einem Balken unter dem Bild."""
    laufzeit = r"%{eif\:floor(t+0.001)\:d}.%{eif\:mod(floor((t+0.001)*10)\,10)\:d} s"
    s2.starte([
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(quelle), "-map", "0:v:0",
        "-vf", "setpts=PTS-STARTPTS,fps=12,scale='min(960,iw)':'min(960,ih)'"
               ":force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1,"
               "pad=iw:ih+100:0:0:black,"
               f"drawtext={schriftart()}text='{laufzeit}'"
               ":fontcolor=white:fontsize=88:x=(w-tw)/2:y=h-90",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-pix_fmt", "yuv420p",
        "-movflags", "+faststart", str(ziel)])


class Gemini(s2.Gemini):
    def finde_stelle(self, kopie: Path, dauer: float, kuerzest: float, laengst: float) -> dict:
        """Lädt die kleine Kopie hoch, lässt die beste Stelle suchen und löscht sie wieder."""
        auftrag = (AUFTRAG.replace("@DAUER@", f"{dauer:.1f}")
                   .replace("@MIN@", f"{kuerzest:g}")
                   .replace("@MAX@", f"{min(laengst, dauer):.1f}"))
        datei = self.client.files.upload(file=str(kopie), config={"mime_type": "video/mp4"})
        try:
            schluss = time.monotonic() + 180
            while not datei.state or datei.state.name != "ACTIVE":
                if datei.state and datei.state.name == "FAILED":
                    raise ClipFehler("Gemini konnte das Video nicht lesen")
                if time.monotonic() > schluss:
                    raise ClipFehler("Gemini hat das Video nicht rechtzeitig verarbeitet")
                time.sleep(1)
                datei = self.client.files.get(name=datei.name)
            daten = self.frage([
                {"type": "video", "uri": datei.uri, "mime_type": "video/mp4",
                 "resolution": "low",
                 "processing": {"type": "static", "fps": s2.BILDER_PRO_SEKUNDE}},
                {"type": "text", "text": auftrag},
            ], SCHEMA, "low")
        finally:
            try:
                self.client.files.delete(name=datei.name)
            except Exception:
                pass  # Google löscht hochgeladene Dateien sonst selbst nach 48 Stunden
        try:
            start, ende, spitze = (float(daten[f]) for f in ("start", "ende", "hoehepunkt"))
            # Der Vergleich ist auch bei "nan" falsch. 1 s Toleranz für Rundungen am Ende.
            if not 0 <= start < ende <= dauer + 1:
                raise ValueError
            if not start <= spitze <= ende:
                spitze = (start + ende) / 2
            return {"start": start, "ende": ende, "hoehepunkt": spitze,
                    "grund": str(daten["grund"])}
        except (KeyError, TypeError, ValueError):
            raise ClipFehler("Gemini nannte keine gültige Stelle") from None


def passe_an(stelle: dict, dauer: float, kuerzest: float, laengst: float) -> tuple[float, float]:
    """Hält die erlaubte Länge ein: zu kurze Stellen wachsen, zu lange behalten den Höhepunkt."""
    start, ende = stelle["start"], min(stelle["ende"], dauer)
    laenge = min(max(ende - start, kuerzest), laengst, dauer)
    if laenge < ende - start:  # Höhepunkt in die Mitte, aber innerhalb der Stelle bleiben
        start = min(max(stelle["hoehepunkt"] - laenge / 2, start), ende - laenge)
    elif laenge > ende - start:  # nach beiden Seiten gleich viel dazunehmen
        start = (start + ende - laenge) / 2
    start = min(max(start, 0.0), dauer - laenge)
    return start, start + laenge


# --------------------------------------------------------------------------
# Bildgenau schneiden
# --------------------------------------------------------------------------

def lies_video(ffprobe: str, datei: Path) -> tuple[str, list[float]]:
    """Codec und Zeiten aller Bilder, gezählt ab dem Dateianfang wie bei -ss."""
    daten = json.loads(s2.starte([
        ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries",
        "packet=pts_time:stream=codec_name:format=start_time", "-of", "json", str(datei)]))
    beginn = float(daten.get("format", {}).get("start_time", 0) or 0)
    zeiten = sorted(float(p["pts_time"]) - beginn
                    for p in daten.get("packets", []) if "pts_time" in p)
    if len(zeiten) < 2 or not daten.get("streams"):
        raise ClipFehler("keine Bilder gefunden")
    return daten["streams"][0].get("codec_name", ""), zeiten


def schneide(ffmpeg: str, ffprobe: str, quelle: Path, ziel: Path,
             start: float, ende: float) -> None:
    """Schreibt die Bilder von start bis ende neu kodiert nach ziel."""
    codec, zeiten = lies_video(ffprobe, quelle)
    erstes = min(range(len(zeiten)), key=lambda i: abs(zeiten[i] - start))
    danach = next((i for i, t in enumerate(zeiten) if t >= ende - 0.001), len(zeiten))
    if danach <= erstes:
        raise ClipFehler("die Stelle enthält keine Bilder")
    # Zwischen zwei Bildern ansetzen, damit Rundungen kein Bild kosten oder dazugeben
    ab = 0.0 if erstes == 0 else (zeiten[erstes - 1] + zeiten[erstes]) / 2
    bis = zeiten[-1] + 1 if danach == len(zeiten) else (zeiten[danach - 1] + zeiten[danach]) / 2

    # HEVC (z. B. S22 mit HDR) bleibt HEVC, sonst gingen 10-Bit-Farben verloren
    kodierer = (["libx265", "-tag:v", "hvc1", "-x265-params", "log-level=error"]
                if codec == "hevc" else ["libx264"])
    temp = ziel.with_name(ziel.stem + ".tmp.mp4")
    try:
        s2.starte([
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-ss", f"{ab:.6f}", "-t", f"{bis - ab:.6f}", "-i", str(quelle),
            "-map", "0:v:0", "-map", "0:a:0?", "-map_metadata", "0",
            "-c:v", *kodierer, "-preset", "fast", "-crf", str(CRF),
            # Bildzeiten genau behalten, auch bei variabler Bildrate. Ohne die feine
            # Zeitbasis rundet ffmpeg sie auf 1/30 s und verwirft dabei einzelne Bilder.
            "-vf", "setpts=PTS-STARTPTS", "-fps_mode", "passthrough",
            "-enc_time_base:v", "1:90000",
            "-c:a", "aac", "-b:a", "256k", "-movflags", "+faststart", str(temp)])
        anzahl = len(lies_video(ffprobe, temp)[1])
        if anzahl != danach - erstes:
            raise ClipFehler(f"Schnitt ungenau: {anzahl} statt {danach - erstes} Bilder")
        shutil.copystat(quelle, temp)
        os.replace(temp, ziel)
    finally:
        temp.unlink(missing_ok=True)


def kopiere(quelle: Path, ziel: Path) -> None:
    temp = ziel.with_name(ziel.stem + ".tmp.mp4")
    try:
        shutil.copyfile(quelle, temp)
        shutil.copystat(quelle, temp)
        os.replace(temp, ziel)
    finally:
        temp.unlink(missing_ok=True)


# --------------------------------------------------------------------------
# Ablauf
# --------------------------------------------------------------------------

def lade_speicher(datei: Path) -> dict:
    leer = {"stellen": {}, "erstellt": {}}
    if not datei.exists():
        return leer
    try:
        return leer | json.loads(datei.read_text(encoding="utf-8"))
    except (ValueError, TypeError):
        raise Abbruch(f"{datei} ist beschädigt. Bitte umbenennen oder löschen; "
                      "danach werden alle Stellen neu gesucht.") from None


def suche_stellen(gemini: Gemini, ffmpeg: str, offen: list[dict], args,
                  speicher: dict, speicherdatei: Path) -> int:
    """Sucht die Stellen der offenen Clips und sichert jede sofort. Rückgabe: Fehler."""
    fehler = 0
    with tempfile.TemporaryDirectory(prefix="travelvideo_") as tmp:
        def aufgabe(nr: int, clip: dict) -> dict:
            kopie = Path(tmp) / f"clip_{nr}.mp4"
            try:
                vorschau(ffmpeg, clip["datei"], kopie)
                return gemini.finde_stelle(kopie, clip["dauer"], args.min, args.max)
            finally:
                kopie.unlink(missing_ok=True)

        pool = ThreadPoolExecutor(s2.GLEICHZEITIG)
        try:
            laeufe = {pool.submit(aufgabe, nr, c): c for nr, c in enumerate(offen, 1)}
            for fertig, lauf in enumerate(as_completed(laeufe), 1):
                clip = laeufe[lauf]
                anfang = f"[{fertig}/{len(offen)}] {clip['datei'].name}"
                try:
                    stelle = lauf.result()
                except Exception as e:
                    e = s2.deute_fehler(e)
                    if isinstance(e, Abbruch):
                        raise e from None
                    fehler += 1
                    print(f"{anfang}: FEHLER - {e}", flush=True)
                    continue
                speicher["stellen"][clip["kennung"]] = {**clip["vorgabe"], **stelle}
                s2.speichere(speicherdatei, speicher)
                print(f"{anfang}: {stelle['grund']}", flush=True)
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
    return fehler


def raeume_auf(ausgang: Path, erstellt: dict, namen: set[str]) -> None:
    """Entfernt eigene Zuschnitte, deren Clip nicht mehr zur Auswahl gehört."""
    for name in sorted(set(erstellt) - namen):
        datei = ausgang / name
        if datei.is_file() and datei.stat().st_size != erstellt[name]["bytes"]:
            print(f"Hinweis: {name} gehört nicht mehr zur Auswahl, wurde aber nicht gelöscht, "
                  "weil die Datei seither verändert wurde.")
        else:
            datei.unlink(missing_ok=True)
        del erstellt[name]


def schreibe_tabelle(datei: Path, clips: list[dict]) -> None:
    """Übersicht für Excel (Semikolon, deutsches Komma)."""
    with datei.open("w", encoding="utf-8-sig", newline="") as f:
        tabelle = csv.writer(f, delimiter=";")
        tabelle.writerow(["Datei", "Dauer vorher (s)", "Start (s)", "Ende (s)",
                          "Dauer nachher (s)", "Grund"])
        for c in clips:
            tabelle.writerow([c["ziel"], komma(c["dauer"]), komma(c["start"]), komma(c["ende"]),
                              komma(c["ende"] - c["start"]),
                              c["grund"].lstrip("=+-@ \t\r\n")])  # keine Excel-Formel


def verarbeite(basis: Path, args, ffmpeg: str, ffprobe: str) -> int:
    eingang, ausgang = basis / EINGANG, basis / AUSGANG
    if not eingang.is_dir():
        raise Abbruch(f"Ordner nicht gefunden: {eingang}\n"
                      "Bitte zuerst 02_select ganz durchlaufen lassen.")
    if any(".tmp." in p.name for p in eingang.iterdir()):
        raise Abbruch(f"In {EINGANG} wird gerade noch kopiert. Bitte warten, bis 02_select "
                      "fertig ist.")
    dateien = sorted((p for p in eingang.iterdir()
                      if p.is_file() and p.suffix.lower() in s2.ENDUNGEN),
                     key=lambda p: p.name.lower())
    if not dateien:
        raise Abbruch(f"Keine .mp4- oder .mov-Dateien in: {eingang}")

    clips, fehler, vergeben = [], 0, set()
    for datei in dateien:
        # Endung immer .mp4; bei a.mp4 und a.mov behält der zweite Clip sie im Namen
        ziel = datei.stem + ".mp4"
        if ziel.lower() in vergeben:
            ziel = datei.name + ".mp4"
        vergeben.add(ziel.lower())
        clip = {"datei": datei, "ziel": ziel, "kennung": s2.kennung(datei)}
        try:
            clip["dauer"] = s2.lies_dauer(ffprobe, datei)
        except ClipFehler as e:
            fehler += 1
            print(f"{datei.name}: FEHLER - {e}")
            continue
        clip["vorgabe"] = {"modell": args.modell, "min": args.min, "max": args.max}
        clips.append(clip)
    namen = {(d.stem + ".mp4") for d in dateien} | {c["ziel"] for c in clips}
    if args.anzahl:
        clips = clips[:args.anzahl]

    speicherdatei = basis / SPEICHERDATEI
    speicher = lade_speicher(speicherdatei)
    stellen = speicher["stellen"]

    def gueltig(clip: dict) -> bool:
        return clip["vorgabe"].items() <= stellen.get(clip["kennung"], {}).items()

    lang = [c for c in clips if c["dauer"] > args.min + KAUM_KUERZER]
    offen = [c for c in lang if args.neu or not gueltig(c)]
    vorher = sum(c["dauer"] for c in clips)
    print(f"{len(clips)} Clips ({zeit(vorher)}), davon neu zu prüfen: {len(offen)}")
    if len(lang) < len(clips):
        print(f"{len(clips) - len(lang)} Clips sind schon kurz genug und bleiben ganz.")

    gemini = None
    if offen:
        schluessel = os.environ.get(s2.SCHLUESSEL_NAME, "").strip()
        if not schluessel:
            raise Abbruch(f"Die Umgebungsvariable {s2.SCHLUESSEL_NAME} ist nicht gesetzt.\n"
                          "Falls du sie gerade erst angelegt hast: Terminal schließen und "
                          "neu öffnen.")
        ein = sum(c["dauer"] * s2.BILDER_PRO_SEKUNDE * s2.TOKEN_PRO_BILD + 700 for c in offen)
        print(f"Modell: {args.modell}. Geschätzte Kosten: "
              f"{s2.kostentext(args.modell, ein, 700 * len(offen))}")
        if not args.ja:
            print("Verkleinerte Kopien der Clips (ohne Ton) werden an Google gesendet.")
            if input("Starten? [J/n]: ").strip().lower() not in ("", "j", "ja"):
                print("Nichts gesendet.")
                return 0
        print("\nSuche die besten Stellen ...", flush=True)
        gemini = Gemini(schluessel, args.modell)
        fehler += suche_stellen(gemini, ffmpeg, offen, args, speicher, speicherdatei)

    ausgang.mkdir(exist_ok=True)
    erstellt = speicher["erstellt"]
    raeume_auf(ausgang, erstellt, namen)
    print("\nSchneide ...", flush=True)
    fertig, neu = [], 0
    for nr, clip in enumerate(clips, 1):
        anfang = f"[{nr}/{len(clips)}] {clip['ziel']}"
        if clip not in lang:
            start, ende, grund = 0.0, clip["dauer"], "schon kurz genug"
        elif gueltig(clip):
            stelle = stellen[clip["kennung"]]
            start, ende = passe_an(stelle, clip["dauer"], args.min, args.max)
            grund = stelle["grund"]
            if clip["dauer"] - (ende - start) < KAUM_KUERZER and clip["dauer"] <= args.max:
                start, ende = 0.0, clip["dauer"]
        else:
            continue  # Suche fehlgeschlagen, oben schon gemeldet
        ganz = ende - start == clip["dauer"]
        ziel = ausgang / clip["ziel"]
        merkmal = {"kennung": clip["kennung"], "start": round(start, 3), "ende": round(ende, 3)}
        alt = erstellt.get(clip["ziel"])
        try:
            vorhanden = ziel.exists()
            if vorhanden and (alt is None or ziel.stat().st_size != alt["bytes"]):
                print(f"{anfang}: liegt schon als fremde oder veränderte Datei in {AUSGANG} "
                      "und bleibt unverändert.")
                continue
            if not (vorhanden and merkmal.items() <= alt.items()):
                if ganz and clip["datei"].suffix.lower() == ".mp4":
                    kopiere(clip["datei"], ziel)
                else:
                    schneide(ffmpeg, ffprobe, clip["datei"], ziel, start, ende)
                erstellt[clip["ziel"]] = {**merkmal, "bytes": ziel.stat().st_size}
                s2.speichere(speicherdatei, speicher)
                neu += 1
                print(f"{anfang}: " + ("bleibt ganz" if ganz else
                      f"{komma(start)} bis {komma(ende)} s von {komma(clip['dauer'])} s"),
                      flush=True)
        except (ClipFehler, OSError) as e:
            fehler += 1
            print(f"{anfang}: FEHLER - {e}", flush=True)
            continue
        fertig.append({**clip, "start": start, "ende": ende, "grund": grund})
    s2.speichere(speicherdatei, speicher)

    try:
        schreibe_tabelle(basis / TABELLE, fertig)
    except PermissionError:
        print(f"Hinweis: {TABELLE} ist noch in Excel offen und wurde nicht aktualisiert.")

    alt_laenge = sum(c["dauer"] for c in fertig)
    neu_laenge = sum(c["ende"] - c["start"] for c in fertig)
    print("\n" + "=" * 46)
    print("Zusammenfassung")
    print("=" * 46)
    print(f"Fertige Clips:        {len(fertig)} von {len(clips)} (neu erstellt: {neu})")
    print(f"Länge vorher:         {zeit(alt_laenge)} (h:mm:ss)")
    print(f"Länge nachher:        {zeit(neu_laenge)}")
    print(f"Fehler:               {fehler}")
    if gemini:
        print(f"Kosten dieses Laufs:  {gemini.kosten()}")
    if not args.anzahl and alt_laenge > 120 and neu_laenge < 0.95 * alt_laenge:
        # Soll der Film so lang werden wie die Auswahl, braucht es entsprechend mehr Clips
        print(f"\nHinweis: Für einen Film von rund {round(alt_laenge / 60)} Minuten nach dem "
              "Zuschnitt starte 02_select noch\neinmal mit der Ziellänge "
              f"{round(alt_laenge ** 2 / neu_laenge / 60)} und danach dieses Programm. "
              "Nur die neu\ndazugekommenen Clips kosten dann noch etwas.")
    if fehler:
        print("\nHinweis: Clips mit Fehler fehlen im Ergebnis. Ein neuer Start "
              "versucht nur diese noch einmal.")
    print(f"\nZuschnitte:  {ausgang}\nÜbersicht:   {basis / TABELLE}")
    return 1 if fehler else 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Schneidet die Clips in 'Szenen_Auswahl' auf ihre beste Stelle zu und legt "
                    "die Kopien in 'Szenen_Zuschnitt' ab.")
    parser.add_argument("quellordner", nargs="?", help='z. B. "E:\\Videoquelle"')
    parser.add_argument("--min", type=s2.zahl, default=STANDARD_MIN,
                        help="kürzeste Länge in Sekunden (Standard: 5)")
    parser.add_argument("--max", type=s2.zahl, default=STANDARD_MAX,
                        help="größte Länge in Sekunden (Standard: 10)")
    parser.add_argument("--anzahl", type=int, help="nur die ersten Clips bearbeiten, zum Testen")
    parser.add_argument("--modell", default=s2.STANDARDMODELL,
                        help=f"Standard: {s2.STANDARDMODELL}, günstiger: gemini-3.5-flash-lite")
    parser.add_argument("--neu", action="store_true",
                        help="gespeicherte Stellen ignorieren (kostet erneut)")
    parser.add_argument("--ja", action="store_true", help="ohne Rückfrage starten")
    args = parser.parse_args()
    if args.min > args.max:
        raise Abbruch("--min darf nicht größer als --max sein.")

    ffmpeg, ffprobe = s2.finde_programm("ffmpeg"), s2.finde_programm("ffprobe")
    if not ffmpeg or not ffprobe:
        raise Abbruch("ffmpeg oder ffprobe nicht gefunden.\n"
                      "So installierst du beide: Terminal öffnen und eingeben:\n"
                      "    winget install Gyan.FFmpeg\n"
                      "Danach dieses Programm in einem neuen Fenster starten.")

    eingabe = args.quellordner
    if not eingabe:
        if s2.STANDARDORDNER.is_dir():
            eingabe = (input(f"Quellordner [Enter = {s2.STANDARDORDNER}]: ").strip()
                       or str(s2.STANDARDORDNER))
        else:
            eingabe = input("Quellordner mit den Rohdaten: ")
        if args.anzahl is None:
            try:
                args.anzahl = int(input("Wie viele Clips? Zum Testen z. B. 5 "
                                        "[Enter = alle]: ").strip() or "0")
            except ValueError:
                raise Abbruch("Die Anzahl muss eine ganze Zahl sein.") from None
    if args.anzahl is not None and args.anzahl < 0:
        raise Abbruch("Die Anzahl darf nicht negativ sein.")
    # Windows übergibt bei "E:\Ordner\" ein überzähliges Anführungszeichen
    eingabe = eingabe.strip().strip('"').strip()
    if not eingabe or not Path(eingabe).is_dir():
        raise Abbruch(f"Ordner nicht gefunden: {eingabe or '(keine Eingabe)'}")
    basis = Path(eingabe).resolve()
    if basis.name.lower() in (EINGANG.lower(), s2.EINGANG.lower()):
        basis = basis.parent  # auch "E:\Videoquelle\Szenen_Auswahl" ist erlaubt
    return verarbeite(basis, args, ffmpeg, ffprobe)


if __name__ == "__main__":
    for ausgabe in (sys.stdout, sys.stderr):
        ausgabe.reconfigure(errors="replace")  # Sonderzeichen in Namen: kein Absturz
    try:
        code = main()
    except (Abbruch, OSError) as e:
        print(f"\nFEHLER: {e}")
        code = 2
    except (KeyboardInterrupt, EOFError):
        print("\nAbgebrochen. Gefundene Stellen und fertige Zuschnitte sind gespeichert.")
        code = 130
    sys.exit(code)
