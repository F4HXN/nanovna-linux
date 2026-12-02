"""Dialogue avec le NanoVNA par son port série USB (invite « ch> »).

Commandes du NanoVNA-F V2 (firmware 0.6) : info, version, SN, vbat, sweep, scan, cal, save, recall,
capture, resume. Aucune dépendance graphique : testé par tests/test_appareil.py avec un faux port.
"""
import glob
import os
import re
import threading
import time

import numpy as np

from . import rf

INVITE = b"ch> "


class ErreurVNA(Exception):
    """Réponse inattendue du NanoVNA (la liaison, elle, fonctionne)."""


def trouver_port():
    """Port du NanoVNA : nom par identifiant USB, sinon le VID:PID STM32 habituel (0483:5740)."""
    for chemin in sorted(glob.glob("/dev/serial/by-id/*")):
        if "nanovna" in os.path.basename(chemin).lower():
            return chemin
    try:
        from serial.tools import list_ports
        for p in list_ports.comports():
            if (p.vid, p.pid) == (0x0483, 0x5740):
                return p.device
    except ImportError:
        pass
    return None


def lire_scan(lignes, s21):
    """Lignes « f re11 im11 [re21 im21] » → fréquences, S11, S21 (ou None)."""
    freqs, s11, s21v = [], [], []
    for ligne in lignes:
        champs = ligne.split()
        try:
            valeurs = [float(c) for c in champs]
        except ValueError:
            raise ErreurVNA(ligne.strip()) from None
        if len(valeurs) < (5 if s21 else 3):
            raise ErreurVNA(f"ligne incomplète : {ligne.strip()}")
        freqs.append(int(valeurs[0]))
        s11.append(complex(valeurs[1], valeurs[2]))
        if s21:
            s21v.append(complex(valeurs[3], valeurs[4]))
    return freqs, s11, (s21v if s21 else None)


