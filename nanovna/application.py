"""Fenêtre GTK4 : mesures du NanoVNA (ROS, pertes de retour, Smith, impédance, S21), marqueur,
calibration guidée, exports Touchstone / CSV / PNG et copie de l'écran de l'appareil."""
import json
import math
import os
import queue
import threading
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
import cairo  # noqa: E402
import numpy as np  # noqa: E402
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

from . import graphes, rf  # noqa: E402
from .appareil import ErreurVNA, NanoVNA, trouver_port  # noqa: E402

VERSION = "1.0"
REGLAGES = os.path.expanduser("~/.config/nanovna-linux/reglages.json")
POINTS = [51, 101, 201, 401, 801, 1001]
VUES = [("ros", "ROS"), ("rl", "Pertes de retour"), ("smith", "Smith"), ("z", "Impédance"), ("s21", "Transmission S21")]
PLAGES = [("Plage libre", None)] + [(f"Bande des {n}", (a, b)) for n, a, b in rf.BANDES] + [
    ("HF 1 – 30 MHz", (1_000_000, 30_000_000)), ("VHF/UHF 50 – 450 MHz", (50_000_000, 450_000_000)),
    ("Tout l'appareil", None)]
BLEU, VERT, ROUGE, VIOLET, ORANGE = (.31, .76, .97), (.51, .83, .48), (.94, .47, .42), (.80, .62, .95), (.98, .65, .35)

CSS = b"""
.panneau { padding: 14px; }
.titre-bloc { font-weight: bold; color: #8f99a6; font-size: 0.82em; letter-spacing: 1px; margin-top: 14px; }
.cle { color: #9aa3ad; }
.valeur { font-family: monospace; }
.ros-grand { font-size: 2.1em; font-weight: bold; color: #4fc3f7; }
.alerte { color: #f5a623; }
.etat { padding: 5px 12px; color: #9aa3ad; font-size: 0.92em; }
"""


def charger_reglages():
    try:
        with open(REGLAGES) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def enregistrer_reglages(r):
    os.makedirs(os.path.dirname(REGLAGES), exist_ok=True)
    tmp = REGLAGES + ".tmp"
    with open(tmp, "w") as f:
        json.dump(r, f, indent=1)
    os.replace(tmp, REGLAGES)


class Travail(threading.Thread):
    """Un seul fil parle au NanoVNA ; les résultats reviennent dans la boucle GTK."""

    def __init__(self):
        super().__init__(daemon=True)
        self.file = queue.Queue()

    def ajouter(self, fonction, rappel=None):
        self.file.put((fonction, rappel))

    def run(self):
        while True:
            tache = self.file.get()
            if tache is None:
                return
            fonction, rappel = tache
            try:
                res, err = fonction(), None
            except Exception as e:                      # rendu à la fenêtre, qui décide
                res, err = None, e
            if rappel:
                GLib.idle_add(lambda r=res, e=err, c=rappel: (c(r, e), False)[1])


