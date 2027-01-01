#!/usr/bin/env python3
"""
08_selfies.py - Sucht die besten Selfies und Porträts heraus und kopiert sie in einen Ordner.

Geprüft werden alle JPG-Fotos im Quellordner und die Clips, in denen 02_select.py eine einzelne
Person im Vordergrund erkannt hat. Gemini sieht davon kleine Standbilder. Die besten landen als
Kopie in "Selfies"; zu jedem Clip kommt das beste Standbild in voller Auflösung dazu. Der Film
selbst bleibt unverändert.

Aufruf:
  python 08_selfies.py "E:\\Videoquelle" --ziel "E:\\Videoquelle\\Film" --anzahl 10

Noten werden gespeichert, ein zweiter Lauf kostet nichts. Voraussetzungen wie bei 04_route.py;
04_route.py und 02_select.py müssen im selben Ordner liegen.
"""

from __future__ import annotations

import argparse
import base64
import importlib.util
import os
import shutil
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def lade_route():
    """04_route.py liefert EXIF-Daten; der Name beginnt mit einer Ziffer."""
    pfad = Path(__file__).resolve().with_name("04_route.py")
    spec = importlib.util.spec_from_file_location("route", pfad)
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    return modul


r4 = lade_route()
s2 = r4.s2
Abbruch, ClipFehler = s2.Abbruch, s2.ClipFehler

ORDNER = "Selfies"
SPEICHERDATEI = "Selfies_Bewertung.json"
KOPIENLISTE = "Selfies_Kopien.json"
STELLEN = (0.2, 0.5, 0.8)   # an diesen Stellen eines Clips entsteht ein Standbild
MAX_FOTOS = 600             # bei mehr Fotos eine gleichmässige Stichprobe
MAX_CLIPS = 60
BILDER_PRO_ANFRAGE = 30
MINDESTNOTE = 6
ABSTAND = 180               # Sekunden; aus derselben Situation kommt nur das beste Bild

AUFTRAG = """Auf diesen Standbildern einer Reise suche ich gelungene Selfies und Porträts der
Reisenden. Beurteile jedes Bild unter seiner Nummer.
- art: "Selfie", wenn sich jemand erkennbar selbst aufnimmt (Arm zur Kamera, Selfiestange, Blick
  aus nächster Nähe in die Kamera), auch zu mehreren. "Porträt", wenn eine oder zwei Personen
  gross im Bild für die Kamera posieren oder in sie schauen. Sonst "nichts": Passanten,
  Statuen, Gruppen in der Ferne, Rückenansichten, Landschaften.
- note: 1 bis 10 für Schärfe des Gesichts, offene Augen, Ausdruck, Licht und Bildaufbau.
  6 heisst gelungen, 4 heisst unscharf, zu dunkel oder ungünstiger Moment."""

ARTEN = ["Selfie", "Porträt", "nichts"]
SCHEMA = {"type": "object", "properties": {"bilder": {"type": "array", "items": {
    "type": "object", "properties": {"nr": {"type": "integer"},
                                     "art": {"type": "string", "enum": ARTEN},
                                     "note": {"type": "integer", "minimum": 1, "maximum": 10}},
    "required": ["nr", "art", "note"]}}}, "required": ["bilder"]}


def standbild(ffmpeg: str, quelle: Path, stelle: float | None, ziel: Path, *, klein: bool) -> bool:
    # Bei Fotos darf kein -ss stehen: ffmpeg liefert sonst gar kein Bild
    ab = [] if stelle is None else ["-ss", f"{stelle:.3f}"]
    form = (["-vf", "scale='min(768,iw)':'min(768,ih)':force_original_aspect_ratio=decrease"
                    ":force_divisible_by=2", "-q:v", "5", "-map_metadata", "-1"]
            if klein else ["-q:v", "2"])
    try:
        s2.starte([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *ab, "-i", str(quelle),
                   "-map", "0:v:0", "-frames:v", "1", *form, str(ziel)])
        return ziel.exists()
    except ClipFehler:
        return False


