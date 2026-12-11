"""
Pruebas de la base de datos, las estadísticas por períodos y el registrador.

Ejecutar desde la carpeta del proyecto:
    py -m unittest discover -s tests -v
"""
import os
import sqlite3
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import base_datos, estadisticas  # noqa: E402
from app.base_datos import BaseDatos  # noqa: E402
from app.registrador import Registrador  # noqa: E402
from app.vision import Deteccion, ResultadoAnalisis  # noqa: E402

DEF_PESCA = estadisticas.cargar_definiciones()["pesca"]


def ev(ts, tipo, sesion=1):
    return {"id": 0, "ts": float(ts), "sesion_id": sesion, "tipo": tipo, "datos": {}}


class TestBaseDatos(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ruta = os.path.join(self.tmp.name, "datos", "eterspire.db")

    def tearDown(self):
        self.tmp.cleanup()

    def test_crea_esquema_y_tipos(self):
        bd = BaseDatos(self.ruta)
        self.assertEqual(bd.version_actual(), base_datos.VERSION_ESQUEMA)
        tipos = {r[0] for r in bd.conexion().execute("SELECT tipo FROM tipos_evento")}
        self.assertTrue(set(base_datos.TIPOS_BASE) <= tipos)

    def test_eventos_inmutables(self):
        bd = BaseDatos(self.ruta)
        s = bd.abrir_sesion()
        eid = bd.registrar_evento("spot_agotado", {"score": 0.9}, s)
        con = bd.conexion()
        with self.assertRaises(sqlite3.DatabaseError):
            con.execute("UPDATE eventos SET tipo = 'otro' WHERE id = ?", (eid,))
        con.rollback()
        with self.assertRaises(sqlite3.DatabaseError):
            con.execute("DELETE FROM eventos WHERE id = ?", (eid,))
        con.rollback()
        self.assertEqual(len(bd.eventos()), 1)

    def test_correccion_no_borra_el_original(self):
        bd = BaseDatos(self.ruta)
        eid = bd.registrar_evento("spot_agotado", None, bd.abrir_sesion())
        bd.corregir_evento(eid, "invalidar", "falso positivo")
        self.assertEqual(len(bd.eventos()), 0)
        self.assertEqual(len(bd.eventos(incluir_invalidados=True)), 1)

    def test_reabrir_conserva_datos_y_no_rehace_migraciones(self):
        bd = BaseDatos(self.ruta)
        bd.registrar_evento("spot_agotado", None, bd.abrir_sesion())
        bd.cerrar()
        bd2 = BaseDatos(self.ruta)
        self.assertEqual(len(bd2.eventos()), 1)
        n = bd2.conexion().execute("SELECT COUNT(*) FROM version_esquema").fetchone()[0]
        self.assertEqual(n, base_datos.VERSION_ESQUEMA)

    def test_migracion_nueva_hace_respaldo_y_conserva_datos(self):
        bd = BaseDatos(self.ruta)
        bd.registrar_evento("spot_agotado", None, bd.abrir_sesion())
        bd.cerrar()
        original = list(base_datos.MIGRACIONES)
        try:
            base_datos.MIGRACIONES.append((original[-1][0] + 1, "prueba", "CREATE TABLE prueba (x INTEGER);"))
            base_datos.VERSION_ESQUEMA = base_datos.MIGRACIONES[-1][0]
            bd2 = BaseDatos(self.ruta)
            self.assertEqual(len(bd2.eventos()), 1)
            respaldos = os.listdir(os.path.join(os.path.dirname(self.ruta), "respaldos"))
            self.assertTrue(any("antes_de_migrar" in r for r in respaldos))
            bd2.cerrar()
        finally:
            base_datos.MIGRACIONES[:] = original
            base_datos.VERSION_ESQUEMA = original[-1][0]

    def test_base_mas_nueva_no_se_toca(self):
        bd = BaseDatos(self.ruta)
        bd.conexion().execute("INSERT INTO version_esquema VALUES (999, 'futuro', 0, 'x')")
        bd.conexion().commit()
        bd.cerrar()
        with self.assertRaises(RuntimeError):
            BaseDatos(self.ruta)

    def test_tipo_nuevo_se_registra_solo(self):
        bd = BaseDatos(self.ruta)
        bd.registrar_evento("pez_pescado", {"pez": "trucha"}, bd.abrir_sesion())
        fila = bd.conexion().execute("SELECT categoria FROM tipos_evento WHERE tipo='pez_pescado'").fetchone()
        self.assertEqual(fila[0], "sin_categoria")


class TestPeriodos(unittest.TestCase):
    def test_unir_y_cortar_por_inactividad(self):
        inter = [(0, 10), (50, 60), (200, 210), (400, 400)]
        p = estadisticas.unir_en_periodos(inter, 120)
        # 0-60 y 200-210 están a 140 s: período nuevo. 400 está a 190 s: otro período.
        self.assertEqual([(x.inicio, x.fin) for x in p], [(0, 60), (200, 210), (400, 400)])

    def test_el_periodo_termina_en_la_ultima_senal(self):
        eventos = [ev(100, "interaccion_aparecio"), ev(400, "spot_agotado"), ev(405, "interaccion_desaparecio")]
        r = estadisticas.calcular(eventos, "pesca", DEF_PESCA, {1: {"id": 1, "fin": 2000}}, ahora=2000)
        self.assertEqual(len(r.periodos), 1)
        self.assertAlmostEqual(r.periodos[0].fin, 405)          # no 405 + 120
        self.assertAlmostEqual(r.tiempo_activo_s, 305)

    def test_otra_actividad_en_el_medio_no_cuenta(self):
        # pesca 1 h, 20 h haciendo otra cosa (sin eventos de pesca), pesca 30 min
        h = 3600
        eventos = [ev(0, "interaccion_aparecio"), ev(h, "spot_agotado"), ev(h + 1, "interaccion_desaparecio"),
                   ev(21 * h, "interaccion_aparecio"), ev(21.5 * h, "spot_agotado"),
                   ev(21.5 * h + 1, "interaccion_desaparecio")]
        r = estadisticas.calcular(eventos, "pesca", DEF_PESCA, {1: {"id": 1, "fin": 30 * h}}, ahora=30 * h)
        self.assertEqual(len(r.periodos), 2)
        self.assertAlmostEqual(r.tiempo_activo_s / h, 1.5, places=2)
        self.assertAlmostEqual(r.contadores["spots_agotados"]["por_hora"], round(2 / 1.5, 2))

    def test_duracion_de_spot_y_busqueda(self):
        eventos = [ev(0, "interaccion_aparecio"), ev(240, "spot_agotado"), ev(241, "interaccion_desaparecio"),
                   ev(300, "spot_aparecio"), ev(330, "interaccion_aparecio"), ev(600, "spot_agotado"),
                   ev(601, "interaccion_desaparecio"), ev(605, "spot_desaparecio")]
        r = estadisticas.calcular(eventos, "pesca", DEF_PESCA, {1: {"id": 1, "fin": 1000}}, ahora=1000)
        self.assertEqual(r.duraciones["duracion_de_un_spot"]["cantidad"], 2)
        self.assertAlmostEqual(r.duraciones["duracion_de_un_spot"]["promedio_s"], (240 + 270) / 2)
        self.assertAlmostEqual(r.duraciones["busqueda_de_spot_nuevo"]["promedio_s"], 90)

    def test_senal_abierta_en_sesion_cortada_usa_ultimo_latido(self):
        eventos = [ev(100, "interaccion_aparecio")]
        sesiones = {1: {"id": 1, "fin": None, "ultimo_latido": 160}}
        r = estadisticas.calcular(eventos, "pesca", DEF_PESCA, sesiones, ahora=99999)
        self.assertAlmostEqual(r.tiempo_activo_s, 60)

    def test_sesion_activa_cuenta_hasta_ahora(self):
        eventos = [ev(100, "interaccion_aparecio")]
        sesiones = {1: {"id": 1, "fin": None, "ultimo_latido": 110}}
        r = estadisticas.calcular(eventos, "pesca", DEF_PESCA, sesiones, ahora=200, sesion_activa=1)
        self.assertAlmostEqual(r.tiempo_activo_s, 100)
        self.assertTrue(r.en_curso)


def resultado(spot=False, f=False, agotado=False):
    r = ResultadoAnalisis()
    if spot:
        r.spots = [Deteccion("spot", "s.png", 90, 40, 20, 20, 0.95, 1.0)]
    if f:
        r.interaccion = Deteccion("interaccion", "f.png", 10, 10, 20, 20, 0.97, 1.0)
    if agotado:
        r.agotado = Deteccion("agotado", "a.png", 50, 50, 100, 20, 0.9, 1.0)
        r.agotado_confirmado = True
    return r


class TestRegistrador(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.bd = BaseDatos(os.path.join(self.tmp.name, "eterspire.db"))
        self.reg = Registrador(self.bd, frames_confirmacion=2)
        self.reg.iniciar()

    def tearDown(self):
        self.bd.cerrar()
        self.tmp.cleanup()

    def tipos(self):
        return [e["tipo"] for e in self.bd.eventos()]

    def test_flancos_confirmados_y_sin_ruido(self):
        secuencia = [resultado(spot=True)] * 3 + [resultado()] + [resultado(spot=True)] * 2 + \
                    [resultado(spot=True, f=True)] * 3 + [resultado(agotado=True)] * 2 + [resultado()] * 3
        for r in secuencia:
            self.reg.procesar(r, 200, 100)
        self.reg.detener()
        tipos = self.tipos()
        # el frame aislado sin spot NO genera desaparición
        self.assertEqual(tipos.count("spot_aparecio"), 1)
        self.assertEqual(tipos.count("interaccion_aparecio"), 1)
        self.assertEqual(tipos.count("spot_agotado"), 1)
        self.assertEqual(tipos[0], "monitor_iniciado")
        self.assertEqual(tipos[-1], "monitor_detenido")
        spot = next(e for e in self.bd.eventos() if e["tipo"] == "spot_aparecio")
        self.assertEqual(spot["datos"]["x"], 0.5)   # posición relativa (centro 100/200)

    def test_al_perder_la_ventana_se_cierran_las_senales(self):
        self.reg.ventana_encontrada("prueba", 200, 100)
        for _ in range(3):
            self.reg.procesar(resultado(spot=True, f=True), 200, 100)
        self.reg.ventana_perdida("minimizada")
        tipos = self.tipos()
        self.assertIn("spot_desaparecio", tipos)
        self.assertIn("interaccion_desaparecio", tipos)
        self.assertEqual(tipos[-1], "ventana_perdida")

    def test_resumen_hoy(self):
        r = self.reg.resumen_hoy(forzar=True)
        self.assertEqual(r["actividad"], "pesca")


if __name__ == "__main__":
    unittest.main()