class Fenetre(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="NanoVNA")
        self.set_default_size(1320, 820)
        self.vna = None
        self.connexion_en_cours = False
        self.occupe = False
        self.fermeture = False
        self.mesure = None            # {"freqs", "s11", "s21", "quand"}
        self.reference = None
        self.marqueur = None
        self.plage_cal = None
        self.etat_cal = ""
        self.reglages = charger_reglages()
        self.travail = Travail()
        self.travail.start()
        self.vues = {}
        self.cartesiens = {}
        self.smith = graphes.Smith()

        self._actions()
        self._construire()
        GLib.timeout_add_seconds(2, self._surveiller)
        GLib.timeout_add_seconds(30, self._lire_batterie)
        self._surveiller()
        self.connect("close-request", self._fermer)

    # --- interface ---------------------------------------------------------------------------
    def _construire(self):
        tete = Gtk.HeaderBar()
        self.set_titlebar(tete)
        self.b_mesurer = Gtk.Button(label="Mesurer", tooltip_text="Un balayage (Entrée)")
        self.b_mesurer.add_css_class("suggested-action")
        self.b_mesurer.connect("clicked", lambda *_: self.mesurer())
        self.b_continu = Gtk.ToggleButton(label="Continu", tooltip_text="Balayages à la suite")
        self.b_continu.connect("toggled", self._continu_bascule)
        self.b_figer = Gtk.Button(label="Figer la trace", tooltip_text="Garder la mesure en pointillé pour comparer")
        self.b_figer.connect("clicked", lambda *_: self._figer())
        tete.pack_start(self.b_mesurer)
        tete.pack_start(self.b_continu)
        tete.pack_start(self.b_figer)
        menu = Gio.Menu()
        s1 = Gio.Menu()
        s1.append("Calibration…", "win.calibration")
        s1.append("Copie de l'écran du NanoVNA…", "win.capture")
        menu.append_section(None, s1)
        s2 = Gio.Menu()
        s2.append("Exporter en Touchstone (.s1p / .s2p)…", "win.touchstone")
        s2.append("Exporter en CSV…", "win.csv")
        s2.append("Exporter le graphique en PNG…", "win.png")
        menu.append_section(None, s2)
        s3 = Gio.Menu()
        s3.append("Effacer la trace figée", "win.effacer")
        s3.append("À propos", "win.apropos")
        menu.append_section(None, s3)
        tete.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, tooltip_text="Menu"))

        corps = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.set_child(corps)
        defile = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        defile.set_size_request(320, -1)
        panneau = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        panneau.add_css_class("panneau")
        defile.set_child(panneau)
        corps.append(defile)
        corps.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))

        def titre(t):
            l = Gtk.Label(label=t.upper(), xalign=0)
            l.add_css_class("titre-bloc")
            panneau.append(l)

        titre("Appareil")
        self.l_appareil = Gtk.Label(label="Recherche du NanoVNA…", xalign=0, wrap=True)
        panneau.append(self.l_appareil)

        titre("Plage")
        self.d_plage = Gtk.DropDown.new_from_strings([n for n, _ in PLAGES])
        self.d_plage.connect("notify::selected", self._plage_choisie)
        panneau.append(self.d_plage)
        grille = Gtk.Grid(column_spacing=8, row_spacing=6)
        self.e_debut = Gtk.Entry(hexpand=True, tooltip_text="En MHz, ou avec unité : 433k, 1,2G")
        self.e_fin = Gtk.Entry(hexpand=True, tooltip_text="En MHz, ou avec unité : 433k, 1,2G")
        for e in (self.e_debut, self.e_fin):
            e.connect("activate", lambda *_: self.mesurer())
            e.connect("changed", lambda *_: self._plage_saisie())
        self.d_points = Gtk.DropDown.new_from_strings([str(p) for p in POINTS])
        for ligne, (cle, w) in enumerate((("Début (MHz)", self.e_debut), ("Fin (MHz)", self.e_fin),
                                          ("Points", self.d_points))):
            l = Gtk.Label(label=cle, xalign=0)
            l.add_css_class("cle")
            grille.attach(l, 0, ligne, 1, 1)
            grille.attach(w, 1, ligne, 1, 1)
        panneau.append(grille)
        self.c_s21 = Gtk.CheckButton(label="Mesurer aussi S21 (port 2)")
        panneau.append(self.c_s21)
        self.l_cal = Gtk.Label(xalign=0, wrap=True)
        panneau.append(self.l_cal)
        self.progression = Gtk.ProgressBar(margin_top=4)
        panneau.append(self.progression)

        titre("Marqueur")
        self.l_ros = Gtk.Label(label="ROS —", xalign=0)
        self.l_ros.add_css_class("ros-grand")
        panneau.append(self.l_ros)
        self.g_marq = Gtk.Grid(column_spacing=10, row_spacing=3)
        self.v_marq = {}
        for i, cle in enumerate(("Fréquence", "Pertes de retour", "Impédance", "|Z|", "Équivalent série",
                                 "Γ", "S21")):
            l = Gtk.Label(label=cle, xalign=0)
            l.add_css_class("cle")
            v = Gtk.Label(label="—", xalign=0, selectable=True)
            v.add_css_class("valeur")
            self.g_marq.attach(l, 0, i, 1, 1)
            self.g_marq.attach(v, 1, i, 1, 1)
            self.v_marq[cle] = v
        panneau.append(self.g_marq)
        aide = Gtk.Label(label="Clic ou glisser sur le graphique, flèches ← → (Maj : ×10).", xalign=0, wrap=True)
        aide.add_css_class("cle")
        panneau.append(aide)

        titre("Résumé")
        self.l_resume = Gtk.Label(label="—", xalign=0, wrap=True, selectable=True)
        self.l_resume.add_css_class("valeur")
        panneau.append(self.l_resume)

        droite = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
        corps.append(droite)
        self.pile = Gtk.Stack(vexpand=True, hexpand=True)
        bascule = Gtk.StackSwitcher(stack=self.pile, halign=Gtk.Align.CENTER, margin_top=8, margin_bottom=8)
        droite.append(bascule)
        droite.append(self.pile)
        for nom, texte in VUES:
            zone = Gtk.DrawingArea(hexpand=True, vexpand=True)
            zone.set_draw_func(self._dessiner, nom)
            glisse = Gtk.GestureDrag()
            glisse.connect("drag-begin", lambda g, x, y, n=nom: self._pointer(n, x, y))
            glisse.connect("drag-update", lambda g, dx, dy, n=nom: self._glisser(g, n, dx, dy))
            zone.add_controller(glisse)
            self.pile.add_titled(zone, nom, texte)
            self.vues[nom] = zone
            if nom != "smith":
                self.cartesiens[nom] = graphes.Cartesien()
        self.pile.connect("notify::visible-child", lambda *_: self._redessiner())
        self.l_etat = Gtk.Label(label="", xalign=0, ellipsize=3)
        self.l_etat.add_css_class("etat")
        droite.append(self.l_etat)

        touches = Gtk.EventControllerKey()
        touches.connect("key-pressed", self._touche)
        self.add_controller(touches)

        r = self.reglages
        self.e_debut.set_text(rf.nombre(r.get("debut", 1_000_000) / 1e6, 4).rstrip("0").rstrip(","))
        self.e_fin.set_text(rf.nombre(r.get("fin", 30_000_000) / 1e6, 4).rstrip("0").rstrip(","))
        self.d_points.set_selected(POINTS.index(r.get("points", 201)) if r.get("points", 201) in POINTS else 2)
        self.c_s21.set_active(bool(r.get("s21", False)))
        self._maj_boutons()

    def _actions(self):
        for nom, fonction in (("calibration", self._calibration), ("capture", self._capture),
                              ("touchstone", self._exporter_touchstone), ("csv", self._exporter_csv),
                              ("png", self._exporter_png), ("effacer", self._effacer_ref),
                              ("apropos", self._apropos)):
            a = Gio.SimpleAction.new(nom, None)
            a.connect("activate", lambda *_, f=fonction: f())
            self.add_action(a)

    def etat(self, texte):
        self.l_etat.set_text(texte)

    def _maj_boutons(self):
        ok = self.vna is not None
        self.b_mesurer.set_sensitive(ok and not self.occupe)
        self.b_continu.set_sensitive(ok)
        self.b_figer.set_sensitive(self.mesure is not None)
        for nom in ("calibration", "capture"):
            self.lookup_action(nom).set_enabled(ok)
        for nom in ("touchstone", "csv", "png"):
            self.lookup_action(nom).set_enabled(self.mesure is not None)
        self.lookup_action("effacer").set_enabled(self.reference is not None)

    # --- connexion ---------------------------------------------------------------------------
    def _surveiller(self):
        if self.fermeture:
            return False
        if self.vna and not os.path.exists(self.vna.port):
            self._deconnecter("NanoVNA débranché.")
        if self.vna is None and not self.connexion_en_cours:
            port = trouver_port()
            if port:
                self.connexion_en_cours = True
                self.etat(f"Connexion au NanoVNA ({port})…")
                self.travail.ajouter(lambda: NanoVNA(port), self._connecte)
            else:
                self.l_appareil.set_text("NanoVNA non branché : branchez-le en USB et allumez-le.")
        return True

    def _connecte(self, vna, err):
        self.connexion_en_cours = False
        if err:
            if isinstance(err, PermissionError):
                self.etat("Accès refusé au port série : l'utilisateur doit être dans le groupe dialout.")
            else:
                self.etat(f"Connexion impossible : {err}")
            return
        if self.fermeture:
            vna.fermer()
            return
        self.vna = vna
        i = vna.infos
        a, b, n = vna.balayage_origine
        self.plage_cal = (a, b)
        self.l_appareil.set_text(f"{i['modele']} · firmware {i['version']}\n"
                                 f"N° {i['sn']} · {rf.frequence_txt(i['fmin'])} à {rf.frequence_txt(i['fmax'])}\n"
                                 f"Balayage : {vna.max_points} points par passe")
        if "debut" not in self.reglages:                # premier lancement : la plage de l'appareil
            self.e_debut.set_text(self._mhz(a))
            self.e_fin.set_text(self._mhz(b))
        self.travail.ajouter(lambda: (vna.etat_calibration(), vna.batterie_mv()), self._infos_lues)
        self.etat(f"NanoVNA connecté sur {vna.port}.")
        self._maj_boutons()
        self.mesurer()

    def _infos_lues(self, res, err):
        if err or not self.vna:
            return
        self.etat_cal, mv = res
        self._maj_appareil(mv)
        self._maj_cal()

    def _maj_appareil(self, mv):
        texte = self.l_appareil.get_text().split("\nBatterie")[0]
        if mv:
            texte += f"\nBatterie : {rf.nombre(mv / 1000, 2)} V"
        self.l_appareil.set_text(texte)

    def _lire_batterie(self):
        if self.fermeture:
            return False
        if self.vna and not self.occupe:
            vna = self.vna
            self.travail.ajouter(vna.batterie_mv, lambda mv, e: (not e and self.vna) and self._maj_appareil(mv))
        return True

    def _deconnecter(self, message):
        if self.vna:
            vna = self.vna
            self.vna = None
            self.travail.ajouter(vna.fermer)
        self.occupe = False
        self.b_continu.set_active(False)
        self.progression.set_fraction(0)
        self.l_appareil.set_text("NanoVNA non branché.")
        self.etat(message)
        self._maj_boutons()

    def _erreur(self, err):
        if isinstance(err, OSError):                    # serial.SerialException en hérite
            self._deconnecter(f"Liaison perdue : {err}")
        elif isinstance(err, (ErreurVNA, ValueError)):
            self.etat(f"NanoVNA : {err}")
        else:
            self.etat(f"Erreur : {err!r}")

    # --- plage --------------------------------------------------------------------------------
    @staticmethod
    def _mhz(f):
        return rf.nombre(f / 1e6, 6).rstrip("0").rstrip(",")

    def _plage_choisie(self, *_):
        nom, plage = PLAGES[self.d_plage.get_selected()]
        if nom == "Tout l'appareil":
            i = self.vna.infos if self.vna else {"fmin": 50_000, "fmax": 3_000_000_000}
            plage = (i["fmin"], i["fmax"])
            a, b = plage
        elif plage is None:
            return
        elif nom.startswith("Bande"):
            a, b = rf.plage_bande(*plage)
        else:
            a, b = plage
        self._en_reglage = True
        self.e_debut.set_text(self._mhz(a))
        self.e_fin.set_text(self._mhz(b))
        self._en_reglage = False
        if self.vna and not self.occupe:
            self.mesurer()

    def _plage_saisie(self):
        if not getattr(self, "_en_reglage", False) and self.d_plage.get_selected() != 0:
            self.d_plage.set_selected(0)

    def _bande_affichee(self):
        nom, plage = PLAGES[self.d_plage.get_selected()]
        return plage if nom.startswith("Bande") else None

    def _lire_plage(self):
        a, b = rf.lire_frequence(self.e_debut.get_text()), rf.lire_frequence(self.e_fin.get_text())
        fmin, fmax = (self.vna.infos["fmin"], self.vna.infos["fmax"]) if self.vna else (50_000, 3_000_000_000)
        if not fmin <= a < b <= fmax:
            raise ValueError(f"plage de {rf.frequence_txt(fmin)} à {rf.frequence_txt(fmax)}, début avant la fin")
        return a, b, POINTS[self.d_points.get_selected()]

    def _maj_cal(self):
        if not self.plage_cal:
            self.l_cal.set_text("")
            return
        a, b = self.plage_cal
        etat = "calibré" if "cal'ed" in self.etat_cal or "cal’ed" in self.etat_cal else "non calibré"
        texte = f"Calibration de l'appareil : {self._mhz(a)} – {self._mhz(b)} MHz ({etat})"
        hors = False
        try:
            d, f, _ = self._lire_plage()
            hors = d < a or f > b
        except ValueError:
            pass
        if hors:
            texte += "\n⚠ Plage mesurée hors de la calibration : valeurs fausses. Calibrez sur cette plage (menu)."
        self.l_cal.set_text(texte)
        (self.l_cal.add_css_class if hors or etat != "calibré" else self.l_cal.remove_css_class)("alerte")

    # --- mesure -------------------------------------------------------------------------------
    def mesurer(self):
        if not self.vna or self.occupe:
            return False
        try:
            a, b, n = self._lire_plage()
        except ValueError as e:
            self.etat(f"Plage : {e}")
            self.b_continu.set_active(False)
            return False
        self.reglages.update(debut=a, fin=b, points=n, s21=self.c_s21.get_active())
        enregistrer_reglages(self.reglages)
        self._maj_cal()
        self.occupe = True
        self._maj_boutons()
        vna, s21 = self.vna, self.c_s21.get_active()
        self.progression.set_fraction(0.02)
        self._debut_mesure = time.monotonic()
        prog = lambda p: GLib.idle_add(lambda: (self.progression.set_fraction(p), False)[1])
        self.travail.ajouter(lambda: vna.mesurer(a, b, n, s21, prog), self._mesure_faite)
        return False

    def _mesure_faite(self, res, err):
        self.occupe = False
        if self.fermeture:
            return
        if err:
            self.progression.set_fraction(0)
            self.b_continu.set_active(False)
            self._maj_boutons()
            self._erreur(err)
            return
        freqs, s11, s21 = res
        ancien = self.mesure
        self.mesure = {"freqs": freqs, "s11": s11, "s21": s21, "quand": time.localtime()}
        if (self.marqueur is None or ancien is None or len(ancien["freqs"]) != len(freqs)
                or ancien["freqs"][0] != freqs[0] or ancien["freqs"][-1] != freqs[-1]):
            r = rf.ros(s11)
            self.marqueur = int(np.argmin(np.where(np.isfinite(r), r, np.inf)))
        duree = time.monotonic() - self._debut_mesure
        self.etat(f"Mesure de {len(freqs)} points en {rf.nombre(duree, 1)} s · "
                  f"{time.strftime('%H:%M:%S', self.mesure['quand'])}")
        self._maj_lectures()
        self._redessiner()
        self._maj_boutons()
        if self.b_continu.get_active():
            GLib.timeout_add(100, self.mesurer)

    def _continu_bascule(self, b):
        if b.get_active():
            self.mesurer()

    def _figer(self):
        if self.mesure:
            self.reference = dict(self.mesure)
            self.etat("Trace figée : elle reste en pointillé gris pour comparer.")
            self._redessiner()
            self._maj_boutons()

    def _effacer_ref(self):
        self.reference = None
        self._redessiner()
        self._maj_boutons()

    # --- lectures -----------------------------------------------------------------------------
    def _maj_lectures(self):
        m, i = self.mesure, self.marqueur
        if not m or i is None:
            return
        f, g = int(m["freqs"][i]), complex(m["s11"][i])
        z = complex(rf.impedance(g))
        r = float(rf.ros(g))
        self.l_ros.set_text(f"ROS {rf.nombre(r, 2)}")
        v = self.v_marq
        v["Fréquence"].set_text(rf.frequence_txt(f, 5))
        v["Pertes de retour"].set_text(f"{rf.nombre(-float(rf.s_db(g)), 1)} dB")
        if math.isfinite(z.real):
            v["Impédance"].set_text(f"{rf.nombre(z.real, 1)} {'+' if z.imag >= 0 else '−'} j{rf.nombre(abs(z.imag), 1)} Ω")
            v["|Z|"].set_text(f"{rf.nombre(abs(z), 1)} Ω")
        else:
            v["Impédance"].set_text("∞ (circuit ouvert)")
            v["|Z|"].set_text("∞")
        eq = rf.equivalent(z, f)
        v["Équivalent série"].set_text("résistance pure" if eq is None else
                                       f"bobine {rf.si(eq[1], 'H')}" if eq[0] == "L" else f"condensateur {rf.si(eq[1], 'F')}")
        v["Γ"].set_text(f"{rf.nombre(abs(g), 3)} ∠ {rf.nombre(float(rf.phase_deg(g)), 1)}°")
        if m["s21"] is not None:
            s = complex(m["s21"][i])
            v["S21"].set_text(f"{rf.nombre(float(rf.s_db(s)), 2)} dB ∠ {rf.nombre(float(rf.phase_deg(s)), 1)}°")
        else:
            v["S21"].set_text("non mesuré")
        self.l_resume.set_text(self._resume())

    def _resume(self):
        m = self.mesure
        freqs, s11 = m["freqs"], m["s11"]
        r = rf.ros(s11)
        fin = np.isfinite(r)
        if not fin.any():
            return "ROS infini partout : rien de branché, ou mesure hors calibration."
        i = int(np.argmin(np.where(fin, r, np.inf)))
        lignes = [f"ROS mini {rf.nombre(r[i], 2)} à {rf.frequence_txt(freqs[i])}"]
        if r[i] > 20:
            lignes.append("Rien de branché, ou circuit ouvert / court-circuit ?")
        for seuil in (1.5, 2.0):
            bande = rf.bande_ros(freqs, r, seuil)
            if bande:
                a, b, bord = bande
                lignes.append(f"ROS ≤ {rf.nombre(seuil, 1)} : {rf.frequence_txt(a)} – {rf.frequence_txt(b)}"
                              f" ({rf.si(b - a, 'Hz', 3)}{', au-delà de la plage' if bord else ''})")
            else:
                lignes.append(f"ROS ≤ {rf.nombre(seuil, 1)} : jamais")
        z = rf.impedance(s11)
        x = z.imag
        res = []
        for k in range(len(x) - 1):
            if np.isfinite(x[k]) and np.isfinite(x[k + 1]) and x[k] * x[k + 1] < 0 and abs(s11[k]) < 0.95:
                t = x[k] / (x[k] - x[k + 1])
                res.append((freqs[k] + t * (freqs[k + 1] - freqs[k]), z.real[k] + t * (z.real[k + 1] - z.real[k])))
        groupes = []                                    # le bruit fait osciller X autour de 0 : un seul passage
        for f, R in res:
            if groupes and f - groupes[-1][-1][0] < (freqs[-1] - freqs[0]) * 0.02:
                groupes[-1].append((f, R))
            else:
                groupes.append([(f, R)])
        res = [(sum(f for f, _ in g) / len(g), sum(R for _, R in g) / len(g)) for g in groupes]
        if res:
            lignes.append("Résonance (X = 0) :")
            lignes += [f"  {rf.frequence_txt(f)}, R = {rf.nombre(R, 1)} Ω" for f, R in res[:4]]
        return "\n".join(lignes)

    # --- dessin -------------------------------------------------------------------------------
    def _redessiner(self):
        nom = self.pile.get_visible_child_name()
        if nom in self.vues:
            self.vues[nom].queue_draw()

    def _dessiner(self, zone, cr, w, h, nom):
        self._dessiner_dans(cr, w, h, nom)

    def _dessiner_dans(self, cr, w, h, nom):
        m = self.mesure
        if not m:
            graphes.vide(cr, w, h, "Aucune mesure : branchez le NanoVNA, puis « Mesurer »." if not self.vna
                         else "Mesure en cours…")
            return
        ref = self.reference if self.reference and np.array_equal(self.reference["freqs"], m["freqs"]) else None
        freqs, s11, i = m["freqs"], m["s11"], self.marqueur
        bande = self._bande_affichee()
        titre = f"{len(freqs)} points · {time.strftime('%d/%m/%Y %H:%M:%S', m['quand'])}"
        if nom == "smith":
            self.smith.dessiner(cr, w, h, s11, ref["s11"] if ref else None, i)
            return
        c = self.cartesiens[nom]
        if nom == "ros":
            y = rf.ros(s11)
            haut = np.nanmax(np.where(np.isfinite(y), y, np.nan)) if np.isfinite(y).any() else 10
            ymax = next(v for v in (2, 3, 5, 10, 20) if v >= min(haut * 1.05, 20))
            courbes = [graphes.Courbe(y, BLEU, "ROS")]
            if ref:
                courbes.insert(0, graphes.Courbe(rf.ros(ref["s11"]), graphes.REFERENCE, "figée", True))
            c.dessiner(cr, w, h, freqs, courbes, unite="ROS", ymin=1, ymax=ymax, bande=bande, marqueur=i,
                       seuils=(1.5, 2), titre=titre)
        elif nom == "rl":
            y = rf.s_db(s11)
            bas = np.nanmin(np.where(np.isfinite(y), y, np.nan)) if np.isfinite(y).any() else -40
            ymin = max(-80, min(-20, math.floor(bas / 5) * 5))
            ymax = max(0, math.ceil(np.nanmax(np.where(np.isfinite(y), y, np.nan)) if np.isfinite(y).any() else 0))
            courbes = [graphes.Courbe(y, VERT, "S11 (dB)")]
            if ref:
                courbes.insert(0, graphes.Courbe(rf.s_db(ref["s11"]), graphes.REFERENCE, "figée", True))
            c.dessiner(cr, w, h, freqs, courbes, unite="dB", ymin=ymin, ymax=ymax, bande=bande, marqueur=i,
                       seuils=(-9.54, -14), titre=titre)
        elif nom == "z":
            z = rf.impedance(s11)
            z[np.abs(s11) >= 0.98] = np.nan              # |Γ| ≈ 1 : impédance noyée dans le bruit
            if not np.isfinite(z).any():
                graphes.vide(cr, w, h, "Impédance non mesurable : |Γ| ≈ 1 partout (rien de branché ?).")
                return
            series = [z.real, z.imag, np.abs(z)]
            ok = np.concatenate([s[np.isfinite(s)] for s in series])
            if ok.size:
                lo, hi = np.percentile(ok, 1), np.percentile(ok, 99)
                lo, hi = max(-1000, min(lo, 0)), min(2000, max(hi, 60))
            else:
                lo, hi = -100, 200
            marge = (hi - lo) * 0.06
            c.dessiner(cr, w, h, freqs, [graphes.Courbe(z.real, BLEU, "R"), graphes.Courbe(z.imag, ROUGE, "X"),
                                         graphes.Courbe(np.abs(z), VIOLET, "|Z|")],
                       unite="Ω", ymin=lo - marge, ymax=hi + marge, bande=bande, marqueur=i, seuils=(0, 50),
                       titre=titre)
        elif nom == "s21":
            if m["s21"] is None:
                graphes.vide(cr, w, h, "Cochez « Mesurer aussi S21 » et reliez le port 2, puis mesurez.")
                return
            y = rf.s_db(m["s21"])
            fin = y[np.isfinite(y)]
            lo = max(-120, math.floor((fin.min() if fin.size else -60) / 10) * 10 - 5)
            hi = max(5, math.ceil((fin.max() if fin.size else 0) / 10) * 10 + 5)
            courbes = [graphes.Courbe(y, ORANGE, "S21 (dB)")]
            if ref and ref["s21"] is not None:
                courbes.insert(0, graphes.Courbe(rf.s_db(ref["s21"]), graphes.REFERENCE, "figée", True))
            c.dessiner(cr, w, h, freqs, courbes, unite="dB", ymin=lo, ymax=hi, bande=bande, marqueur=i,
                       seuils=(-3,), titre=titre)

    def _pointer(self, nom, x, y):
        self._origine_glisse = (x, y)
        self._placer(nom, x, y)

    def _glisser(self, geste, nom, dx, dy):
        x0, y0 = self._origine_glisse
        self._placer(nom, x0 + dx, y0 + dy)

    def _placer(self, nom, x, y):
        if not self.mesure:
            return
        if nom == "smith":
            i = self.smith.indice(x, y, self.mesure["s11"])
        else:
            i = self.cartesiens[nom].indice(x, self.mesure["freqs"])
        if i is not None:
            self.marqueur = i
            self._maj_lectures()
            self._redessiner()

    def _touche(self, ctrl, keyval, code, etat):
        if not self.mesure or self.marqueur is None:
            return False
        pas = 10 if etat & Gdk.ModifierType.SHIFT_MASK else 1
        if keyval in (Gdk.KEY_Left, Gdk.KEY_Right):
            n = len(self.mesure["freqs"])
            self.marqueur = min(n - 1, max(0, self.marqueur + (pas if keyval == Gdk.KEY_Right else -pas)))
            self._maj_lectures()
            self._redessiner()
            return True
        return False

    # --- exports ------------------------------------------------------------------------------
    def _nom_fichier(self, ext):
        m = self.mesure
        centre = (m["freqs"][0] + m["freqs"][-1]) / 2
        return f"nanovna-{self._mhz(centre).replace(',', '.')}MHz-{time.strftime('%Y%m%d-%H%M%S', m['quand'])}.{ext}"

    def _choisir_fichier(self, nom, ecrire):
        d = Gtk.FileDialog(initial_name=nom, modal=True)
        dossier = self.reglages.get("dossier_export")
        if dossier and os.path.isdir(dossier):
            d.set_initial_folder(Gio.File.new_for_path(dossier))

        def fini(dialogue, resultat):
            try:
                fichier = dialogue.save_finish(resultat)
            except GLib.Error:
                return                                  # annulé
            chemin = fichier.get_path()
            try:
                ecrire(chemin)
            except OSError as e:
                self.etat(f"Écriture impossible : {e}")
                return
            self.reglages["dossier_export"] = os.path.dirname(chemin)
            enregistrer_reglages(self.reglages)
            self.etat(f"Enregistré : {chemin}")

        d.save(self, None, fini)

    def _exporter_touchstone(self):
        m = self.mesure
        if not m:
            return
        ext = "s2p" if m["s21"] is not None else "s1p"
        texte = rf.touchstone(m["freqs"], m["s11"], m["s21"],
                              commentaire=f"{self.vna.infos['modele'] if self.vna else 'NanoVNA'} "
                                          f"{time.strftime('%Y-%m-%d %H:%M:%S', m['quand'])}")
        self._choisir_fichier(self._nom_fichier(ext), lambda p: open(p, "w").write(texte))

    def _exporter_csv(self):
        m = self.mesure
        if m:
            texte = rf.csv(m["freqs"], m["s11"], m["s21"])
            self._choisir_fichier(self._nom_fichier("csv"), lambda p: open(p, "w").write(texte))

    def _exporter_png(self):
        if not self.mesure:
            return
        nom = self.pile.get_visible_child_name()

        def ecrire(chemin):
            surface = cairo.ImageSurface(cairo.FORMAT_RGB24, 1400, 820 if nom != "smith" else 1000)
            cr = cairo.Context(surface)
            self._dessiner_dans(cr, surface.get_width(), surface.get_height(), nom)
            surface.write_to_png(chemin)
            self._redessiner()                          # la zone cliquable reprend les dimensions de la fenêtre

        self._choisir_fichier(self._nom_fichier("png").replace("nanovna-", f"nanovna-{nom}-"), ecrire)

    # --- copie d'écran ------------------------------------------------------------------------
    def _capture(self):
        if not self.vna:
            return
        self.b_continu.set_active(False)
        self.etat("Copie de l'écran du NanoVNA…")
        self.travail.ajouter(self.vna.capture, self._capture_faite)

    def _capture_faite(self, res, err):
        if err:
            self._erreur(err)
            return
        rgb, w, h = res
        texture = Gdk.MemoryTexture.new(w, h, Gdk.MemoryFormat.R8G8B8, GLib.Bytes.new(rgb), w * 3)
        fen = Gtk.Window(title="Écran du NanoVNA", transient_for=self, default_width=w, default_height=h + 40)
        tete = Gtk.HeaderBar()
        b = Gtk.Button(label="Enregistrer en PNG")
        b.add_css_class("suggested-action")
        b.connect("clicked", lambda *_: self._choisir_fichier(
            f"nanovna-ecran-{time.strftime('%Y%m%d-%H%M%S')}.png", lambda p: texture.save_to_png(p)))
        tete.pack_start(b)
        fen.set_titlebar(tete)
        fen.set_child(Gtk.Picture.new_for_paintable(texture))
        fen.present()
        self.etat("Copie de l'écran reçue.")

    # --- calibration --------------------------------------------------------------------------
    def _calibration(self):
        if not self.vna:
            return
        try:
            a, b, n = self._lire_plage()
        except ValueError as e:
            self.etat(f"Plage : {e}")
            return
        self.b_continu.set_active(False)
        n = min(n, self.vna.max_points)
        Calibration(self, a, b, n).present()

    def calibration_finie(self, a, b, n):
        if self.vna:
            self.plage_cal = (a, b)
            self.vna.balayage_origine = (a, b, n)       # à la fermeture, l'appareil garde cette plage
            self.etat_cal = "cal'ed"
            self._maj_cal()
            self.mesurer()

    def _apropos(self):
        Gtk.AboutDialog(transient_for=self, modal=True, program_name="NanoVNA", version=VERSION,
                        comments="Mesures d'antennes et de circuits avec le NanoVNA, pour Ubuntu.\nF4HXN",
                        logo_icon_name="nanovna-linux").present()

    # --- fermeture ----------------------------------------------------------------------------
    def _fermer(self, *_):
        self.fermeture = True
        self.b_continu.set_active(False)
        if self.vna:
            vna = self.vna
            self.vna = None

            def rendre():
                try:
                    vna.restaurer()                     # l'écran de l'appareil retrouve sa plage
                finally:
                    vna.fermer()
            self.travail.ajouter(rendre)
        self.travail.file.put(None)
        self.travail.join(timeout=15)
        return False


