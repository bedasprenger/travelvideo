#!/usr/bin/env python3
"""
stimmprobe.py - Erzeugt kurze Hörmuster für den Filmkommentar mit Gemini.

Derselbe Text wird von Männerstimmen auf Zürichdeutsch, Berndeutsch und Hochdeutsch
gesprochen. Gibt es in Googles Stimmenkatalog eine Männerstimme aus der Schweiz, kommt sie
dazu. Die WAV-Dateien landen im Ordner "Stimmproben".

Aufruf:
  python stimmprobe.py
  python stimmprobe.py --ordner "E:\\Stimmproben"

Voraussetzungen: "pip install google-genai" und der API-Schlüssel in der Umgebungsvariable
GEMINI_API_KEY_TRAVELVIDEO. 02_select.py muss im selben Ordner liegen.
"""

from __future__ import annotations

import argparse
import base64
import importlib.util
import io
import os
import re
import sys
import wave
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
MODELL = "gemini-3.8-flash-tts"
ORDNER = "Stimmproben"
STIL = "ruhiger, sachlicher Sprecher eines Reisedokumentarfilms, natürliches Tempo"
STIL_CH = STIL + ", @DIALEKT@, so wie Schweizer im Alltag reden"
STIL_ZH = STIL_CH.replace("@DIALEKT@", "Zürcher Dialekt")
STIL_BE = STIL_CH.replace("@DIALEKT@", "Berner Dialekt")

# Mundart steht bewusst auch so da: Die Stimme liest, was geschrieben ist.
HOCHDEUTSCH = ("Bis 2010 war der Taipei 101 das höchste Gebäude der Welt. Im Innern hängt eine "
               "660 Tonnen schwere Stahlkugel. Sie dämpft bei Sturm die Schwankungen des Turms.")
ZUERICH = ("Bis zwäituusigzäh isch de Taipei hundertäis s höchschte Gebäud vo de Wält gsi. "
           "Im Innere hanget e sächshundertsächzg Tonne schwääri Stahlchugle. "
           "Si dämpft bi Sturm s Schwanke vom Turm.")
BERN = ("Bis zwöituusigzäh isch dr Taipei hundertöis ds höchschte Geböid vo dr Wäut gsi. "
        "Im Innere hanget e sächshundertsächzg Tonne schwääri Stahuchugle. "
        "Si dämpft bi Sturm ds Schwanke vom Turm.")
PROBEN = [("Zuerichdeutsch_Stimme_A", ZUERICH, "Charon", STIL_ZH),
          ("Zuerichdeutsch_Stimme_B", ZUERICH, "Sadaltager", STIL_ZH),
          ("Berndeutsch_Stimme_A", BERN, "Charon", STIL_BE),
          ("Hochdeutsch_Stimme_A", HOCHDEUTSCH, "Charon", STIL)]


def neuer_client(schluessel: str):
    """Die Sprachmodelle gibt es nur unter v1beta; das SDK 3.x fragt von sich aus v1 (404)."""
    from google import genai
    from google.genai import types
    return genai.Client(api_key=schluessel, http_options=types.HttpOptions(
        api_version="v1beta", timeout=300_000,
        retry_options=types.HttpRetryOptions(attempts=5, initial_delay=2)))


def andere_modelle(client) -> list[str]:
    """Alle Sprachmodelle, die dieser Schlüssel sieht: neueste zuerst, Lite-Versionen danach."""
    namen = {(m.name or "").removeprefix("models/") for m in client.models.list()}
    def rang(name):
        version = re.search(r"(\d+)\.(\d+)", name)
        return ([-int(z) for z in version.groups()] if version else [0, 0]), "lite" in name, name
    return sorted((n for n in namen if "tts" in n and n != MODELL), key=rang)


