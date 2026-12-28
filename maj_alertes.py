import csv
import json
import sys
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

PROVINCE = "AB"       # Remplacer par "SK", "MB", etc. au besoin
FUSEAU = "America/Edmonton"  # Pour SK : "America/Regina"
FICHIER_REF = "zones_reference.csv"
FICHIER_SORTIE = "alertes_ab.csv"

PRIORITE_COULEUR = {"rouge": 4, "orange": 3, "jaune": 2, "gris": 1}
ORDRE_TYPE = {"warning": 4, "watch": 3, "advisory": 2, "statement": 1}


def extraire_zones_reference(geojson_path: str, ref_path: str = FICHIER_REF) -> None:
    data = json.loads(Path(geojson_path).read_text(encoding="utf-8"))
    zones = {}
    for feat in data.get("features", []):
        props = feat.get("properties") or {}
        fid = (props.get("feature_id") or "").strip()
        nom = (props.get("feature_name_fr") or props.get("feature_name_en") or fid).strip()
        if fid and fid not in zones:
            zones[fid] = nom

    with open(ref_path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["feature_id", "nom_zone"])
        for fid, nom in sorted(zones.items()):
            w.writerow([fid, nom])
    print(f"{len(zones)} zones enregistrées dans {ref_path}")


def appeler_api() -> dict:
    params = urllib.parse.urlencode({
        "f": "json",
        "limit": 1000,
        "filter": f"properties.province={PROVINCE}",
    })
    url = f"https://api.meteo.gc.ca/collections/weather-alerts/items?{params}"
    req = urllib.request.Request(url, headers={"User-Agent": "carte-alertes-datawrapper/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def classer_zone(alertes_zone: list[dict]) -> tuple[str, int, str, str]:
    if not alertes_zone:
        return "Aucune alerte", 0, "Aucune alerte", "Aucune alerte active."

    # Dédoublonner au cas où une même alerte ressort deux fois
    uniques = {}
    for p in alertes_zone:
        cle = (
            (p.get("alert_code") or "").strip(),
            (p.get("alert_type") or "").strip(),
            (p.get("risk_colour_fr") or "gris").strip().lower(),
        )
        uniques[cle] = p
    liste = list(uniques.values())

    def score(p: dict) -> int:
        c = (p.get("risk_colour_fr") or "").strip().lower()
        return PRIORITE_COULEUR.get(c, 1 if p.get("alert_type") == "statement" else 0)

    max_score = max(score(p) for p in liste)
    couleur_max = next(
        (k for k, v in PRIORITE_COULEUR.items() if v == max_score),
        "gris",
    )

    liste.sort(
        key=lambda p: (score(p), ORDRE_TYPE.get(p.get("alert_type") or "", 0)),
        reverse=True,
    )

    noms_courts, details = [], []
    for p in liste:
        court = (p.get("alert_short_name_fr") or p.get("alert_name_fr") or "Alerte").strip()
        long_ = (p.get("alert_name_fr") or court).strip().capitalize()
        c = (p.get("risk_colour_fr") or "").strip().lower()
        if court not in noms_courts:
            noms_courts.append(court)
        details.append(f"{long_} ({c})" if c else long_)

    if couleur_max == "rouge":
        niveau = "Rouge"
    elif couleur_max == "orange":
        niveau = "Orange"
    elif couleur_max == "jaune":
        niveau = "Jaune — 2+ alertes" if len(liste) >= 2 else "Jaune — 1 alerte"
    else:
        niveau = "Bulletin (gris)"

    return niveau, len(liste), " + ".join(noms_courts), " | ".join(details)


def formater_heure_locale(ts_iso: str | None) -> str:
    dt_utc = (
        datetime.fromisoformat(ts_iso.replace("Z", "+00:00"))
        if ts_iso
        else datetime.now(timezone.utc)
    )
    dt_loc = dt_utc.astimezone(ZoneInfo(FUSEAU))
    tz = dt_loc.tzname() or ""
    tz_fr = {"MST": "HNR", "MDT": "HAR", "CST": "HNC", "CDT": "HAC", "EST": "HNE", "EDT": "HAE"}.get(tz, tz)
    return f"{dt_loc.strftime('%Y-%m-%d %H h %M')} ({tz_fr})"


def mettre_a_jour() -> None:
    with open(FICHIER_REF, encoding="utf-8") as f:
        zones_ref = [(r["feature_id"], r["nom_zone"]) for r in csv.DictReader(f)]

    data = appeler_api()
    matched = data.get("numberMatched", 0)
    returned = data.get("numberReturned", 0)
    if matched > returned:
        print(f"ATTENTION : {returned}/{matched} alertes reçues — augmenter limit ou paginer.")

    par_zone = defaultdict(list)
    for feat in data.get("features", []):
        props = feat.get("properties") or {}
        fid = (props.get("feature_id") or "").strip()
        if fid:
            par_zone[fid].append(props)

    ref_ids = {fid for fid, _ in zones_ref}
    hors_carte = sorted(set(par_zone.keys()) - ref_ids)
    if hors_carte:
        print(f"Note : {len(hors_carte)} secteur(s) actif(s) hors de {FICHIER_REF}")

    maj_txt = formater_heure_locale(data.get("timeStamp"))

    with open(FICHIER_SORTIE, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(
            f,
            fieldnames=["feature_id", "nom_zone", "niveau", "nb_alertes", "alertes", "details", "maj"],
        )
        w.writeheader()
        for fid, nom_zone in zones_ref:
            niveau, nb, resume, details = classer_zone(par_zone.get(fid, []))
            w.writerow({
                "feature_id": fid,
                "nom_zone": nom_zone,
                "niveau": niveau,
                "nb_alertes": nb,
                "alertes": resume,
                "details": details,
                "maj": maj_txt,
            })

    actives = sum(1 for fid, _ in zones_ref if fid in par_zone)
    print(f"OK : {actives}/{len(zones_ref)} zones en alerte -> {FICHIER_SORTIE} ({maj_txt})")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--init-ref":
        extraire_zones_reference(sys.argv[2])
    else:
        mettre_a_jour()