class NanoVNA:
    def __init__(self, port, liaison=None):
        if liaison is None:
            import serial
            liaison = serial.Serial(port, 115200, timeout=0.5)
        self.ser = liaison
        self.port = port
        self.verrou = threading.Lock()
        self.ser.reset_input_buffer()
        self.ser.write(b"\r")
        self._jusqu_a_invite(3)
        self.infos = self._lire_infos()
        self.max_points = 201 if re.search(r"F[_ ]?V2", self.infos.get("modele", "")) else 101
        self.balayage_origine = self.balayage()

    # --- échanges de base -------------------------------------------------------------------
    def _jusqu_a_invite(self, delai):
        buf = bytearray()
        fin = time.monotonic() + delai
        while not buf.endswith(INVITE):
            if time.monotonic() > fin:
                raise ErreurVNA("le NanoVNA ne répond pas")
            bloc = self.ser.read(self.ser.in_waiting or 1)
            if bloc:
                buf += bloc
                fin = max(fin, time.monotonic() + 2)        # réponse en cours : on patiente
        return bytes(buf[:-len(INVITE)])

    def commande(self, texte, delai=5):
        """Envoie une commande, rend ses lignes de réponse (sans l'écho ni l'invite)."""
        with self.verrou:
            self.ser.reset_input_buffer()
            self.ser.write(texte.encode("ascii") + b"\r")
            brut = self._jusqu_a_invite(delai)
        lignes = brut.decode("ascii", "replace").replace("\r", "").split("\n")
        if lignes and lignes[0].strip() == texte.strip():
            lignes = lignes[1:]
        return [l for l in lignes if l.strip()]

    # --- informations -----------------------------------------------------------------------
    def _lire_infos(self):
        infos = {}
        for ligne in self.commande("info"):
            cle, _, valeur = ligne.partition(":")
            infos[cle.strip().lower()] = valeur.strip()
        out = {"modele": infos.get("model", "NanoVNA"), "plage_txt": infos.get("frequency", "")}
        out["version"] = (self.commande("version") or ["?"])[0].strip()
        try:
            out["sn"] = (self.commande("SN") or ["?"])[0].strip()
        except ErreurVNA:
            out["sn"] = "?"
        out["fmin"], out["fmax"] = 50_000, 3_000_000_000
        m = re.fullmatch(r"\s*(\S+)\s*~\s*(\S+)\s*", out["plage_txt"])
        if m:
            try:
                out["fmin"], out["fmax"] = rf.lire_frequence(m.group(1)), rf.lire_frequence(m.group(2))
            except ValueError:
                pass
        try:
            w, h = (self.commande("resolution") or ["800,480"])[0].split(",")
            out["ecran"] = (int(w), int(h))
        except (ValueError, ErreurVNA):
            out["ecran"] = (800, 480)
        return out

    def batterie_mv(self):
        m = re.search(r"(\d+)\s*mV", " ".join(self.commande("vbat")))
        return int(m.group(1)) if m else None

    def balayage(self):
        """Plage de l'appareil : (début, fin, points)."""
        champs = (self.commande("sweep") or [""])[0].split()
        if len(champs) < 3:
            raise ErreurVNA("plage de balayage illisible")
        return int(champs[0]), int(champs[1]), int(champs[2])

    def regler_balayage(self, debut, fin, points):
        self.commande(f"sweep {int(debut)} {int(fin)} {int(points)}")

    def restaurer(self):
        """Remet la plage trouvée au branchement (scan la modifie) et relance le balayage de l'écran."""
        self.regler_balayage(*self.balayage_origine)
        self.commande("resume")

    # --- mesures ----------------------------------------------------------------------------
    def mesurer(self, debut, fin, points, s21=False, progression=None):
        """Balayage de début à fin ; découpé en tranches si l'appareil limite le nombre de points."""
        cible = rf.grille(debut, fin, points)
        freqs, s11, s21v = [], [], []
        tranches = rf.segments(points, self.max_points)
        for k, (a, b) in enumerate(tranches):
            n = b - a
            lignes = self.commande(f"scan {cible[a]} {cible[b - 1]} {n} {7 if s21 else 3}", delai=5 + n * 0.1)
            f, x, y = lire_scan(lignes, s21)
            if len(f) != n:
                raise ErreurVNA(" ".join(lignes[:1]) or f"{len(f)} points reçus au lieu de {n}")
            freqs += f
            s11 += x
            if s21:
                s21v += y
            if progression:
                progression((k + 1) / len(tranches))
        return (np.array(freqs, dtype=np.int64), np.array(s11, dtype=complex),
                np.array(s21v, dtype=complex) if s21 else None)

    # --- calibration ------------------------------------------------------------------------
    def calibrer(self, etape):
        """etape : reset, open, short, load, thru, isoln, done, on, off."""
        if etape not in ("reset", "open", "short", "load", "thru", "isoln", "done", "on", "off"):
            raise ValueError(etape)
        return self.commande(f"cal {etape}", delai=20)

    def etat_calibration(self):
        return " ".join(self.commande("cal"))

    def enregistrer(self, emplacement):
        self.commande(f"save {int(emplacement)}", delai=10)

    def rappeler(self, emplacement):
        self.commande(f"recall {int(emplacement)}", delai=10)

    # --- écran ------------------------------------------------------------------------------
    def capture(self):
        """Copie d'écran : octets RGB (3 par pixel), largeur, hauteur. L'écran envoie du RGB565 petit-boutiste."""
        w, h = self.infos["ecran"]
        n = w * h * 2
        with self.verrou:
            self.ser.reset_input_buffer()
            self.ser.write(b"capture\r")
            echo = bytearray()
            fin = time.monotonic() + 5
            while not echo.endswith(b"\n"):
                if time.monotonic() > fin:
                    raise ErreurVNA("pas de réponse à la capture")
                echo += self.ser.read(1)
            pixels = bytearray()
            fin = time.monotonic() + 30
            while len(pixels) < n:
                if time.monotonic() > fin:
                    raise ErreurVNA(f"capture incomplète ({len(pixels)} octets sur {n})")
                pixels += self.ser.read(min(65536, n - len(pixels)))
            self._jusqu_a_invite(5)
        p = np.frombuffer(bytes(pixels), dtype="<u2").reshape(h, w).astype(np.uint32)
        rgb = np.dstack([((p >> 11) & 31) * 255 // 31, ((p >> 5) & 63) * 255 // 63, (p & 31) * 255 // 31])
        return rgb.astype(np.uint8).tobytes(), w, h

    def fermer(self):
        try:
            self.ser.close()
        except Exception:
            pass
