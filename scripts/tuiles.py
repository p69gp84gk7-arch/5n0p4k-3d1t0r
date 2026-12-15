"""Découpe la mosaïque d'une date en tuiles web (zooms 13 à 18, WebP) dans tiles/<date>/,
écrit tiles/<date>/info.json et ajoute la date à annees.json (la liste lue par l'appli,
qui n'affiche que les dates dont le dossier de tuiles existe).

Le zoom maximal dépend de la finesse des photos : 18 si elles montrent des détails
d'au moins 45 cm, sinon 17 (au-delà, l'appli agrandit le niveau 17 : même rendu,
3 fois moins de place).

Le contraste est réglé automatiquement : les 0,5 % de pixels les plus sombres
deviennent noirs et les 0,5 % les plus clairs blancs, couleur par couleur (ce qui
retire le voile bleu-vert des photos couleur délavées : 1993, 1998 ; les couleurs
sont ensuite un peu adoucies pour rester naturelles) ; puis les tons
moyens sont éclaircis ou assombris pour que le gris médian tombe au milieu (MILIEU) ;
enfin le contraste local est renforcé, secteur par secteur, pour percer le voile de
brume (détails des forêts et des prairies), à moitié seulement pour rester naturel.

Usage : python3 scripts/tuiles.py 1958-10-25
"""
import json
import shutil
import subprocess
import sys

import cv2
import numpy as np
from osgeo import gdal

from shapely.geometry import shape

from commun import BRUTS, DEPOT, RECALES, TUILES, bande_alpha, lire_gris, nb_couleurs

gdal.UseExceptions()

