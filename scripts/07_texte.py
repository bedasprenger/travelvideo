#!/usr/bin/env python3
"""
07_texte.py - Schreibt Kommentartext, Titel und Suno-Prompt zum fertig zugeschnittenen Film.

Liest im Filmordner "Szenen_Zuschnitt" und Route.json und schreibt dort:
  * Kommentar.txt               gesprochener Text mit Zeiten (Eingabe für 05_kommentar.py)
  * Kommentar_Hochdeutsch.txt   derselbe Text auf Hochdeutsch, zum Nachlesen
  * Titelspur/Titel.txt         Haupttitel, Orte und Schluss (Eingabe für 06_titel.py)
  * Suno_Prompt.txt             ein Prompt für alle Musikstücke

  1. Gemini sammelt mit Google-Suche belegte Fakten zu den Orten im Film.
  2. Daraus entsteht der Kommentar. Eine zweite Anfrage prüft jeden Satz gegen die Fakten;
     was nicht belegt ist, fällt weg.
  3. Wohin ein Satz kommt und ob er Platz hat, rechnet das Programm selbst.

Von Hand geänderte Texte bleiben erhalten, solange Clips und Angaben gleich bleiben.

Aufruf:
  python 07_texte.py "E:\\Videoquelle\\Film" --quelle "E:\\Videoquelle" --sprache zh

Voraussetzungen wie bei 05_kommentar.py und 06_titel.py; beide müssen im selben Ordner liegen.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path


def lade_titel():
    """06_titel.py liefert Clips, Stationen und Titelvorschlag; der Name beginnt mit einer Ziffer."""
    pfad = Path(__file__).resolve().with_name("06_titel.py")
    spec = importlib.util.spec_from_file_location("titel", pfad)
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    return modul


k6 = lade_titel()
k5, s2 = k6.k5, k6.s2
Abbruch, ClipFehler = s2.Abbruch, s2.ClipFehler

SPEICHERDATEI = "Texte_Speicher.json"
HOCHDEUTSCH = "Kommentar_Hochdeutsch.txt"
SUNO = "Suno_Prompt.txt"

ZEICHEN_PRO_SEKUNDE = 12.5  # etwas langsamer als gemessen (13,5), damit Luft bleibt
ANTEIL = 0.45               # höchstens so viel der Filmzeit wird gesprochen
TITELZEIT = 5.6             # so lange bleibt es am Anfang eines Ortes still, für den Ortsnamen
SATZPAUSE = 1.5
ORTE_PRO_ANFRAGE = 6
MUSIKSTUECK = 240           # so viele Sekunden sollte ein Musikstück etwa dauern

AUFTRAG_FAKTEN = """Recherchiere mit der Google-Suche Fakten für den Sprecher eines
Reisefilms. Unten stehen Orte und was die Clips dort zeigen.

Nenne zu jedem Ort 3 bis 6 kurze, belegte Fakten, die ein Zuschauer nicht selbst sehen kann:
Geschichte, Zahlen, Bedeutung, Hintergründe. Nur was du in der Suche bestätigt gefunden hast. Bei
Widersprüchen zwischen Quellen lass den Punkt weg. Keine Öffnungszeiten, Preise, Werbung und
Reisetipps. Passt eine Angabe nur zu einem Teil des Gezeigten, schreib dazu, wozu.
Antworte als einfache Liste: der Ort als Zeile, darunter die Fakten mit "-".

"""

AUFTRAG_KOMMENTAR = """Du schreibst den gesprochenen Kommentar eines Reisefilms auf
Hochdeutsch in Schweizer Rechtschreibung (ss statt ß), dazu Titel und Musikbeschreibung.