def sprich(client, text: str, stimme: str, stil: str, modell: str = MODELL) -> bytes:
    """Lässt einen Text sprechen und liefert eine WAV-Datei (24 kHz, mono, 16 Bit)."""
    if modell.startswith("gemini-3.8"):
        eingabe = {"type": "text", "text": text,
                   "annotations": [{"type": "speech_metadata", "style": stil}]}
    else:  # ältere Modelle kennen die Stilangabe nur als Anweisung im Text
        eingabe = {"type": "text", "text": f"Sprich den folgenden Text. Stil: {stil}.\n\n{text}"}
    antwort = client.interactions.create(
        model=modell,
        input=[eingabe],
        response_format={"type": "audio"},
        generation_config={"speech_config": [{"voice": stimme}]},
        store=False,
    )
    ton = antwort.output_audio
    if not ton or not ton.data:
        raise s2.ClipFehler(f"keine Tonaufnahme von Gemini erhalten (Status: {antwort.status})")
    daten = base64.b64decode(ton.data)
    if daten[:4] != b"RIFF":  # rohe Abtastwerte ohne Kopf
        puffer = io.BytesIO()
        with wave.open(puffer, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(24000)
            w.writeframes(daten)
        daten = puffer.getvalue()
    return daten


def schweizer_stimme(client) -> str | None:
    """Eine Männerstimme, die Google selbst der Schweiz zuordnet; oft gibt es keine."""
    for filter in ({"language_code": ["gsw-CH", "gsw", "de-CH"]}, {"accent": ["Swiss German"]}):
        try:
            for v in client.voices.list(**filter, gender=["male"], page_size=50).voices or []:
                if v.id:
                    return v.id
        except Exception as e:  # nur eine Zugabe: ohne Katalog geht es mit den festen Stimmen weiter
            print(f"Hinweis: Stimmenkatalog nicht abrufbar ({' '.join(str(e).split())[:120]})")
            break
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Erzeugt Hörmuster für den Filmkommentar.")
    # Im portablen Paket liegt dieses Skript im Unterordner "programm"
    hier = Path(__file__).resolve().parent
    parser.add_argument("--ordner", type=Path, help="Ziel (Standard: Stimmproben neben dem Programm)",
                        default=(hier.parent if hier.name == "programm" else hier) / ORDNER)
    ordner = parser.parse_args().ordner

    schluessel = os.environ.get(s2.SCHLUESSEL_NAME, "").strip()
    if not schluessel:
        raise s2.Abbruch(f"Die Umgebungsvariable {s2.SCHLUESSEL_NAME} ist nicht gesetzt.\n"
                         "Falls du sie gerade erst angelegt hast: Fenster schließen und neu starten.")
    client = neuer_client(schluessel)
    schweizer = schweizer_stimme(client)
    print(f"Männerstimme aus der Schweiz im Katalog: {schweizer or 'keine'}")
    proben = PROBEN + ([("Zuerichdeutsch_Schweizer_Stimme", ZUERICH, schweizer, STIL_ZH)]
                       if schweizer else [])

    ordner.mkdir(parents=True, exist_ok=True)
    fehler = 0
    modell, weitere = MODELL, None
    for nr, (name, text, stimme, stil) in enumerate(proben, 1):
        try:
            while True:
                try:
                    daten = sprich(client, text, stimme, stil, modell)
                    break
                except Exception as e:
                    if getattr(e, "status_code", None) != 404:
                        raise
                    weitere = andere_modelle(client) if weitere is None else weitere
                    if not weitere:
                        raise
                    print(f"Hinweis: {modell} ist nicht verfügbar, nächster Versuch mit {weitere[0]}")
                    modell = weitere.pop(0)
            (ordner / f"{nr}_{name}.wav").write_bytes(daten)
            print(f"[{nr}/{len(proben)}] {nr}_{name}.wav", flush=True)
        except Exception as e:
            if isinstance(e, OSError):
                raise
            e = s2.deute_fehler(e)
            if isinstance(e, s2.Abbruch):
                raise e from None
            fehler += 1
            print(f"[{nr}/{len(proben)}] {name}: FEHLER - {e}", flush=True)
    print(f"\nFertig: {len(proben) - fehler} Hörmuster in {ordner} (Modell: {modell})")
    if os.name == "nt" and sys.stdin.isatty() and fehler < len(proben):
        os.startfile(ordner)
    return 1 if fehler else 0


if __name__ == "__main__":
    for ausgabe in (sys.stdout, sys.stderr):
        ausgabe.reconfigure(errors="replace")
    try:
        code = main()
    except (s2.Abbruch, OSError) as e:
        print(f"\nFEHLER: {e}")
        code = 2
    except KeyboardInterrupt:
        print("\nAbgebrochen.")
        code = 130
    sys.exit(code)