ZOOM_MIN = 13
FINESSE_ZOOM_18 = 0.45   # m Web Mercator par pixel de photo
QUALITE = 70
ETIREMENT = (0.5, 99.5)   # percentiles ramenés au noir et au blanc
CONTRASTE_LOCAL = 0.25    # part du contraste local (0 : aucun, 1 : entier) : léger, pour rester naturel
SECTEUR = 1500            # taille (pixels) des secteurs du contraste local
SATURATION = 0.8          # couleurs un peu adoucies après le réglage couleur par couleur (verts moins vifs)
MILIEU = 140          # valeur visée pour le gris médian (sur 255) : forêts sombres mais détaillées
GAMMA_LIMITES = (0.6, 1.8)   # correction des tons moyens : < 1 éclaircit, > 1 assombrit
MOIS = ["janv.", "févr.", "mars", "avril", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."]


def taille(dossier):
    return sum(f.stat().st_size for f in dossier.rglob("*") if f.is_file())


def info(date, zoom_max=18):
    a, m, j = date.split("-")
    return {"date": date, "annee": a, "description": f"Photos IGN du {int(j)} {MOIS[int(m) - 1]} {a}",
            "max": zoom_max}


def zoom_max(date):
    """Zoom maximal utile : d'après la taille au sol d'un pixel des photos de la date."""
    finesses = []
    choix = BRUTS / date / "choix.json"
    for p in json.loads(choix.read_text()) if choix.exists() else []:
        chemin = BRUTS / date / (p["id"] + ".tif")
        if chemin.exists():
            ds = gdal.Open(str(chemin))
            x0, y0, x1, y1 = shape(p["emprise"]).bounds
            finesses.append(max(x1 - x0, y1 - y0) / max(ds.RasterXSize, ds.RasterYSize))
    if not finesses:   # photos brutes déjà effacées : la finesse est notée dans les rapports
        finesses = [json.loads(f.read_text()).get("finesse_m") for f in (RECALES / date).glob("IGNF_*.json")]
        finesses = [v for v in finesses if v]
    return 18 if not finesses or np.median(finesses) <= FINESSE_ZOOM_18 else 17


def ajoute_a_la_liste(date):
    fichier = DEPOT / "annees.json"
    annees = json.loads(fichier.read_text()) if fichier.exists() else []
    if not any(a["date"] == date for a in annees):
        annees.append(info(date))
        annees.sort(key=lambda x: x["date"])
        fichier.write_text(json.dumps(annees, indent=1, ensure_ascii=False) + "\n")


def affichage(mosaique, sortie):
    """Image prête pour le site (rouge, vert, bleu, transparence) : contraste réglé
    couleur par couleur, tons moyens au milieu, contraste local renforcé. Économe en
    mémoire : réglages par tables de correspondance (images de 8 bits), couleurs par bandes."""
    ds = gdal.Open(str(mosaique))
    couleur = nb_couleurs(ds) == 3
    bandes = [ds.GetRasterBand(b).ReadAsArray() for b in ((1, 2, 3) if couleur else (1,))]
    alpha = bande_alpha(ds).ReadAsArray()
    gt, proj = ds.GetGeoTransform(), ds.GetProjection()
    ds = None
    utile = alpha > 0
    pas = max(1, int(np.sqrt(utile.sum() / 4e6)))        # échantillon pour les percentiles
    ech = utile[::pas, ::pas]
    limites = [tuple(float(v) for v in np.percentile(b[::pas, ::pas][ech], ETIREMENT)) for b in bandes]
    norme = lambda k: np.clip((np.arange(256, dtype=np.float32) - limites[k][0]) / max(limites[k][1] - limites[k][0], 1.0), 0, 1)
    poids = (0.3, 0.59, 0.11) if couleur else (1.0,)
    lum = sum(w * norme(k)[bandes[k][::pas, ::pas][ech]] for k, w in enumerate(poids))
    gamma = float(np.clip(np.log(MILIEU / 255) / np.log(float(np.clip(np.median(lum), 0.05, 0.95))), *GAMMA_LIMITES))
    for k in range(len(bandes)):     # contraste et tons moyens : une table de 256 valeurs par couleur
        table = (np.power(norme(k), gamma) * 255).astype(np.uint8)
        bandes[k] = cv2.LUT(bandes[k], table)
    h, w = alpha.shape
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(max(2, w // SECTEUR), max(2, h // SECTEUR)))
    if couleur:
        lab = cv2.cvtColor(np.dstack(bandes), cv2.COLOR_RGB2LAB)
        del bandes
        l = lab[:, :, 0]
        lab[:, :, 0] = cv2.addWeighted(clahe.apply(l), CONTRASTE_LOCAL, l, 1 - CONTRASTE_LOCAL, 0)
        rgb = cv2.cvtColor(lab, cv2.COLOR_LAB2RGB)
        del lab
        for y in range(0, h, 1024):   # couleurs un peu adoucies, par bandes de lignes
            b = rgb[y:y + 1024].astype(np.float32)
            g = b @ np.array([0.3, 0.59, 0.11], np.float32)
            rgb[y:y + 1024] = np.clip(g[..., None] + SATURATION * (b - g[..., None]), 0, 255).astype(np.uint8)
        img = [rgb[:, :, k] for k in range(3)]
    else:
        g = bandes[0]
        img = [cv2.addWeighted(clahe.apply(g), CONTRASTE_LOCAL, g, 1 - CONTRASTE_LOCAL, 0)] * 3
    out = gdal.GetDriverByName("GTiff").Create(str(sortie), w, h, 4, gdal.GDT_Byte,
                                               ["TILED=YES", "COMPRESS=DEFLATE", "PREDICTOR=2", "BIGTIFF=YES"])
    out.SetGeoTransform(gt)
    out.SetProjection(proj)
    for k, b in enumerate(img):
        out.GetRasterBand(k + 1).WriteArray(np.where(utile, b, 0))
    out.GetRasterBand(4).WriteArray(alpha)
    out.GetRasterBand(4).SetColorInterpretation(gdal.GCI_AlphaBand)
    out = None
    return limites[0][0], limites[0][1], gamma


def main():
    date = sys.argv[1]
    mosaique = RECALES / date / "mosaique.tif"
    sortie = TUILES / date
    if sortie.exists():
        shutil.rmtree(sortie)
    rgba = RECALES / date / "mosaique_affichage.tif"
    bas, haut, gamma = affichage(mosaique, rgba)
    gdal2tiles = shutil.which("gdal2tiles.py") or shutil.which("gdal2tiles")
    zmax = zoom_max(date)
    subprocess.run([sys.executable, gdal2tiles, "--xyz", "-z", f"{ZOOM_MIN}-{zmax}", "-r", "average",
                    "--tiledriver=WEBP", f"--webp-quality={QUALITE}", "--processes=4",
                    "-w", "none", "--exclude", str(rgba), str(sortie)], check=True)
    # fichiers annexes inutiles pour le site
    for f in sortie.glob("*.xml"):
        f.unlink()
    (sortie / "info.json").write_text(json.dumps(info(date, zmax), ensure_ascii=False) + "\n")
    ajoute_a_la_liste(date)
    print(f"{date} : {taille(sortie) / 1e6:.1f} Mo de tuiles, zooms {ZOOM_MIN} à {zmax} "
          f"(contraste : {bas:.0f}-{haut:.0f} -> 0-255, tons moyens {gamma:.2f}, contraste local {CONTRASTE_LOCAL:.0%})")
    print(f"Total du dossier tiles/ : {taille(TUILES) / 1e6:.1f} Mo")


if __name__ == "__main__":
    main()
