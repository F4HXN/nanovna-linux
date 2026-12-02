"""Dessin des courbes et de l'abaque de Smith avec cairo (fenêtre et export PNG)."""
import math

import numpy as np

from . import rf

FOND = (0.105, 0.113, 0.133)
GRILLE = (0.20, 0.22, 0.26)
GRILLE_FORTE = (0.30, 0.33, 0.38)
TEXTE = (0.78, 0.81, 0.85)
DISCRET = (0.52, 0.56, 0.62)
MARQUEUR = (1.0, 0.79, 0.16)
BANDE = (0.30, 0.69, 0.31, 0.13)
REFERENCE = (0.62, 0.64, 0.70)

MARGES = (64, 18, 14, 36)          # gauche, droite, haut, bas


class Courbe:
    def __init__(self, y, couleur, nom, reference=False):
        self.y, self.couleur, self.nom, self.reference = np.asarray(y, dtype=float), couleur, nom, reference


def _texte(cr, x, y, t, couleur=TEXTE, taille=12, ancre="g", gras=False):
    cr.select_font_face("Sans", 0, 1 if gras else 0)
    cr.set_font_size(taille)
    e = cr.text_extents(t)
    dx = {"g": 0, "c": -e.width / 2 - e.x_bearing, "d": -e.width - e.x_bearing}[ancre]
    cr.set_source_rgb(*couleur)
    cr.move_to(x + dx, y)
    cr.show_text(t)
    return e.width


def _format_axe(v, pas):
    dec = max(0, -int(math.floor(math.log10(pas))) if pas < 1 else 0)
    if pas < 1 and abs(pas * 10 ** dec - round(pas * 10 ** dec)) > 1e-6:
        dec += 1
    return f"{v:.{dec}f}".replace(".", ",")


def vide(cr, w, h, message):
    cr.set_source_rgb(*FOND)
    cr.paint()
    _texte(cr, w / 2, h / 2, message, DISCRET, 15, "c")


class Cartesien:
    """Courbes en fonction de la fréquence ; garde la zone de tracé pour retrouver un point au clic."""

    def __init__(self):
        self.zone = None
        self.x0 = self.x1 = 0

    def dessiner(self, cr, w, h, freqs, courbes, *, unite, ymin, ymax, bande=None, marqueur=None,
                 seuils=(), titre=""):
        cr.set_source_rgb(*FOND)
        cr.paint()
        g, d, t, b = MARGES
        pw, ph = w - g - d, h - t - b
        if pw < 50 or ph < 50 or len(freqs) < 2:
            return
        self.zone = (g, t, pw, ph)
        self.x0, self.x1 = float(freqs[0]), float(freqs[-1])
        X = lambda f: g + (f - self.x0) / (self.x1 - self.x0) * pw
        Y = lambda v: t + ph - (v - ymin) / (ymax - ymin) * ph

        if bande:                                           # bande radioamateur en fond
            a, z = max(bande[0], self.x0), min(bande[1], self.x1)
            if z > a:
                cr.set_source_rgba(*BANDE)
                cr.rectangle(X(a), t, X(z) - X(a), ph)
                cr.fill()

        cr.set_line_width(1)
        echelle = 1e9 if self.x1 >= 2e9 else 1e6
        unite_f = "GHz" if echelle == 1e9 else "MHz"
        gx = rf.graduations(self.x0 / echelle, self.x1 / echelle, max(3, int(pw / 110)))
        pas_x = gx[1] - gx[0] if len(gx) > 1 else 1
        for v in gx:
            x = X(v * echelle)
            cr.set_source_rgb(*GRILLE)
            cr.move_to(round(x) + .5, t)
            cr.line_to(round(x) + .5, t + ph)
            cr.stroke()
            _texte(cr, x, t + ph + 16, _format_axe(v, pas_x), DISCRET, 11, "c")
        _texte(cr, g + pw, t + ph + 31, unite_f, DISCRET, 10, "d")

        gy = rf.graduations(ymin, ymax, max(3, int(ph / 45)))
        pas_y = gy[1] - gy[0] if len(gy) > 1 else 1
        for v in gy:
            y = Y(v)
            cr.set_source_rgb(*GRILLE)
            cr.move_to(g, round(y) + .5)
            cr.line_to(g + pw, round(y) + .5)
            cr.stroke()
            _texte(cr, g - 7, y + 4, _format_axe(v, pas_y), DISCRET, 11, "d")
        _texte(cr, 8, t + 12, unite, DISCRET, 10)

        cr.save()
        cr.rectangle(g, t, pw, ph)
        cr.clip()
        for v in seuils:                                    # ROS 1,5 et 2 en pointillé
            if ymin < v < ymax:
                cr.set_source_rgb(*GRILLE_FORTE)
                cr.set_dash([5, 4])
                cr.move_to(g, Y(v))
                cr.line_to(g + pw, Y(v))
                cr.stroke()
                cr.set_dash([])
        etendue = ymax - ymin
        for c in courbes:
            cr.set_source_rgb(*c.couleur)
            cr.set_line_width(1.4 if c.reference else 2)
            cr.set_dash([6, 4] if c.reference else [])
            ouvert = False
            for f, v in zip(freqs, c.y):
                if not math.isfinite(v):
                    if v > 0:                               # infini : on sort par le haut
                        v = ymax + etendue
                    else:
                        ouvert = False
                        continue
                v = min(max(v, ymin - 10 * etendue), ymax + 10 * etendue)
                (cr.line_to if ouvert else cr.move_to)(X(f), Y(v))
                ouvert = True
            cr.stroke()
        cr.set_dash([])
        if marqueur is not None and 0 <= marqueur < len(freqs):
            x = X(freqs[marqueur])
            cr.set_source_rgb(*MARQUEUR)
            cr.set_line_width(1.2)
            cr.move_to(x, t)
            cr.line_to(x, t + ph)
            cr.stroke()
            for c in courbes:
                v = c.y[marqueur]
                if math.isfinite(v) and not c.reference:
                    cr.arc(x, Y(v), 4.5, 0, 2 * math.pi)
                    cr.fill()
        cr.restore()

        cr.set_source_rgb(*GRILLE_FORTE)
        cr.rectangle(g + .5, t + .5, pw - 1, ph - 1)
        cr.stroke()
        lx = g + 10                                         # légende
        for c in courbes:
            cr.set_source_rgb(*c.couleur)
            cr.rectangle(lx, t + 9, 14, 3)
            cr.fill()
            lx += 20 + _texte(cr, lx + 19, t + 15, c.nom, TEXTE, 11) + 14
        if titre:
            _texte(cr, g + pw - 8, t + 16, titre, DISCRET, 11, "d")

    def indice(self, px, freqs):
        """Indice de la fréquence la plus proche de l'abscisse px."""
        if not self.zone or len(freqs) < 2:
            return None
        g, _, pw, _ = self.zone
        f = self.x0 + (min(max(px, g), g + pw) - g) / pw * (self.x1 - self.x0)
        return int(np.abs(np.asarray(freqs) - f).argmin())