def finde_kandidaten(basis: Path, ffprobe: str) -> list[dict]:
    """Je Bild ein Eintrag: Fotos einmal, Clips an drei Stellen."""
    fotos = sorted(p for p in basis.iterdir() if p.is_file() and p.suffix.lower() in r4.FOTOS)
    if len(fotos) > MAX_FOTOS:
        print(f"{len(fotos)} Fotos gefunden, geprüft wird eine Stichprobe von {MAX_FOTOS}.")
        fotos = [fotos[i * len(fotos) // MAX_FOTOS] for i in range(MAX_FOTOS)]
    bilder = []
    for p in fotos:
        # Ortszeit laut Kamera genügt hier; sie ordnet nur und trennt Situationen
        zeit = s2.aufnahmezeit(p)
        bilder.append({"datei": p, "stelle": None, "zeit": zeit, "kennung": s2.kennung(p)})

    bewertungen = s2.lade_speicher(basis / s2.SPEICHERDATEI)["bewertungen"]
    eingang = basis / s2.EINGANG
    clips = []
    for p in eingang.iterdir() if eingang.is_dir() else []:
        if p.suffix.lower() in s2.ENDUNGEN and ".tmp." not in p.name:
            b = bewertungen.get(s2.kennung(p), {})
            if b.get("portraet") and b.get("brauchbar"):
                clips.append((s2.gesamtnote(b), p))
    for _, p in sorted(clips, key=lambda c: (-c[0], c[1].name))[:MAX_CLIPS]:
        try:
            dauer = s2.lies_dauer(ffprobe, p)
        except ClipFehler:
            continue
        for anteil in STELLEN:
            bilder.append({"datei": p, "stelle": dauer * anteil, "zeit": s2.aufnahmezeit(p),
                           "kennung": f"{s2.kennung(p)}@{anteil}"})
    return bilder


def beurteile(gemini, ffmpeg: str, offen: list[dict], noten: dict, modell: str, sichere) -> None:
    gruppen = [offen[i:i + BILDER_PRO_ANFRAGE] for i in range(0, len(offen), BILDER_PRO_ANFRAGE)]
    with tempfile.TemporaryDirectory(prefix="travelvideo_") as tmp, ThreadPoolExecutor(4) as pool:
        def verkleinere(nr_bild):
            nr, b = nr_bild
            ziel = Path(tmp) / f"{nr}.jpg"
            if not standbild(ffmpeg, b["datei"], b["stelle"], ziel, klein=True):
                return None
            daten = ziel.read_bytes()
            ziel.unlink()
            return base64.b64encode(daten).decode()

        for lauf, gruppe in enumerate(gruppen, 1):
            inhalt = [{"type": "text", "text": AUFTRAG}]
            for nr, daten in enumerate(pool.map(verkleinere, enumerate(gruppe)), 1):
                if daten:
                    inhalt += [{"type": "text", "text": f"Bild {nr}:"},
                               {"type": "image", "mime_type": "image/jpeg", "resolution": "low",
                                "data": daten}]
            if len(inhalt) > 1:
                antwort = gemini.frage(inhalt, SCHEMA, "low")
                try:
                    for b in antwort["bilder"]:
                        if 1 <= int(b["nr"]) <= len(gruppe) and b["art"] in ARTEN:
                            noten[gruppe[int(b["nr"]) - 1]["kennung"]] = {
                                "modell": modell, "art": b["art"], "note": int(b["note"])}
                except (KeyError, TypeError, ValueError):
                    raise ClipFehler("unvollständige Antwort von Gemini") from None
            for b in gruppe:  # unlesbare und ausgelassene Bilder nicht jedes Mal neu prüfen
                if noten.get(b["kennung"], {}).get("modell") != modell:
                    noten[b["kennung"]] = {"modell": modell, "art": "nichts", "note": 1}
            sichere()
            print(f"[{lauf}/{len(gruppen)}] {gruppe[0]['datei'].name}", flush=True)


def waehle(bilder: list[dict], noten: dict, anzahl: int) -> list[dict]:
    """Echte Selfies zuerst, dann Porträts; aus jeder Situation nur das beste Bild."""
    gut = []
    for b in bilder:
        n = noten.get(b["kennung"])
        if n and n["art"] != "nichts" and n["note"] >= MINDESTNOTE:
            gut.append({**b, **n})
    gut.sort(key=lambda b: (b["art"] != "Selfie", -b["note"], b["zeit"], b["datei"].name))
    wahl = []
    for b in gut:
        if len(wahl) < anzahl and all(abs((b["zeit"] - w["zeit"]).total_seconds()) > ABSTAND
                                      for w in wahl):
            wahl.append(b)
    return sorted(wahl, key=lambda b: b["zeit"])


def lege_ab(ffmpeg: str, wahl: list[dict], ziel: Path) -> None:
    """Kopiert die Auswahl und entfernt eigene, unveränderte Kopien eines früheren Laufs."""
    ordner, liste = ziel / ORDNER, ziel / KOPIENLISTE
    alt = s2.lade_speicher(liste).get("selfies", {})
    eigene = dict(alt)
    ordner.mkdir(parents=True, exist_ok=True)
    namen = set()
    for b in wahl:
        name = s2.zielname(b["datei"])
        auftraege = [(name, None)]
        if b["stelle"] is not None:
            auftraege.append((f"{Path(name).stem}_Bild.jpg", b["stelle"]))
        for zielname, stelle in auftraege:
            namen.add(zielname)
            datei = ordner / zielname
            if datei.exists():
                continue
            temp = datei.with_name(datei.stem + ".tmp" + datei.suffix)
            try:
                if stelle is None:
                    shutil.copyfile(b["datei"], temp)
                    shutil.copystat(b["datei"], temp)
                elif not standbild(ffmpeg, b["datei"], stelle, temp, klein=False):
                    print(f"Hinweis: kein Standbild aus {b['datei'].name}")
                    continue
                os.replace(temp, datei)
            finally:
                temp.unlink(missing_ok=True)
            eigene[zielname] = datei.stat().st_size
            s2.speichere(liste, {"selfies": eigene})
    for name in set(alt) - namen:
        datei = ordner / name
        if datei.is_file() and datei.stat().st_size == alt[name]:
            datei.unlink()
        del eigene[name]
    s2.speichere(liste, {"selfies": eigene})


def verarbeite(basis: Path, ziel: Path, args, ffmpeg: str, ffprobe: str) -> int:
    bilder = finde_kandidaten(basis, ffprobe)
    speicherdatei = basis / SPEICHERDATEI
    speicher = {"noten": {}} | s2.lade_speicher(speicherdatei)
    speicher = {"noten": speicher["noten"]}
    noten = speicher["noten"]
    offen = [b for b in bilder if noten.get(b["kennung"], {}).get("modell") != args.modell]
    print(f"{len(bilder)} Bilder aus Fotos und Porträtclips, davon neu zu prüfen: {len(offen)}")
    gemini = None
    if offen:
        schluessel = os.environ.get(s2.SCHLUESSEL_NAME, "").strip()
        if not schluessel:
            raise Abbruch(f"Die Umgebungsvariable {s2.SCHLUESSEL_NAME} ist nicht gesetzt.")
        gemini = s2.Gemini(schluessel, args.modell)
        try:
            beurteile(gemini, ffmpeg, offen, noten, args.modell,
                      lambda: s2.speichere(speicherdatei, speicher))
        except OSError:
            raise
        except Exception as e:
            raise Abbruch(f"Die Selfies konnten nicht geprüft werden: {s2.deute_fehler(e)}") from None
    wahl = waehle(bilder, noten, args.anzahl)
    lege_ab(ffmpeg, wahl, ziel)
    selfies = sum(b["art"] == "Selfie" for b in wahl)
    if wahl:
        print(f"\n{len(wahl)} Aufnahmen in {ziel / ORDNER}: {selfies} Selfies, "
              f"{len(wahl) - selfies} Porträts")
    else:
        print("\nKeine gelungenen Selfies oder Porträts gefunden.")
    if gemini:
        print(f"Kosten dieses Laufs: {gemini.kosten()}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Legt die besten Selfies in einen eigenen Ordner.")
    parser.add_argument("quellordner")
    parser.add_argument("--ziel", help='hier entsteht "Selfies" (Standard: der Quellordner)')
    parser.add_argument("--anzahl", type=int, default=10, help="höchstens so viele (Standard: 10)")
    parser.add_argument("--modell", default=s2.STANDARDMODELL)
    args = parser.parse_args()
    ffmpeg, ffprobe = s2.finde_programm("ffmpeg"), s2.finde_programm("ffprobe")
    if not ffmpeg or not ffprobe:
        raise Abbruch("ffmpeg oder ffprobe nicht gefunden.\n"
                      "Im Terminal eingeben: winget install Gyan.FFmpeg")
    basis = Path(args.quellordner)
    if not basis.is_dir():
        raise Abbruch(f"Ordner nicht gefunden: {basis}")
    return verarbeite(basis.resolve(), Path(args.ziel or basis).resolve(), args, ffmpeg, ffprobe)


if __name__ == "__main__":
    for ausgabe in (sys.stdout, sys.stderr):
        ausgabe.reconfigure(errors="replace")  # Sonderzeichen in Namen: kein Absturz
    try:
        code = main()
    except (Abbruch, ClipFehler, OSError) as e:
        print(f"\nFEHLER: {e}")
        code = 2
    except KeyboardInterrupt:
        print("\nAbgebrochen.")
        code = 130
    sys.exit(code)