Regeln für den Kommentar, sie sind dem Auftraggeber sehr wichtig:
- Rein informativ, knapp und sachlich. Kurze Sätze, die man beim Hören sofort versteht.
- Nichts beschreiben, was der Zuschauer selbst sieht. Kein "hier sehen wir", kein "wir besuchen".
- Keine Wiederholung und keine Redundanz, keine Schwärmerei, keine Floskeln, nicht geschwätzig.
- Inhaltliche Angaben nur aus den FAKTEN unten, unverändert und ohne Zuspitzung.
- Lieber schweigen als Füllstoff. Nicht jeder Ort braucht einen Kommentar.
- Orte, die als unsicher markiert sind, nie nennen und nichts über sie behaupten.
- Der allererste Beitrag gehört zu Clip 1 und fasst die Reise in einem Satz zusammen: wann und
  welche Strecke, höchstens 130 Zeichen. Nur sichere Orte oder Länder nennen.

Aufbau: Unten steht der Film als Folge von Stationen mit ihren Clips. Jeder Beitrag besteht aus
einem bis drei Sätzen und der Nummer des Clips, bei dem er beginnen soll. Ein Beitrag muss zu dem
passen, was ab diesem Clip zu sehen ist. Die Texte einer Station dürfen zusammen höchstens so
viele Zeichen haben wie angegeben; steht dort 0, schreib nichts. Höchstens 200 Zeichen je Beitrag.

- titel: Haupttitel des Films, höchstens 32 Zeichen, schlicht, z. B. "Von Peking nach Singapur"
- untertitel: Monat und Jahr der Reise, z. B. "Oktober 2019"
- suno: Ein englischer Prompt für Suno, höchstens 800 Zeichen. Er gilt für alle Musikstücke des
  Films: Stil, Instrumente, Tempo und Stimmung, passend zu den bereisten Regionen und zum ganzen
  Bogen der Reise. Instrumental, no vocals, zurückhaltend genug für einen Sprecher darüber. Keine
  Namen von Künstlern oder Stücken.
"""

AUFTRAG_PRUEFUNG = """Prüfe jeden Satz eines Filmkommentars streng gegen die FAKTEN.
in_ordnung ist nur true, wenn jede Angabe (Zahl, Jahr, Name, Ursache, Superlativ) durch die Fakten
oder durch Reisedaten und Route gedeckt ist und der Beitrag zum Ort der Station passt. Ist nur
eine Einzelheit falsch oder nicht belegt, gib unter text eine berichtigte, nicht längere Fassung
und setze in_ordnung auf true. Sonst gib text unverändert zurück. Lösche auch (in_ordnung false),
was nur wiederholt, was ein früherer Beitrag schon sagt.

"""

AUFTRAG_MUNDART = """Übertrage den Kommentar eines Reisefilms ins Zürichdeutsche, so wie
Zürcher im Alltag reden, sachlich und natürlich. Eine Sprachausgabe liest genau, was dasteht:
- Schreibe phonetisch in üblicher Dieth-naher Schreibweise, z. B. "Di Verboteni Stadt: nünhundert-
  achtzg Geböid uf zwäiesibezg Hektare. Da händ vierezwänzg Chäiser residiert."
- Alle Zahlen und Jahreszahlen als Wörter, z. B. 1924 = "nünzähhundertvierezwänzg".
- Mundartgrammatik: Perfekt statt Präteritum, "wo" als Relativpronomen, kein Genitiv.
- Eigennamen bleiben, wie sie sind. Inhalt genau gleich, nichts dazu, nichts weg, nicht länger.

