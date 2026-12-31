#!/usr/bin/env python3
"""
01_split.py - Teilt Reisevideo-Clips verlustfrei für PowerDirector 365.

Alle .mp4- und .mov-Dateien direkt im Quellordner werden in den Unterordner
"Vorbereitet" übernommen. Die Originale werden nur gelesen, nie verändert.

  * Clip >  15,0 s: verlustfrei in der Mitte geteilt -> <name>_part1.mp4, <name>_part2.mp4
  * Clip <= 15,0 s: unverändert kopiert

Aufruf:
  python 01_split.py "E:\\Videoquelle"
  python 01_split.py "E:\\Videoquelle" --overwrite

Warum der Schnitt nicht immer auf die Millisekunde in der Mitte liegt:
Ohne Neukodierung (-c copy) kann ein Video nur an einem Keyframe beginnen.
Das Skript sucht deshalb den Keyframe, der der Mitte am nächsten liegt. So geht
kein Bild verloren, keines ist doppelt, und Teil 2 startet ohne Standbild.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

MAX_SEKUNDEN = 15.0
ENDUNGEN = {".mp4", ".mov"}
ZIELORDNER = "Vorbereitet"
STANDARDORDNER = Path(r"E:\Videoquelle")  # Vorschlag bei der Eingabe, falls vorhanden


class ClipFehler(Exception):
    """Ein einzelner Clip konnte nicht verarbeitet werden."""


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
        encoding="utf-8", errors="replace",
    )
    if ergebnis.returncode != 0:
        zeilen = ergebnis.stderr.strip().splitlines()
        raise ClipFehler(zeilen[-1] if zeilen else f"Fehlercode {ergebnis.returncode}")
    return ergebnis.stdout


def lies_dauer(ffprobe: str, datei: Path) -> float:
    """Exakte Dauer des Clips in Sekunden."""
    ausgabe = starte([ffprobe, "-v", "error", "-show_entries", "format=duration",
                      "-of", "default=noprint_wrappers=1:nokey=1", str(datei)])
    try:
        return float(ausgabe.strip())
    except ValueError:
        raise ClipFehler("Dauer konnte nicht gelesen werden") from None


def zaehle_bilder(ffprobe: str, datei: Path) -> int | None:
    """Anzahl der Bilder laut Datei-Index (schnell, liest nicht das ganze Video)."""
    ausgabe = starte([ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries",
                      "stream=nb_frames", "-of", "default=noprint_wrappers=1:nokey=1", str(datei)])
    wert = ausgabe.strip()
    return int(wert) if wert.isdigit() else None


def hat_doppelte_bilder(ffprobe: str, clip: Path, teile: list[Path]) -> bool:
    """True, wenn die Teile zusammen mehr Bilder haben als das Original."""
    try:
        original, *anzahl = [zaehle_bilder(ffprobe, d) for d in (clip, *teile)]
    except ClipFehler:
        return False
    return original is not None and None not in anzahl and sum(anzahl) > original


def finde_schnitt(ffprobe: str, datei: Path, dauer: float) -> tuple[float, float, float]:
    """
    Sucht den Keyframe, der der Clip-Mitte am nächsten liegt.

    Gelesen werden die echten Zeitstempel der Bilder. Es wird nie mit einer festen
    Bildrate gerechnet, daher ist das Ergebnis auch bei variabler Bildrate exakt.
    Rückgabe: (Keyframe-Zeit, Wert für -ss von Teil 2, Wert für -t von Teil 1).
    Die drei Werte unterscheiden sich nur bei Videos mit B-Frames.
    """
    daten = json.loads(starte([
        # noparse: nur Keyframes aus der Sync-Tabelle der Datei. Der Parser meldet bei
        # Drohnen-Clips (DJI) weitere, die -ss nicht anspringt -> doppelte Bilder.
        ffprobe, "-v", "error", "-fflags", "noparse", "-select_streams", "v:0",
        "-show_entries", "packet=pts_time,dts_time,flags:stream=has_b_frames:format=start_time",
        "-of", "json", str(datei)]))
    # -ss und -t zählen ab dem Dateianfang, der nicht immer bei 0 liegt
    beginn = float(daten.get("format", {}).get("start_time", 0) or 0)

    keyframes = []
    for paket in daten.get("packets", []):
        if "K" in paket.get("flags", "") and "pts_time" in paket:
            pts = float(paket["pts_time"]) - beginn
            dts = float(paket.get("dts_time", paket["pts_time"])) - beginn
            if 0.5 < pts < dauer - 0.5:  # Anfang und Ende sind keine Schnittpunkte
                keyframes.append((pts, min(pts, dts)))
    if not keyframes:
        raise ClipFehler("kein Keyframe zum verlustfreien Teilen gefunden")
    mitte, ende1 = min(keyframes, key=lambda k: abs(k[0] - dauer / 2))
    start2 = mitte
    if any(s.get("has_b_frames") for s in daten.get("streams", [])):
        # Bei B-Frames sucht ffmpeg intern 3/23 s vor dem -ss-Wert und würde sonst
        # einen Keyframe zu früh landen. Diesen Vorlauf hier ausgleichen.
        start2 += 3 / 23
    return mitte, start2, ende1


# --------------------------------------------------------------------------
# Dateien erzeugen
# --------------------------------------------------------------------------

def fertigstellen(temp: Path, ziel: Path, quelle: Path) -> None:
    """Übernimmt die Zeitstempel des Originals und benennt die fertige Datei um."""
    shutil.copystat(quelle, temp)
    os.replace(temp, ziel)


def schneide(ffmpeg: str, quelle: Path, ziel: Path, *,
             start: float | None = None, laenge: float | None = None) -> None:
    """Schreibt einen Teil des Clips ohne Neukodierung."""
    # Erst in eine Temp-Datei: Nach einem Abbruch bleibt keine halbe Datei liegen,
    # die beim nächsten Lauf als "bereits vorhanden" gelten würde.
    temp = ziel.with_name(ziel.stem + ".tmp.mp4")
    befehl = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
    if start is not None:
        befehl += ["-ss", f"{start:.6f}"]  # vor -i: springt direkt auf den Keyframe
    befehl += ["-i", str(quelle)]
    if laenge is not None:
        befehl += ["-t", f"{laenge:.6f}"]
    befehl += [
        "-map", "0:v:0", "-map", "0:a?",    # Bild und Ton, ohne Samsung-Datenspuren
        "-map_metadata", "0",               # Aufnahmedatum behalten
        "-c", "copy",                       # verlustfrei; VFR-Zeitstempel bleiben erhalten
        "-avoid_negative_ts", "make_zero",  # Bild und Ton gemeinsam auf 0 verschieben
        "-movflags", "+faststart",
        str(temp),
    ]
    # Bewusst kein -r und kein -vsync/-fps_mode: Das würde eine feste Bildrate
    # erzwingen und könnte Bild und Ton auseinanderlaufen lassen.
    try:
        starte(befehl)
        fertigstellen(temp, ziel, quelle)
    finally:
        temp.unlink(missing_ok=True)


def kopiere(quelle: Path, ziel: Path) -> None:
    """Kopiert einen kurzen Clip unverändert (Byte für Byte)."""
    temp = ziel.with_name(ziel.stem + ".tmp" + ziel.suffix)
    try:
        shutil.copyfile(quelle, temp)
        fertigstellen(temp, ziel, quelle)
    finally:
        temp.unlink(missing_ok=True)


# --------------------------------------------------------------------------
# Ablauf
# --------------------------------------------------------------------------

def zeit(sekunden: float) -> str:
    """Formatiert Sekunden als H:MM:SS."""
    s = round(sekunden)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def komma(wert: float) -> str:
    """Sekunden mit deutschem Dezimalkomma."""
    return f"{wert:.1f}".replace(".", ",")


def verarbeite(quellordner: Path, overwrite: bool, ffmpeg: str, ffprobe: str) -> int:
    """Bearbeitet alle Clips des Ordners. Rückgabe: Anzahl der Fehler."""
    clips = sorted((p for p in quellordner.iterdir()
                    if p.is_file() and p.suffix.lower() in ENDUNGEN),
                   key=lambda p: p.name.lower())
    if not clips:
        print(f"Keine .mp4- oder .mov-Dateien gefunden in: {quellordner}")
        return 0

    zielordner = quellordner / ZIELORDNER
    zielordner.mkdir(exist_ok=True)
    print(f"{len(clips)} Clips gefunden. Ziel: {zielordner}\n")

    geteilt = kopiert = uebersprungen = fehler = 0
    gesamt = 0.0
    vergeben: set[str] = set()  # Zielnamen dieses Laufs (gegen Kollisionen a.mp4 / a.mov)

    for nr, clip in enumerate(clips, 1):
        anfang = f"[{nr}/{len(clips)}] {clip.name}"
        try:
            dauer = lies_dauer(ffprobe, clip)
            teilen = dauer > MAX_SEKUNDEN
            if teilen:
                ziele = [zielordner / f"{clip.stem}_part{i}.mp4" for i in (1, 2)]
            else:
                ziele = [zielordner / clip.name]

            namen = {z.name.lower() for z in ziele}
            if namen & vergeben:
                raise ClipFehler("Zielname wird schon von einem anderen Clip benutzt")
            vergeben |= namen

            offen = [z for z in ziele if overwrite or not z.exists()]
            erneuern = teilen and not offen and hat_doppelte_bilder(ffprobe, clip, ziele)
            if erneuern:  # Teile aus der ersten Programmversion (siehe finde_schnitt)
                offen = ziele
            if not offen:
                uebersprungen += 1
                meldung = "bereits vorhanden, übersprungen"
            elif teilen:
                mitte, start2, ende1 = finde_schnitt(ffprobe, clip, dauer)
                if ziele[0] in offen:
                    schneide(ffmpeg, clip, ziele[0], laenge=ende1)
                if ziele[1] in offen:
                    schneide(ffmpeg, clip, ziele[1], start=start2)
                if hat_doppelte_bilder(ffprobe, clip, ziele):
                    raise ClipFehler("Teile enthalten doppelte Bilder, bitte prüfen")
                geteilt += 1
                wort = "neu geteilt (hatte doppelte Bilder)" if erneuern else "geteilt"
                meldung = (f"{komma(dauer)} s, {wort} in "
                           f"{komma(mitte)} s + {komma(dauer - mitte)} s")
            else:
                kopiere(clip, ziele[0])
                kopiert += 1
                meldung = f"{komma(dauer)} s, kopiert"
            gesamt += sum(lies_dauer(ffprobe, z) for z in ziele)
            print(f"{anfang}: {meldung}")
        except (ClipFehler, OSError) as e:
            fehler += 1
            print(f"{anfang}: FEHLER - {e}")

    print("\n" + "=" * 46)
    print("Zusammenfassung")
    print("=" * 46)
    print(f"Gescannte Clips:          {len(clips)}")
    print(f"Geteilte Clips:           {geteilt}")
    print(f"Unverändert kopiert:      {kopiert}")
    print(f"Übersprungen (vorhanden): {uebersprungen}")
    print(f"Fehler:                   {fehler}")
    print(f"Gesamtdauer vorbereitet:  {zeit(gesamt)} (h:mm:ss)")
    return fehler


def frage_ordner() -> str:
    """Fragt den Quellordner im Terminal ab."""
    if STANDARDORDNER.is_dir():
        return input(f"Quellordner [Enter = {STANDARDORDNER}]: ").strip() or str(STANDARDORDNER)
    return input("Quellordner mit den Rohdaten: ").strip()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Teilt Clips über 15 Sekunden verlustfrei und kopiert kürzere "
                    "in den Unterordner 'Vorbereitet'.")
    parser.add_argument("quellordner", nargs="?", help='z. B. "E:\\Videoquelle"')
    parser.add_argument("--overwrite", action="store_true",
                        help="vorhandene Dateien in 'Vorbereitet' neu erstellen")
    args = parser.parse_args()

    ffmpeg, ffprobe = finde_programm("ffmpeg"), finde_programm("ffprobe")
    if not ffmpeg or not ffprobe:
        fehlend = " und ".join(n for n, p in (("ffmpeg", ffmpeg), ("ffprobe", ffprobe)) if not p)
        print(f"FEHLER: Nicht gefunden: {fehlend} (weder im Windows-PATH noch neben "
              "diesem Programm).\n"
              "So installierst du beide: Terminal öffnen und eingeben:\n"
              "    winget install Gyan.FFmpeg\n"
              "Danach dieses Programm in einem neuen Fenster starten.")
        return 2

    eingabe = args.quellordner or frage_ordner()
    # Windows übergibt bei "E:\Ordner\" ein überzähliges Anführungszeichen
    eingabe = eingabe.strip().strip('"').strip()
    if not eingabe or not Path(eingabe).is_dir():
        print(f"FEHLER: Ordner nicht gefunden: {eingabe or '(keine Eingabe)'}")
        return 2
    return 1 if verarbeite(Path(eingabe), args.overwrite, ffmpeg, ffprobe) else 0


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
    except (KeyboardInterrupt, EOFError):
        print("\nAbgebrochen.")
        code = 130
    try:
        fenster_offen_halten()
    except (KeyboardInterrupt, EOFError):
        pass
    sys.exit(code)