class Smith:
    def __init__(self):
        self.centre = None
        self.rayon = 1

    def dessiner(self, cr, w, h, gamma, reference=None, marqueur=None, couleur=(0.31, 0.76, 0.97)):
        cr.set_source_rgb(*FOND)
        cr.paint()
        rayon = max(10, min(w, h) / 2 - 30)
        cx, cy = w / 2, h / 2
        self.centre, self.rayon = (cx, cy), rayon
        P = lambda g: (cx + g.real * rayon, cy - g.imag * rayon)

        cr.save()
        cr.arc(cx, cy, rayon, 0, 2 * math.pi)
        cr.clip()
        cr.set_line_width(1)
        cr.set_source_rgb(*GRILLE)
        for r in (0.2, 0.5, 1, 2, 5):                      # cercles de résistance constante
            cr.arc(cx + r / (1 + r) * rayon, cy, rayon / (1 + r), 0, 2 * math.pi)
            cr.stroke()
        for x in (0.2, 0.5, 1, 2, 5):                      # arcs de réactance constante
            for s in (1, -1):
                cr.arc(cx + rayon, cy - s * rayon / x, rayon / x, 0, 2 * math.pi)
                cr.stroke()
        cr.move_to(cx - rayon, cy)
        cr.line_to(cx + rayon, cy)
        cr.stroke()
        cr.set_source_rgb(*GRILLE_FORTE)                   # cercle ROS 2
        cr.set_dash([5, 4])
        cr.arc(cx, cy, rayon / 3, 0, 2 * math.pi)
        cr.stroke()
        cr.set_dash([])
        for courbe, coul, epais, tirets in ((reference, REFERENCE, 1.4, [6, 4]), (gamma, couleur, 2, [])):
            if courbe is None or not len(courbe):
                continue
            cr.set_source_rgb(*coul)
            cr.set_line_width(epais)
            cr.set_dash(tirets)
            for i, g in enumerate(courbe):
                (cr.line_to if i else cr.move_to)(*P(g))
            cr.stroke()
        cr.set_dash([])
        cr.restore()

        cr.set_source_rgb(*GRILLE_FORTE)
        cr.set_line_width(1.5)
        cr.arc(cx, cy, rayon, 0, 2 * math.pi)
        cr.stroke()
        for r in (0, 0.2, 0.5, 1, 2, 5):
            x = cx + (r - 1) / (r + 1) * rayon
            _texte(cr, x + 3, cy - 4, rf.nombre(r * 50, 0), DISCRET, 10)
        for x in (0.2, 0.5, 1, 2, 5):
            for s in (1, -1):
                g = complex(1j * x * s - 1) / complex(1j * x * s + 1)
                px, py = P(g)
                _texte(cr, px + (px - cx) / rayon * 14, py + (py - cy) / rayon * 14 + 4,
                       ("+j" if s > 0 else "-j") + rf.nombre(x * 50, 0), DISCRET, 10, "c")
        _texte(cr, 10, 18, "Cercle pointillé : ROS 2", DISCRET, 11)
        if gamma is not None and marqueur is not None and 0 <= marqueur < len(gamma):
            px, py = P(complex(gamma[marqueur]))
            cr.set_source_rgb(*MARQUEUR)
            cr.arc(px, py, 5.5, 0, 2 * math.pi)
            cr.fill()

    def indice(self, px, py, gamma):
        if self.centre is None or gamma is None or not len(gamma):
            return None
        g = complex((px - self.centre[0]) / self.rayon, -(py - self.centre[1]) / self.rayon)
        return int(np.abs(np.asarray(gamma) - g).argmin())
