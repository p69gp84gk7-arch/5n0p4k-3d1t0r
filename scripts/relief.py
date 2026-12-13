"""Relief pour la vue 3D du site : tuiles d'altitude dans tiles/relief/.

L'altitude vient de l'IGN (RGE ALTI, lu sur la Géoplateforme, qui le complète côté
espagnol). Deux étendues :
- autour de la zone (station et Luchon + 4 km), à 5 m : le détail des pentes ;
- tout autour (+ 20 km), à 30 m : les montagnes de l'horizon.
Les tuiles (256 px, Web Mercator) codent l'altitude en couleur, au format « terrain
RGB » que lit la bibliothèque de carte 3D : altitude = -10000 + (R·65536 + G·256 + B) / 10.

Usage : python3 scripts/relief.py
"""
import io

import numpy as np
from osgeo import gdal
from PIL import Image

from commun import DEPOT, TRAVAIL, WMS_ORTHO, telecharge, zone_merc

gdal.UseExceptions()

COUCHE = "ELEVATION.ELEVATIONGRIDCOVERAGE.HIGHRES"
SECOURS = "ELEVATION.ELEVATIONGRIDCOVERAGE.SRTM3"     # là où le RGE ALTI manquerait
ETENDUES = [  # (marge autour de la zone en m, résolution en m, zooms des tuiles)
    (20000, 30.0, range(8, 13)),
    (4000, 5.0, range(13, 15)),
]
BLOC = 2000
SORTIE = DEPOT / "tiles" / "relief"
DEMI = 20037508.342789244


def telecharge_mnt(x0, y0, x1, y1, res, fichier):
    """Altitudes (float32) de l'emprise, en blocs, avec repli sur le SRTM."""
    w, h = int(round((x1 - x0) / res)), int(round((y1 - y0) / res))
    ds = gdal.GetDriverByName("GTiff").Create(str(fichier), w, h, 1, gdal.GDT_Float32,
                                              ["TILED=YES", "COMPRESS=DEFLATE", "PREDICTOR=3"])
    ds.SetGeoTransform((x0, res, 0, y1, 0, -res))
    ds.SetProjection("EPSG:3857")
    for py in range(0, h, BLOC):
        for px in range(0, w, BLOC):
            bw, bh = min(BLOC, w - px), min(BLOC, h - py)
            bx0, by1 = x0 + px * res, y1 - py * res
            bbox = f"{bx0},{by1 - bh * res},{bx0 + bw * res},{by1}"
            a = None
            for couche in (COUCHE, SECOURS):
                r = telecharge(WMS_ORTHO, params={
                    "SERVICE": "WMS", "VERSION": "1.3.0", "REQUEST": "GetMap", "LAYERS": couche,
                    "STYLES": "", "CRS": "EPSG:3857", "BBOX": bbox, "WIDTH": bw, "HEIGHT": bh,
                    "FORMAT": "image/geotiff"})
                gdal.FileFromMemBuffer("/vsimem/mnt.tif", r.content)
                b = gdal.Open("/vsimem/mnt.tif").ReadAsArray().astype(np.float32)
                gdal.Unlink("/vsimem/mnt.tif")
                a = b if a is None else np.where(a < -100, b, a)
                if not (a < -100).any():
                    break
            ds.GetRasterBand(1).WriteArray(np.where(a < -100, 0, a), px, py)
            print(f"  {fichier.name} bloc ({px},{py})", flush=True)
    ds = None


def tuile_bornes(z, x, y):
    t = 2 * DEMI / 2 ** z
    return -DEMI + x * t, DEMI - (y + 1) * t, -DEMI + (x + 1) * t, DEMI - y * t


def encode(alt):
    v = np.clip(np.round((alt + 10000) * 10), 0, 2 ** 24 - 1).astype(np.uint32)
    return np.dstack([(v >> 16) & 255, (v >> 8) & 255, v & 255]).astype(np.uint8)


def main():
    TRAVAIL.mkdir(parents=True, exist_ok=True)
    x0, y0, x1, y1 = zone_merc()
    sources = []
    for marge, res, _ in ETENDUES:
        f = TRAVAIL / f"relief_{int(res)}m.tif"
        if not f.exists():
            telecharge_mnt(x0 - marge, y0 - marge, x1 + marge, y1 + marge, res, f)
        sources.append(f)
    # le détail (5 m) par-dessus le fond (30 m)
    vrt = gdal.BuildVRT("/vsimem/relief.vrt", [str(f) for f in sources], resolution="highest")
    n = 0
    for (marge, res, zooms) in ETENDUES:
        bx0, by0, bx1, by1 = x0 - marge, y0 - marge, x1 + marge, y1 + marge
        for z in zooms:
            t = 2 * DEMI / 2 ** z
            for tx in range(int((bx0 + DEMI) // t), int((bx1 + DEMI) // t) + 1):
                for ty in range(int((DEMI - by1) // t), int((DEMI - by0) // t) + 1):
                    a = gdal.Warp("", vrt, format="MEM", outputBounds=tuile_bornes(z, tx, ty),
                                  width=256, height=256, resampleAlg="bilinear",
                                  srcNodata=None, dstNodata=None).ReadAsArray()
                    d = SORTIE / str(z) / str(tx)
                    d.mkdir(parents=True, exist_ok=True)
                    Image.fromarray(encode(a)).save(d / f"{ty}.png", optimize=True)
                    n += 1
    taille = sum(f.stat().st_size for f in SORTIE.rglob("*.png")) / 1e6
    print(f"OK : {n} tuiles de relief, {taille:.1f} Mo dans {SORTIE}")


if __name__ == "__main__":
    main()
