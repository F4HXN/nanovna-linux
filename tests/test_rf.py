import math
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from nanovna import appareil, rf  # noqa: E402


class FauxPort:
    """Imite le NanoVNA-F V2 : écho de la commande, réponse, invite « ch> »."""

    def __init__(self):
        self.sortie = bytearray()
        self.sweep = (100_000_000, 500_000_000, 101)
        self.commandes = []

    @property
    def in_waiting(self):
        return len(self.sortie)

    def reset_input_buffer(self):
        self.sortie.clear()

    def read(self, n=1):
        bloc = bytes(self.sortie[:n])
        del self.sortie[:n]
        return bloc

    def close(self):
        pass

    def write(self, data):
        cmd = data.decode().strip()
        self.commandes.append(cmd)
        rep = []
        mots = cmd.split()
        if not mots:
            pass
        elif mots[0] == "info":
            rep = ["Model:        NanoVNA-F_V2", "Frequency:    50k ~ 3GHz", "Build time:   x"]
        elif mots[0] == "version":
            rep = ["0.6.0"]
        elif mots[0] == "SN":
            rep = ["4A36"]
        elif mots[0] == "resolution":
            rep = ["800,480"]
        elif mots[0] == "vbat":
            rep = ["3997 mV"]
        elif mots[0] == "sweep":
            if len(mots) == 4:
                self.sweep = tuple(int(x) for x in mots[1:])
            else:
                rep = ["%d %d %d" % self.sweep]
        elif mots[0] == "scan":
            a, b, n, masque = (int(x) for x in mots[1:])
            if not 11 <= n <= 201:
                rep = ["sweep points exceeds range 11 -201"]
            else:
                self.sweep = (a, b, n)
                for i in range(n):
                    f = a + i * (b - a) // (n - 1)
                    g = (f / 1e9) * 0.5            # Γ réel qui croît avec la fréquence
                    rep.append(f"{f} {g:.6f} 0.000000" + (" 0.5 0.0" if masque & 4 else ""))
        self.sortie += (data.decode().rstrip("\r") + "\r\n").encode()
        self.sortie += "".join(l + "\r\n" for l in rep).encode() + appareil.INVITE


class TestRF(unittest.TestCase):
    def test_impedance_ros(self):
        self.assertAlmostEqual(complex(rf.impedance(0)), 50)
        self.assertAlmostEqual(float(rf.ros(0)), 1)
        self.assertAlmostEqual(float(rf.ros(1 / 3)), 2)
        self.assertTrue(math.isinf(float(rf.ros(1.0))))
        self.assertTrue(math.isinf(float(rf.ros(1.1))))      # hors calibration : pas de ROS négatif
        self.assertAlmostEqual(float(rf.s_db(0.1)), -20)
        self.assertAlmostEqual(complex(rf.impedance(1 / 3)), 100)

    def test_equivalent(self):
        f = 10e6
        kind, l = rf.equivalent(complex(50, 2 * math.pi * f * 1e-6), f)
        self.assertEqual(kind, "L")
        self.assertAlmostEqual(l, 1e-6)
        kind, c = rf.equivalent(complex(50, -1 / (2 * math.pi * f * 100e-12)), f)
        self.assertEqual(kind, "C")
        self.assertAlmostEqual(c, 100e-12)
        self.assertIsNone(rf.equivalent(50, f))

    def test_lire_frequence(self):
        self.assertEqual(rf.lire_frequence("7,1"), 7_100_000)
        self.assertEqual(rf.lire_frequence("145.5M"), 145_500_000)
        self.assertEqual(rf.lire_frequence("433 kHz"), 433_000)
        self.assertEqual(rf.lire_frequence("1,2 GHz"), 1_200_000_000)
        self.assertEqual(rf.lire_frequence("7100000"), 7_100_000)
        self.assertEqual(rf.lire_frequence("3GHz"), 3_000_000_000)
        with self.assertRaises(ValueError):
            rf.lire_frequence("abc")

    def test_segments(self):
        self.assertEqual(rf.segments(201, 201), [(0, 201)])
        for n in (202, 401, 801, 1001):
            t = rf.segments(n, 201)
            self.assertEqual(t[0][0], 0)
            self.assertEqual(t[-1][1], n)
            self.assertTrue(all(t[i][1] == t[i + 1][0] for i in range(len(t) - 1)))
            self.assertTrue(all(11 <= b - a <= 201 for a, b in t))

    def test_bande_ros(self):
        freqs = list(range(10))
        r = [5, 3, 1.9, 1.4, 1.1, 1.3, 1.8, 2.5, 4, 6]
        self.assertEqual(rf.bande_ros(freqs, r, 2), (2, 6, False))
        self.assertEqual(rf.bande_ros(freqs, r, 1.5), (3, 5, False))
        self.assertIsNone(rf.bande_ros(freqs, r, 1.05))
        self.assertEqual(rf.bande_ros(freqs, [1.2] * 10, 2), (0, 9, True))

    def test_formats(self):
        self.assertEqual(rf.si(1.2346e-9, "H"), "1,235 nH")
        self.assertEqual(rf.si(4.2e6, "Hz", 3), "4,20 MHz")
        self.assertEqual(rf.frequence_txt(145_500_000), "145,5000 MHz")
        self.assertEqual(rf.nombre(float("inf")), "∞")
        self.assertEqual(rf.graduations(0, 10, 5), [0, 2, 4, 6, 8, 10])

    def test_exports(self):
        t = rf.touchstone([1_000_000, 2_000_000], [0.1 + 0.2j, 0.3j])
        self.assertIn("# Hz S RI R 50", t)
        self.assertIn("1000000 0.1 0.2", t)
        t2 = rf.touchstone([1_000_000], [0.1], [0.5 - 0.5j])
        self.assertTrue(t2.splitlines()[-1].endswith("0.5 -0.5 0 0 0 0"))
        c = rf.csv([1_000_000], [1 / 3], [0.5]).splitlines()
        self.assertEqual(c[0].split(",")[3], "ros")
        self.assertEqual(c[1].split(",")[3], "2")


class TestAppareil(unittest.TestCase):
    def test_connexion_et_mesure_decoupee(self):
        port = FauxPort()
        v = appareil.NanoVNA("/dev/faux", liaison=port)
        self.assertEqual(v.infos["modele"], "NanoVNA-F_V2")
        self.assertEqual((v.infos["fmin"], v.infos["fmax"]), (50_000, 3_000_000_000))
        self.assertEqual(v.max_points, 201)
        self.assertEqual(v.balayage_origine, (100_000_000, 500_000_000, 101))
        self.assertEqual(v.batterie_mv(), 3997)
        f, s11, s21 = v.mesurer(1_000_000, 401_000_000, 401, s21=True)
        self.assertEqual(len(f), 401)
        self.assertEqual(f[0], 1_000_000)
        self.assertEqual(f[-1], 401_000_000)
        self.assertTrue(np.all(np.diff(f) > 0))
        self.assertEqual(sum(c.startswith("scan") for c in port.commandes), 2)
        self.assertAlmostEqual(s21[0], 0.5)
        v.restaurer()
        self.assertEqual(port.sweep, (100_000_000, 500_000_000, 101))

    def test_erreur_appareil(self):
        v = appareil.NanoVNA("/dev/faux", liaison=FauxPort())
        v.max_points = 1000                            # l'appareil refusera
        with self.assertRaises(appareil.ErreurVNA):
            v.mesurer(1_000_000, 2_000_000, 401)


if __name__ == "__main__":
    unittest.main()
