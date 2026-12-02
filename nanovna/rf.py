"""Calculs RF à partir des mesures du NanoVNA : impédance, ROS, pertes de retour, exports.

Aucune dépendance graphique : testé par tests/test_rf.py.
"""
import math
import re

import numpy as np

Z0 = 50.0

# Bandes radioamateur (région 1 IARU, autorisations françaises), en Hz.
BANDES = [
    ("160 m", 1_810_000, 2_000_000),
    ("80 m", 3_500_000, 3_800_000),
    ("60 m", 5_351_500, 5_366_500),
    ("40 m", 7_000_000, 7_200_000),
    ("30 m", 10_100_000, 10_150_000),
    ("20 m", 14_000_000, 14_350_000),
    ("17 m", 18_068_000, 18_168_000),
    ("15 m", 21_000_000, 21_450_000),
    ("12 m", 24_890_000, 24_990_000),
    ("10 m", 28_000_000, 29_700_000),
    ("6 m", 50_000_000, 52_000_000),
    ("4 m", 70_000_000, 70_500_000),
    ("2 m", 144_000_000, 146_000_000),
    ("70 cm", 430_000_000, 440_000_000),
    ("23 cm", 1_240_000_000, 1_300_000_000),
]


def impedance(gamma, z0=Z0):
    """Impédance complexe vue par le port 1 (Ω)."""
    g = np.asarray(gamma, dtype=complex)
    with np.errstate(divide="ignore", invalid="ignore"):
        return z0 * (1 + g) / (1 - g)


def ros(gamma):
    """Rapport d'ondes stationnaires ; infini si |Γ| ≥ 1 (circuit ouvert, court-circuit, mesure hors calibration)."""
    m = np.abs(np.asarray(gamma, dtype=complex))
    with np.errstate(divide="ignore", invalid="ignore"):
        s = (1 + m) / (1 - m)
    return np.where(m >= 1, np.inf, s)


def s_db(s):
    """Module en dB (20·log10|S|) : S11 négatif quand l'antenne est accordée."""
    m = np.abs(np.asarray(s, dtype=complex))
    with np.errstate(divide="ignore"):
        return 20 * np.log10(m)


def phase_deg(s):
    return np.degrees(np.angle(np.asarray(s, dtype=complex)))


def equivalent(z, f):
    """Composant série équivalent à la réactance : ('L', henrys), ('C', farads) ou None."""
    x = complex(z).imag
    if not math.isfinite(x) or f <= 0 or x == 0:
        return None
    w = 2 * math.pi * f
    return ("L", x / w) if x > 0 else ("C", -1 / (w * x))


_PREFIXES = [(1e9, "G"), (1e6, "M"), (1e3, "k"), (1, ""), (1e-3, "m"), (1e-6, "µ"), (1e-9, "n"), (1e-12, "p")]


def si(v, unite, chiffres=4):
    """« 12,35 nH » : valeur avec préfixe SI et virgule décimale."""
    if v is None or not math.isfinite(v):
        return "∞" if v is not None and v > 0 else "—"
    if v == 0:
        return f"0 {unite}"
    for facteur, prefixe in _PREFIXES:
        if abs(v) >= facteur * 0.9995:
            break
    n = v / facteur
    decimales = max(0, chiffres - 1 - int(math.floor(math.log10(abs(n)))))
    return f"{n:.{decimales}f} {prefixe}{unite}".replace(".", ",")


def nombre(v, decimales=2):
    if v is None or not math.isfinite(v):
        return "∞" if v is not None and v > 0 else "—"
    return f"{v:.{decimales}f}".replace(".", ",")


def frequence_txt(f, decimales=4):
    """Fréquence lisible : « 145,5000 MHz », « 1,2960 GHz », « 500,0 kHz »."""
    if f >= 1e9:
        return f"{f / 1e9:.{decimales + 2}f} GHz".replace(".", ",")
    if f >= 1e6:
        return f"{f / 1e6:.{decimales}f} MHz".replace(".", ",")
    return f"{f / 1e3:.1f} kHz".replace(".", ",")


def lire_frequence(texte):
    """Lit « 7,1 », « 145.5M », « 433k », « 1,2 GHz », « 7100000 » ; sans unité : MHz sous 10 000, Hz au-delà."""
    t = texte.strip().lower().replace(" ", "").replace(",", ".")
    t = t[:-2] if t.endswith("hz") else t
    m = re.fullmatch(r"(\d+(?:\.\d*)?|\.\d+)([kmg]?)", t)
    if not m:
        raise ValueError(f"fréquence illisible : « {texte} »")
    v = float(m.group(1))
    unite = m.group(2)
    if unite:
        v *= {"k": 1e3, "m": 1e6, "g": 1e9}[unite]
    elif v < 10_000:
        v *= 1e6
    return int(round(v))