class Calibration(Gtk.Window):
    """Calibration guidée : ouvert, court-circuit, charge, (liaison), puis enregistrement."""

    ETAPES = [("reset", "1. Commencer", "Règle l'appareil sur la plage et efface la calibration en cours."),
              ("open", "2. Circuit ouvert", "Rien de branché au bout du câble (ou l'étalon OPEN)."),
              ("short", "3. Court-circuit", "Étalon SHORT au bout du câble."),
              ("load", "4. Charge 50 Ω", "Étalon LOAD au bout du câble."),
              ("thru", "5. Liaison port 1 → port 2", "Facultatif, pour S21 : câble entre les deux ports."),
              ("done", "6. Terminer", "Calcule et applique la calibration.")]

    def __init__(self, parent, a, b, n):
        super().__init__(title="Calibration", transient_for=parent, modal=True, default_width=560)
        self.parent, self.a, self.b, self.n = parent, a, b, n
        boite = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=16, margin_bottom=16,
                        margin_start=16, margin_end=16)
        self.set_child(boite)
        boite.append(Gtk.Label(xalign=0, wrap=True, label=(
            f"Plage : {parent._mhz(a)} – {parent._mhz(b)} MHz, {n} points.\n"
            "Branchez chaque étalon sur le port 1, au bout du câble qui servira aux mesures, "
            "puis cliquez sur l'étape. Attendez la coche avant de passer à la suivante.")))
        self.boutons, self.coches = {}, {}
        grille = Gtk.Grid(column_spacing=12, row_spacing=8)
        for ligne, (cle, texte, aide) in enumerate(self.ETAPES):
            bt = Gtk.Button(label=texte)
            bt.connect("clicked", lambda *_, c=cle: self._etape(c))
            coche = Gtk.Label(label="", width_chars=2)
            l = Gtk.Label(label=aide, xalign=0, wrap=True, hexpand=True)
            l.add_css_class("cle")
            grille.attach(bt, 0, ligne, 1, 1)
            grille.attach(coche, 1, ligne, 1, 1)
            grille.attach(l, 2, ligne, 1, 1)
            self.boutons[cle], self.coches[cle] = bt, coche
        boite.append(grille)
        bas = Gtk.Box(spacing=8)
        bas.append(Gtk.Label(label="Enregistrer dans l'emplacement"))
        self.emplacement = Gtk.SpinButton.new_with_range(0, 4, 1)
        bas.append(self.emplacement)
        self.b_save = Gtk.Button(label="Enregistrer")
        self.b_save.connect("clicked", lambda *_: self._enregistrer())
        bas.append(self.b_save)
        boite.append(bas)
        note = Gtk.Label(xalign=0, wrap=True, label="L'emplacement 0 est en général rechargé à l'allumage. "
                                                    "Sans enregistrement, la calibration est perdue à l'extinction.")
        note.add_css_class("cle")
        boite.append(note)
        self.l_etat = Gtk.Label(xalign=0, wrap=True)
        boite.append(self.l_etat)
        self.faites = set()
        self._maj()

    def _maj(self, en_cours=False):
        ordre = [c for c, _, _ in self.ETAPES]
        for c in ordre:
            if en_cours:
                ok = False
            elif c == "reset":
                ok = True
            elif c == "thru":
                ok = {"open", "short", "load"} <= self.faites
            elif c == "done":
                ok = {"open", "short", "load"} <= self.faites and "done" not in self.faites
            else:
                ok = "reset" in self.faites and "done" not in self.faites
            self.boutons[c].set_sensitive(ok)
        self.b_save.set_sensitive(not en_cours and "done" in self.faites)

    def _etape(self, cle):
        vna = self.parent.vna
        if not vna:
            self.l_etat.set_text("NanoVNA débranché.")
            return
        a, b, n = self.a, self.b, self.n

        def faire():
            if cle == "reset":
                vna.regler_balayage(a, b, n)
                vna.commande("resume")
                time.sleep(1.5)                         # un balayage complet sur la nouvelle plage
                return vna.calibrer("reset")
            time.sleep(0.8)                             # le balayage en cours voit l'étalon branché
            return vna.calibrer(cle)

        self.l_etat.set_text("Mesure de l'étalon…")
        self._maj(en_cours=True)
        self.parent.travail.ajouter(faire, lambda r, e: self._fait(cle, e))

    def _fait(self, cle, err):
        if err:
            self.l_etat.set_text(f"Échec : {err}")
        else:
            if cle == "reset":
                self.faites = set()
                for c in self.coches.values():
                    c.set_text("")
                self.parent.etat_cal = ""               # l'appareil n'a plus de calibration
                self.parent._maj_cal()
            self.faites.add(cle)
            self.coches[cle].set_text("✓")
            self.l_etat.set_text("Calibration appliquée. Enregistrez-la pour la garder." if cle == "done" else "Fait.")
            if cle == "done":
                self.parent.calibration_finie(self.a, self.b, self.n)
        self._maj()

    def _enregistrer(self):
        vna = self.parent.vna
        if not vna:
            return
        n = int(self.emplacement.get_value())
        self._maj(en_cours=True)
        self.parent.travail.ajouter(lambda: vna.enregistrer(n), lambda r, e: self._enregistre(n, e))

    def _enregistre(self, n, err):
        self.l_etat.set_text(f"Échec : {err}" if err else f"Calibration enregistrée dans l'emplacement {n}.")
        self._maj()


class Application(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="fr.f4hxn.NanoVNA", flags=Gio.ApplicationFlags.DEFAULT_FLAGS)

    def do_startup(self):
        Gtk.Application.do_startup(self)
        theme = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
        theme.add_search_path(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data"))
        Gtk.Window.set_default_icon_name("nanovna-linux")
        Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", True)
        css = Gtk.CssProvider()
        css.load_from_data(CSS, -1) if Gtk.get_minor_version() < 12 else css.load_from_bytes(GLib.Bytes.new(CSS))
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def do_activate(self):
        fen = self.get_active_window() or Fenetre(self)
        fen.present()
        import signal                                   # Ctrl+C ou kill : on rend sa plage à l'appareil
        for sig in (signal.SIGINT, signal.SIGTERM):
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, lambda f=fen: (f.close(), False)[1])


def main():
    import sys
    return Application().run(sys.argv)
