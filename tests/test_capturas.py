"""Pruebas del guardado de capturas por cambio de escena y del borrado de analizadas."""
import os
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import capturas  # noqa: E402
from app.config import Config  # noqa: E402


def escena(valor, ruido=0):
    rng = np.random.default_rng(valor)
    img = np.full((360, 640, 3), valor, np.uint8)
    img[50:150, 50:250] = 255 - valor          # un "menú"
    if ruido:
        img = np.clip(img.astype(int) + rng.integers(-ruido, ruido, img.shape), 0, 255).astype(np.uint8)
    return img


class TestCapturas(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = os.path.join(self.tmp.name, "capturas")
        self.cfg = Config()
        self.eventos = []
        self.g = capturas.GuardadorCapturas(self.dir, lambda t, d: self.eventos.append((t, d)))
        self.t = 1000.0

    def tearDown(self):
        self.tmp.cleanup()

    def guardar(self, img, avanzar=11):
        self.t += avanzar
        with mock.patch("app.capturas.time.time", return_value=self.t):
            return self.g.procesar(img, self.cfg)

    def test_guarda_al_cambiar_la_escena_y_no_repite(self):
        self.assertIsNotNone(self.guardar(escena(40)))
        self.assertIsNone(self.guardar(escena(40, ruido=3)))       # misma escena con ruido
        self.assertIsNotNone(self.guardar(escena(160)))            # escena distinta
        self.assertEqual(self.g.capturas_sesion, 2)
        self.assertEqual(len(self.eventos), 2)
        self.assertEqual(self.eventos[0][0], "captura_guardada")

    def test_respeta_el_intervalo_minimo(self):
        self.assertIsNotNone(self.guardar(escena(40)))
        self.assertIsNone(self.guardar(escena(160), avanzar=3))    # cambió, pero pasaron 3 s

    def test_no_guarda_escena_vista_hace_poco(self):
        self.guardar(escena(40))
        self.guardar(escena(160))
        self.assertIsNone(self.guardar(escena(40)))                # A-B-A: la A ya estaba

    def test_desactivado_y_tope(self):
        self.cfg.guardar_capturas = False
        self.assertIsNone(self.guardar(escena(40)))
        self.cfg.guardar_capturas = True
        self.cfg.capturas_limite_gb = 0.0
        self.assertIsNone(self.guardar(escena(90)))

    def test_borrar_analizadas_solo_dentro_de_la_carpeta(self):
        ruta = self.guardar(escena(40))
        rel = os.path.relpath(ruta, self.dir).replace(os.sep, "/")
        afuera = os.path.join(self.tmp.name, "importante.jpg")
        open(afuera, "wb").write(b"x")
        with open(os.path.join(self.dir, "analizadas.txt"), "w") as f:
            f.write(rel + "\n../importante.jpg\n")
        self.assertEqual(capturas.borrar_analizadas(self.dir), 1)
        self.assertFalse(os.path.exists(ruta))
        self.assertTrue(os.path.exists(afuera))                    # nunca borra fuera de capturas/


if __name__ == "__main__":
    unittest.main()