def grille(debut, fin, points):
    """Fréquences d'un balayage linéaire, comme le NanoVNA les calcule."""
    if points < 2:
        return [int(debut)]
    return [int(round(debut + i * (fin - debut) / (points - 1))) for i in range(points)]


def segments(points, maxi, mini=11):
    """Découpe un balayage trop long pour l'appareil en tranches contiguës [a, b) de mini à maxi points."""
    if points <= maxi:
        return [(0, points)]
    k = math.ceil(points / maxi)
    base, reste = divmod(points, k)
    tranches, a = [], 0
    for i in range(k):
        b = a + base + (1 if i < reste else 0)
        tranches.append((a, b))
        a = b
    assert all(mini <= b - a <= maxi for a, b in tranches)
    return tranches


def plage_bande(debut, fin, marge=0.5, mini=50_000, maxi=3_000_000_000):
    """Plage de balayage autour d'une bande : la bande au centre, une demi-largeur de chaque côté."""
    w = fin - debut
    return int(max(mini, debut - w * marge)), int(min(maxi, fin + w * marge))


def bande_ros(freqs, r, seuil):
    """Autour du ROS minimal, plage continue où ROS ≤ seuil : (f_bas, f_haut, touche_un_bord) ou None."""
    r = np.asarray(r, dtype=float)
    if not len(r) or not np.isfinite(r).any():
        return None
    i = int(np.nanargmin(np.where(np.isfinite(r), r, np.nan)))
    if r[i] > seuil:
        return None
    a = b = i
    while a > 0 and r[a - 1] <= seuil:
        a -= 1
    while b < len(r) - 1 and r[b + 1] <= seuil:
        b += 1
    return freqs[a], freqs[b], a == 0 or b == len(r) - 1


def touchstone(freqs, s11, s21=None, z0=Z0, commentaire="NanoVNA"):
    """Fichier Touchstone .s1p (S11 seul) ou .s2p (S12 et S22 non mesurés : mis à zéro)."""
    lignes = [f"! {commentaire}", f"# Hz S RI R {z0:g}"]
    for i, f in enumerate(freqs):
        a = complex(s11[i])
        if s21 is None:
            lignes.append(f"{int(f)} {a.real:.9g} {a.imag:.9g}")
        else:
            b = complex(s21[i])
            lignes.append(f"{int(f)} {a.real:.9g} {a.imag:.9g} {b.real:.9g} {b.imag:.9g} 0 0 0 0")
    return "\n".join(lignes) + "\n"


def csv(freqs, s11, s21=None, z0=Z0):
    """Tableau CSV (point décimal, virgule séparatrice) avec les grandeurs dérivées."""
    z = impedance(s11, z0)
    r = ros(s11)
    rl = -s_db(s11)
    tete = "frequence_hz,s11_re,s11_im,ros,pertes_retour_db,r_ohm,x_ohm"
    if s21 is not None:
        tete += ",s21_re,s21_im,s21_db,s21_phase_deg"
        g, ph = s_db(s21), phase_deg(s21)
    lignes = [tete]
    for i, f in enumerate(freqs):
        a = complex(s11[i])
        ligne = f"{int(f)},{a.real:.9g},{a.imag:.9g},{r[i]:.6g},{rl[i]:.6g},{z[i].real:.6g},{z[i].imag:.6g}"
        if s21 is not None:
            b = complex(s21[i])
            ligne += f",{b.real:.9g},{b.imag:.9g},{g[i]:.6g},{ph[i]:.6g}"
        lignes.append(ligne)
    return "\n".join(lignes) + "\n"


def graduations(a, b, n=6):
    """Graduations « rondes » (1, 2, 2,5, 5 × 10ⁿ) entre a et b."""
    if not (math.isfinite(a) and math.isfinite(b)) or b <= a:
        return [a]
    brut = (b - a) / n
    p = 10 ** math.floor(math.log10(brut))
    pas = next(m * p for m in (1, 2, 2.5, 5, 10) if m * p >= brut)
    debut = math.ceil(a / pas - 1e-9) * pas
    out, v = [], debut
    while v <= b + pas * 1e-9:
        out.append(round(v, 12))
        v += pas
    return out
