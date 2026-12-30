"""
Prüft 01_split.py (oder die fertige exe) mit künstlichen VFR-Clips.

  python tests/test_split.py                      -> testet das Skript
  python tests/test_split.py dist/01_split.exe    -> testet die exe (oder eine .cmd)
"""
import json
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

SKRIPT = Path(__file__).resolve().parents[1] / "scripts" / "01_split.py"
PROGRAMM = [str(Path(sys.argv[1]).resolve())] if len(sys.argv) > 1 else [sys.executable, str(SKRIPT)]


def erzeuge(datei, dauer, bframes=0):
    """HEVC-Clip mit unregelmäßigen Bildabständen, Ton, Drehung und Aufnahmedatum."""
    roh = datei.with_name("roh.tmp")
    subprocess.run([
        "ffmpeg", "-v", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc2=s=320x180:r=60:d={dauer}",
        "-f", "lavfi", "-i", f"sine=440:r=48000:d={dauer}",
        "-vf", "select='not(eq(mod(n*7,11),3))*not(between(n,700,712))',settb=1/90000",
        "-fps_mode", "vfr", "-enc_time_base", "1/90000", "-c:v", "libx265", "-preset", "ultrafast",
        "-x265-params", f"keyint=55:min-keyint=55:scenecut=0:open-gop=0:bframes={bframes}:log-level=none",
        "-tag:v", "hvc1", "-c:a", "aac", "-metadata", "creation_time=2026-07-01T10:00:00Z",
        "-f", "mp4", str(roh)], check=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-display_rotation", "90", "-i", str(roh),
                    "-map_metadata", "0", "-c", "copy", str(datei)], check=True)
    roh.unlink()


def erzeuge_drohne(datei, dauer):
    """H.264-Clip wie von einer DJI-Drohne: jede Sekunde ein Keyframe im Videostrom,
    aber nur jeder vierte steht in der Sync-Tabelle (stss) der MP4."""
    subprocess.run([
        "ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s=320x180:r=30:d={dauer}",
        "-f", "lavfi", "-i", f"sine=440:r=48000:d={dauer}", "-c:v", "libx264", "-preset", "ultrafast",
        "-g", "30", "-keyint_min", "30", "-sc_threshold", "0", "-c:a", "aac", str(datei)], check=True)
    daten = bytearray(datei.read_bytes())
    pos = daten.index(b"stss") + 8  # hinter Name und Version/Flags
    anzahl = struct.unpack_from(">I", daten, pos)[0]
    behalten = struct.unpack_from(f">{anzahl}I", daten, pos + 4)[::4]
    struct.pack_into(f">I{len(behalten)}I", daten, pos, len(behalten), *behalten)
    datei.write_bytes(daten)


def info(datei):
    return json.loads(subprocess.run(
        ["ffprobe", "-v", "error", "-show_packets", "-show_data_hash", "md5", "-show_streams",
         "-show_format", "-of", "json", str(datei)], capture_output=True, check=True).stdout)


def pakete(i, art):
    return [(p["data_hash"], float(p["pts_time"])) for p in i["packets"] if p["codec_type"] == art]


def pruefe_teile(original, teil1, teil2, handy=True):
    o, a, b = info(original), info(teil1), info(teil2)
    # Bild: kein Paket fehlt, keines doppelt, gleiche Reihenfolge
    ov = pakete(o, "video")
    assert [h for h, _ in ov] == [h for h, _ in pakete(a, "video") + pakete(b, "video")]
    otimes = {art: dict(pakete(o, art)) for art in ("video", "audio")}
    hashes = [h for art in ("video", "audio") for h, _ in pakete(o, art)]
    assert set(otimes["audio"]) == {h for h, _ in pakete(a, "audio") + pakete(b, "audio")}
    for teil in (a, b):
        # Jedes Paket ist um denselben Betrag verschoben: VFR-Abstände und Ton-Sync exakt
        # (inhaltsgleiche Pakete, z. B. Stille, sind nicht zuzuordnen und bleiben außen vor)
        diffs = [t - otimes[art][h] for art in ("video", "audio") for h, t in pakete(teil, art)
                 if hashes.count(h) == 1]
        assert max(diffs) - min(diffs) < 0.001, f"Versatz {max(diffs) - min(diffs)}"
        if not handy:
            continue
        v = next(s for s in teil["streams"] if s["codec_type"] == "video")
        assert v["codec_tag_string"] == "hvc1"
        assert any(abs(d.get("rotation", 0)) == 90 for d in v["side_data_list"])
        assert teil["format"]["tags"]["creation_time"].startswith("2026-07-01T10:00:00")


def starte(*args, code=0):
    r = subprocess.run([*PROGRAMM, *map(str, args)], capture_output=True, stdin=subprocess.DEVNULL)
    text = (r.stdout + r.stderr).decode("utf-8", "replace")
    print(text)
    assert r.returncode == code, f"Rückgabewert {r.returncode}"
    return text


with tempfile.TemporaryDirectory() as tmp:
    ordner = Path(tmp) / "Urlaub Zürich"
    ordner.mkdir()
    lang, bfr = ordner / "20260701_100000.mp4", ordner / "20260701_100100.mp4"
    kurz, defekt = ordner / "20260701_100200.MP4", ordner / "20260701_100300.mov"
    erzeuge(lang, 29.3)
    erzeuge(bfr, 20.7, bframes=3)
    erzeuge(kurz, 8)
    drohne = ordner / "DJI_0025.MP4"
    erzeuge_drohne(drohne, 23)
    (ordner / "20260701_100400.jpg").write_bytes(b"foto")
    vorher = {p.name: p.read_bytes() for p in ordner.iterdir()}
    ziel = ordner / "Vorbereitet"

    starte(ordner)
    assert sorted(p.name for p in ziel.iterdir()) == [
        "20260701_100000_part1.mp4", "20260701_100000_part2.mp4",
        "20260701_100100_part1.mp4", "20260701_100100_part2.mp4", "20260701_100200.MP4",
        "DJI_0025_part1.mp4", "DJI_0025_part2.mp4"]
    for clip in (lang, bfr):
        pruefe_teile(clip, *(ziel / f"{clip.stem}_part{i}.mp4" for i in (1, 2)))
    drohnenteile = [ziel / f"DJI_0025_part{i}.mp4" for i in (1, 2)]
    pruefe_teile(drohne, *drohnenteile, handy=False)
    assert (ziel / kurz.name).read_bytes() == kurz.read_bytes()
    assert vorher == {p.name: p.read_bytes() for p in ordner.iterdir() if p.is_file()}

    # Zweiter Lauf überspringt alles, --overwrite ersetzt, defekte Datei wird gemeldet
    marke = ziel / kurz.name
    marke.write_bytes(lang.read_bytes())
    # Teil 2 mit doppelten Bildern, wie ihn die erste Version erzeugt hat
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "8", "-i", str(drohne),
                    "-c", "copy", str(drohnenteile[1])], check=True)
    text = starte(ordner)
    assert "neu geteilt" in text
    assert marke.read_bytes() == lang.read_bytes()
    pruefe_teile(drohne, *drohnenteile, handy=False)
    assert "neu geteilt" not in starte(ordner)
    starte(ordner, "--overwrite")
    assert marke.read_bytes() == kurz.read_bytes()
    defekt.write_bytes(b"kaputt")
    assert "FEHLER" in starte(ordner, code=1)
    starte(ordner / "gibtsnicht", code=2)

print("Alle Prüfungen bestanden.")
