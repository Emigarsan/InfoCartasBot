"""Historial de imágenes con problemas (bot/live_update/historial_imagenes.py)."""
import json
import tempfile
import unittest
from pathlib import Path

from contexto import historial_imagenes as h


class TestHistorial(unittest.TestCase):
    def setUp(self):
        self.carpeta = tempfile.TemporaryDirectory()
        self.ruta = Path(self.carpeta.name) / "failed_cards.json"

    def tearDown(self):
        self.carpeta.cleanup()

    def test_archivo_inexistente_o_roto(self):
        self.assertEqual(h.cargar(self.ruta), {})
        self.ruta.write_text("{no es json", encoding="utf-8")
        self.assertEqual(h.cargar(self.ruta), {})

    def test_convierte_formato_antiguo(self):
        self.ruta.write_text(json.dumps({"01001": {"timestamp": "2026-05-04T14:23:45", "error": "HTTP 403"}}),
                             encoding="utf-8")
        entrada = h.cargar(self.ruta)["01001"]
        self.assertEqual((entrada["estado"], entrada["intentos"], entrada["ultimo_error"]), (h.ERROR, 1, "HTTP 403"))

    def test_guardar_y_cargar(self):
        hist = {}
        h.registrar_fallo(hist, "01001", h.ERROR, "HTTP 403")
        h.guardar(hist, self.ruta)
        self.assertEqual(h.cargar(self.ruta), hist)

    def test_intentos_seguidos_y_cambio_de_estado(self):
        hist = {}
        for _ in range(3):
            h.registrar_fallo(hist, "01001", h.ERROR, "HTTP 403")
        self.assertEqual(hist["01001"]["intentos"], 3)
        h.registrar_fallo(hist, "01001", h.ERROR_SUBIDA, "timeout")
        self.assertEqual((hist["01001"]["estado"], hist["01001"]["intentos"]), (h.ERROR_SUBIDA, 1))

    def test_exito_con_y_sin_filtro_de_estado(self):
        hist = {}
        h.registrar_fallo(hist, "01001", h.ERROR_SUBIDA, "x")
        self.assertFalse(h.registrar_exito(hist, "01001", solo_estados=h.ESTADOS_DE_DESCARGA))
        self.assertIn("01001", hist)
        self.assertTrue(h.registrar_exito(hist, "01001"))
        self.assertNotIn("01001", hist)

    def test_limpiar(self):
        hist = {}
        for codigo, estado in (("01001", h.ERROR), ("01002", h.IMAGEN_ROTA), ("99999", h.ERROR), ("01003", h.ERROR)):
            h.registrar_fallo(hist, codigo, estado, "x")
        quitados = h.limpiar(hist, codigos_validos=["01001", "01002", "01003"], codigos_con_imagen=["01001", "01002"])
        # 99999 ya no existe; 01001 ya tiene imagen; 01002 tiene imagen pero rota -> se queda
        self.assertEqual(sorted(quitados), ["01001", "99999"])
        self.assertEqual(sorted(hist), ["01002", "01003"])

    def test_repetidos_no_incluye_no_publicadas(self):
        hist = {}
        for _ in range(5):
            h.registrar_fallo(hist, "01001", h.NO_PUBLICADA, "HTTP 404")
            h.registrar_fallo(hist, "01002", h.ERROR, "HTTP 403")
        self.assertEqual(h.repetidos(hist), ["01002"])

    def test_resumen(self):
        self.assertIn("ninguna", h.resumen_corto({}))
        hist = {}
        for _ in range(3):
            h.registrar_fallo(hist, "01002", h.ERROR, "HTTP 403")
        resumen = h.resumen_corto(hist)
        self.assertIn("Fallan siempre", resumen)
        self.assertIn("01002", resumen)


if __name__ == "__main__":
    unittest.main()