"""

BEITRAG = {"type": "object", "properties": {
    "clip": {"type": "integer"}, "text": {"type": "string"}}, "required": ["clip", "text"]}
SCHEMA_KOMMENTAR = {"type": "object", "properties": {
    "beitraege": {"type": "array", "items": BEITRAG}, "titel": {"type": "string"},
    "untertitel": {"type": "string"}, "suno": {"type": "string"}},
    "required": ["beitraege", "titel", "untertitel", "suno"]}
SCHEMA_PRUEFUNG = {"type": "object", "properties": {"beitraege": {"type": "array", "items": {
    "type": "object", "properties": {"nr": {"type": "integer"}, "in_ordnung": {"type": "boolean"},
                                     "text": {"type": "string"}},
    "required": ["nr", "in_ordnung", "text"]}}}, "required": ["beitraege"]}
SCHEMA_MUNDART = {"type": "object", "properties": {"beitraege": {"type": "array", "items": {
    "type": "object", "properties": {"nr": {"type": "integer"}, "text": {"type": "string"}},
    "required": ["nr", "text"]}}}, "required": ["beitraege"]}


class Gemini(s2.Gemini):
    def recherchiere(self, text: str) -> str:
        """Freie Textanfrage mit Google-Suche. Suche und JSON-Antwort vertragen sich nicht immer."""
        antwort = self.client.interactions.create(
            model=self.modell, input=[{"type": "text", "text": text}],
            tools=[{"type": "google_search"}], generation_config={"thinking_level": "low"},
            store=False)
        self.zaehle(antwort.usage)
        if not (antwort.output_text or "").strip():
            raise ClipFehler(f"keine Antwort auf die Recherche (Status: {antwort.status})")
        return antwort.output_text.strip()


def pruefsumme(*teile) -> str:
    return hashlib.sha256(json.dumps(teile, ensure_ascii=False).encode()).hexdigest()


def saubere_zeile(text) -> str:
    """Einzeilig und ohne das Trennzeichen der Textdateien."""
    return " ".join(str(text).replace("|", " ").split())


# --------------------------------------------------------------------------
# Film und Stationen
# --------------------------------------------------------------------------

def lies_motive(quelle: Path) -> dict[str, str]:
    """Dateistamm des vorbereiteten Clips -> Motiv aus 02_select.py."""
    bewertungen = s2.lade_speicher(quelle / s2.SPEICHERDATEI)["bewertungen"]
    motive = {Path(k.split("|")[0]).stem.lower(): saubere_zeile(b.get("motiv", ""))
              for k, b in bewertungen.items()}
    motive |= {f"{k}_selfie": m for k, m in motive.items()}
    try:  # Fotos heissen im Film wie die Aufnahme, mit "_Foto" am Ende (09_fotos.py)
        fotos = json.loads((quelle / "Fotos_Bewertung.json").read_text("utf-8"))["noten"]
    except (OSError, ValueError, KeyError):
        return motive
    return motive | {Path(k.split("|")[0]).stem.lower() + "_foto": saubere_zeile(b.get("motiv", ""))
                     for k, b in fotos.items()}


def motiv_von(stamm: str, motive: dict[str, str]) -> str:
    stamm = stamm.lower()
    ohne_zeit = re.sub(r"^\d{8}_\d{6}_", "", stamm)  # 02_select stellt den Zeitstempel voran
    return motive.get(stamm) or motive.get(ohne_zeit, "")


def baue_stationen(film: Path, clips: list[dict], motive: dict, bildrate: float) -> list[dict]:
    """Stationen in Filmreihenfolge mit Zeiten, Clips und dem Platz für den Kommentar."""
    for nr, clip in enumerate(clips, 1):
        clip.update(nr=nr, start=clip["von"] / bildrate, ende=clip["bis"] / bildrate,
                    motiv=motiv_von(clip["datei"].stem, motive))
    stationen = []
    for s, von, bis in k6.finde_abschnitte(film / "Route.json", clips):
        start, ende = von / bildrate, bis / bildrate
        frei = ende - start - (TITELZEIT if ende - start >= 12 else 0.6)
        stationen.append({
            **s, "start": start, "ende": ende,
            "clips": [c for c in clips if c["von"] >= von and c["bis"] <= bis],
            "zeichen": max(0, int(frei * ANTEIL * 1.25 * ZEICHEN_PRO_SEKUNDE)) if frei > 4 else 0})
    return stationen


def beschreibe(stationen: list[dict]) -> str:
    zeilen = []
    for s in stationen:
        tag = datetime.fromisoformat(s["von"])
        ort = ", ".join(t for t in (s["ort"], s["stadt"], s["land"]) if t)
        sicher = "" if s["sicherheit"] == "sicher" else f" [{s['sicherheit']}]"
        zeilen.append(f"\nSTATION {ort}{sicher}, {tag.day}.{tag.month}.{tag.year}, "
                      f"höchstens {s['zeichen']} Zeichen")
        zeilen += [f"  Clip {c['nr']} ({c['ende'] - c['start']:.0f} s): {c['motiv']}"
                   for c in s["clips"]]
    return "\n".join(zeilen)


# --------------------------------------------------------------------------
# Texte von Gemini
# --------------------------------------------------------------------------

def sammle_fakten(gemini_holen, stationen: list[dict], hinweis: str, modell: str, speicher: dict,
                  sichere) -> str:
    """Recherchiert die Orte in Gruppen. Jede fertige Gruppe ist gespeichert."""
    orte = {}
    for s in stationen:
        if s["sicherheit"] == "unsicher" or not (s["ort"] or s["stadt"]):
            continue
        name = ", ".join(t for t in (s["ort"], s["stadt"], s["land"]) if t)
        motive = orte.setdefault(name, [])
        motive += [c["motiv"] for c in s["clips"] if c["motiv"] and c["motiv"] not in motive]
    zeilen = [f"{name}: " + "; ".join(m[:8]) for name, m in orte.items()]
    gruppen = ["\n".join(zeilen[i:i + ORTE_PRO_ANFRAGE])
               for i in range(0, len(zeilen), ORTE_PRO_ANFRAGE)]
    zusatz = f"Hinweis des Reisenden: {hinweis}\n\n" if hinweis else ""
    schluessel = [pruefsumme(modell, AUFTRAG_FAKTEN, zusatz, g) for g in gruppen]
    offen = [(k, g) for k, g in zip(schluessel, gruppen) if k not in speicher["fakten"]]
    if offen:
        print(f"Recherchiere Fakten zu {len(orte)} Orten ...", flush=True)
        gemini = gemini_holen()
        with ThreadPoolExecutor(3) as pool:
            laeufe = pool.map(lambda kg: (kg[0], gemini.recherchiere(AUFTRAG_FAKTEN + zusatz + kg[1])),
                              offen)
            for nr, (k, text) in enumerate(laeufe, 1):
                speicher["fakten"][k] = text
                sichere()
                print(f"[{nr}/{len(offen)}] Recherche", flush=True)
    return "\n\n".join(speicher["fakten"][k] for k in schluessel)


def frage(gemini_holen, speicher: dict, sichere, auftrag: str, schema: dict, denken: str,
          modell: str) -> dict:
    """Wie Gemini.frage, aber eine gleiche Anfrage kostet nur einmal."""
    k = pruefsumme(modell, auftrag, schema)
    if k not in speicher["antworten"]:
        speicher["antworten"][k] = gemini_holen().frage([{"type": "text", "text": auftrag}],
                                                        schema, denken)
        sichere()
    return speicher["antworten"][k]


def nach_nummern(daten: dict, anzahl: int) -> dict[int, dict]:
    return {int(b["nr"]): b for b in daten["beitraege"] if 1 <= int(b["nr"]) <= anzahl}


# --------------------------------------------------------------------------
# Zeitplan
# --------------------------------------------------------------------------

def verteile(beitraege: list[dict], stationen: list[dict], laenge: float) -> tuple[list, list]:
    """
    Legt jeden Beitrag an seinen Clip. Was in seiner Station keinen Platz hat, fällt weg: Ein Satz
    über den letzten Ort, der in den nächsten hineinragt, wäre falsch.
    """
    fertig, weg, frei_ab = [], [], 1.0
    clip_zu = {c["nr"]: (c, s) for s in stationen for c in s["clips"]}
    for nr, b in enumerate(sorted(beitraege, key=lambda b: b["clip"])):
        if b["clip"] not in clip_zu:
            weg.append(b)
            continue
        clip, station = clip_zu[b["clip"]]
        dauer = len(b["text"]) / ZEICHEN_PRO_SEKUNDE + 0.4
        einleitung = nr == 0 and clip["nr"] == 1
        if einleitung:
            start, schluss = 1.0, max(station["ende"], min(laenge, 20.0))
        else:
            lang = station["ende"] - station["start"] >= 12
            start = max(clip["start"] + 0.6, frei_ab,
                        station["start"] + (TITELZEIT if lang else 0.6))
            schluss = station["ende"]
        schluss = min(schluss, laenge - 0.5)
        if start + dauer > schluss:
            # Lieber etwas vor dem gewünschten Clip beginnen als ganz weglassen
            fruehest = max(frei_ab, station["start"] + 0.6)
            start = max(fruehest, schluss - dauer)
        if start + dauer > schluss + 0.01:
            weg.append(b)
            continue
        fertig.append({**b, "start": start, "schluss": schluss, "dauer": dauer})
        frei_ab = start + dauer + SATZPAUSE
    for b, danach in zip(fertig, [*fertig[1:], None]):
        ende = min(b["schluss"], danach["start"] - k5.PAUSE if danach else laenge)
        b["ende"] = min(ende, b["start"] + b["dauer"] * 1.6)  # danach darf ein Ortsname stehen
    return fertig, weg


def kommentar_datei(beitraege: list[dict], feld: str, kopf: str) -> str:
    return kopf + "".join(f"{k5.zeige_zeit(b['start'])} | {k5.zeige_zeit(b['ende'])} | {b[feld]}\n"
                          for b in beitraege)


def schreibe_vorschlag(datei: Path, text: str, eingabe: str, merker: dict) -> None:
    """
    Schreibt einen Text, ohne Handarbeit zu verlieren: Eine geänderte Datei bleibt stehen, solange
    sie noch zum selben Film gehört. Sonst wird sie als "..._alt" aufgehoben.
    """
    alt = merker.get(datei.name, {})
    if datei.exists():
        inhalt = hashlib.sha256(datei.read_bytes()).hexdigest()
        if inhalt != alt.get("ausgabe"):
            if alt.get("eingabe") == eingabe:
                print(f"{datei.name} wurde von Hand geändert und bleibt so.")
                return
            nr = 1
            while (sicherung := datei.with_name(f"{datei.stem}_alt{nr}{datei.suffix}")).exists():
                nr += 1
            datei.replace(sicherung)
            print(f"{datei.name} passte nicht mehr zum Film. Die alte Fassung heisst jetzt "
                  f"{sicherung.name}.")
    datei.parent.mkdir(exist_ok=True)
    datei.write_text(text, "utf-8-sig")
    merker[datei.name] = {"eingabe": eingabe,
                          "ausgabe": hashlib.sha256(datei.read_bytes()).hexdigest()}


# --------------------------------------------------------------------------
# Ablauf
# --------------------------------------------------------------------------

def verarbeite(film: Path, quelle: Path, args, ffprobe: str) -> int:
    clips = k6.lies_clips(ffprobe, film / k5.EINGANG)
    bildrate = k6.bruch(clips[0]["rate"])
    laenge = clips[-1]["bis"] / bildrate
    stationen = baue_stationen(film, clips, lies_motive(quelle), bildrate)
    print(f"Film: {len(clips)} Clips, {k5.zeige_zeit(laenge)} min, {len(stationen)} Stationen")

    speicherdatei = film / SPEICHERDATEI
    speicher = {"fakten": {}, "antworten": {}, "merker": {}}
    if speicherdatei.exists():
        try:
            speicher |= json.loads(speicherdatei.read_text("utf-8"))
        except ValueError:
            print(f"Hinweis: {speicherdatei.name} war beschädigt, die Texte entstehen neu.")

    def sichere() -> None:
        s2.speichere(speicherdatei, speicher)

    gemini = None

    def gemini_holen() -> Gemini:
        nonlocal gemini
        if gemini is None:
            schluessel = os.environ.get(s2.SCHLUESSEL_NAME, "").strip()
            if not schluessel:
                raise Abbruch(f"Die Umgebungsvariable {s2.SCHLUESSEL_NAME} ist nicht gesetzt.")
            gemini = Gemini(schluessel, args.modell)
        return gemini

    hinweis = saubere_zeile(args.hinweis)
    ablauf = beschreibe(stationen)
    try:
        ohne = args.sprache == "ohne"
        fakten = "" if ohne else sammle_fakten(gemini_holen, stationen, hinweis, args.modell,
                                               speicher, sichere)
        print("Schreibe " + ("Titel und Suno-Prompt ..." if ohne else "den Kommentar ..."), flush=True)
        auftrag = (AUFTRAG_KOMMENTAR
                   + ("\nDieser Film bekommt keinen Kommentar: beitraege bleibt leer.\n" if ohne else "")
                   + (f"\nHinweis des Reisenden: {hinweis}\n" if hinweis else "")
                   + f"\nFAKTEN\n{fakten}\n\nFILM\n{ablauf}")
        daten = frage(gemini_holen, speicher, sichere, auftrag, SCHEMA_KOMMENTAR, "medium", args.modell)
        beitraege = [{"clip": int(b["clip"]), "text": saubere_zeile(b["text"])}
                     for b in daten["beitraege"] if saubere_zeile(b["text"])]
        beitraege = [] if ohne else sorted(beitraege, key=lambda b: b["clip"])

        if beitraege:
            print(f"Prüfe {len(beitraege)} Beiträge gegen die Fakten ...", flush=True)
            clip_zu = {c["nr"]: s for s in stationen for c in s["clips"]}
            liste = "\n".join(
                f"{nr} | {clip_zu[b['clip']]['ort'] if b['clip'] in clip_zu else '?'} | {b['text']}"
                for nr, b in enumerate(beitraege, 1))
            urteil = nach_nummern(frage(
                gemini_holen, speicher, sichere,
                f"{AUFTRAG_PRUEFUNG}FAKTEN\n{fakten}\n\nREISE\n{hinweis}\n{ablauf}\n\n"
                f"BEITRÄGE: Nummer | Ort | Text\n{liste}",
                SCHEMA_PRUEFUNG, "medium", args.modell), len(beitraege))
            geprueft = []
            for nr, b in enumerate(beitraege, 1):
                u = urteil.get(nr)
                if u and u["in_ordnung"] and saubere_zeile(u["text"]):
                    geprueft.append({**b, "text": saubere_zeile(u["text"]).replace("ß", "ss")})
                else:
                    print(f"  nicht belegt, weggelassen: {b['text'][:70]}")
            beitraege = geprueft

        for b in beitraege:
            b["hoch"] = b["text"]
        if beitraege and args.sprache == "zh":
            print("Übertrage ins Zürichdeutsche ...", flush=True)
            liste = "\n".join(f"{nr} | {b['hoch']}" for nr, b in enumerate(beitraege, 1))
            mundart = nach_nummern(frage(gemini_holen, speicher, sichere, AUFTRAG_MUNDART + liste,
                                         SCHEMA_MUNDART, "low", args.modell), len(beitraege))
            for nr, b in enumerate(beitraege, 1):
                text = saubere_zeile(mundart.get(nr, {}).get("text", ""))
                if not text:
                    raise ClipFehler("die Mundartfassung ist unvollständig")
                b["text"] = text
        titel, untertitel, suno = (saubere_zeile(daten[f]) for f in ("titel", "untertitel", "suno"))
    except (Abbruch, OSError):
        raise
    except (KeyError, TypeError, ValueError):
        speicher["antworten"] = {}
        sichere()
        raise Abbruch("Gemini hat unvollständige Texte geliefert. Bitte noch einmal starten.") from None
    except Exception as e:
        raise Abbruch(f"Die Texte konnten nicht geschrieben werden: {s2.deute_fehler(e)}") from None

    eingabe = pruefsumme([[c["datei"].name, c["von"]] for c in clips], args.sprache, hinweis,
                         [[s["ort"], s["stadt"], s["sicherheit"]] for s in stationen])
    merker = speicher["merker"]
    plan, weg = verteile(beitraege, stationen, laenge)
    if not ohne:
        if not plan:
            raise Abbruch("Es ist kein einziger Kommentar übrig geblieben. Ist der Film sehr kurz? "
                          "Sonst bitte ohne Kommentar starten.")
        kopf = ("# Jede Zeile: Beginn im Film | spätestens fertig | Text   (Minuten:Sekunden)\n"
                "# Text ändern, speichern und den Film mit gleichem Namen noch einmal erstellen:\n"
                "# Nur geänderte Sätze werden neu gesprochen.\n")
        schreibe_vorschlag(film / k5.TEXTDATEI, kommentar_datei(plan, "text", kopf), eingabe, merker)
        if args.sprache == "zh":
            schreibe_vorschlag(film / HOCHDEUTSCH, kommentar_datei(
                plan, "hoch", "# Zum Nachlesen. Gesprochen wird Kommentar.txt.\n"), eingabe, merker)
    titel = saubere_zeile(args.titel) or titel
    untertitel = saubere_zeile(args.untertitel) or untertitel
    schreibe_vorschlag(film / k6.ORDNER / k6.TEXTDATEI,
                       k6.entwurf(film / "Route.json", clips, bildrate, titel, untertitel),
                       pruefsumme(eingabe, titel, untertitel), merker)
    stuecke = max(1, math.ceil(laenge / MUSIKSTUECK))
    schreibe_vorschlag(film / SUNO, (
        "In Suno: Custom, Instrumental einschalten, den Text unten bei Style einfügen.\n"
        f"Der Film dauert {s2.zeit(laenge)} (h:mm:ss). Dafür {stuecke} {'Stück' if stuecke == 1 else 'Stücke'} von rund "
        f"{MUSIKSTUECK // 60} Minuten erzeugen,\nalle mit demselben Prompt.\n\n{suno}\n"),
        eingabe, merker)
    sichere()

    gesprochen = sum(b["dauer"] for b in plan)
    print(f"\nTitel: {titel}, {untertitel}")
    print(f"Kommentar: {len(plan)} Beiträge, rund {100 * gesprochen / laenge:.0f} % der Filmzeit")
    if weg:
        print(f"{len(weg)} Beiträge hatten keinen Platz und fehlen.")
    if gemini:
        print(f"Kosten dieses Laufs: {gemini.kosten()}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Schreibt Kommentartext, Titel und Suno-Prompt zum Film.")
    parser.add_argument("filmordner", help='Ordner mit "Szenen_Zuschnitt" und Route.json')
    parser.add_argument("--quelle", help="Ordner mit den Rohdaten (Standard: der Filmordner)")
    parser.add_argument("--sprache", choices=["zh", "de", "ohne"], default="zh",
                        help="zh = Zürichdeutsch (Standard), de = Hochdeutsch, ohne = kein Kommentar")
    parser.add_argument("--titel", default="", help="Haupttitel (Standard: Vorschlag von Gemini)")
    parser.add_argument("--untertitel", default="", help="kleine Zeile darunter")
    parser.add_argument("--hinweis", default="", help="was du über die Reise weisst")
    parser.add_argument("--modell", default=s2.STANDARDMODELL)
    args = parser.parse_args()
    ffprobe = s2.finde_programm("ffprobe")
    if not ffprobe:
        raise Abbruch("ffprobe nicht gefunden. Im Terminal eingeben: winget install Gyan.FFmpeg")
    film = Path(args.filmordner)
    if not film.is_dir():
        raise Abbruch(f"Ordner nicht gefunden: {film}")
    return verarbeite(film.resolve(), Path(args.quelle or film).resolve(), args, ffprobe)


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
