"""Búsqueda por nombre (la de @InfoCartas_bot), con los datos reales."""
import unittest

from contexto import bot


def codigos(nombre):
    resultados, _ = bot.obtener_carta(nombre, bot.cartas_por_nombre, bot.etapas)
    return [c["code"] for c in resultados or []]


class TestNormalize(unittest.TestCase):
    def test_quita_tildes_signos_y_mayusculas(self):
        self.assertEqual(bot.normalize("Telaraña Ágil!"), "telarana agil")
        self.assertEqual(bot.normalize("SP//dr"), "spdr")


class TestBusquedaPorNombre(unittest.TestCase):
    def test_sin_tildes_encuentra_con_tildes(self):
        self.assertIn("42020", codigos("bala de canon"))  # "Bala de Cañón"

    def test_mayusculas_y_guiones_dan_igual(self):
        self.assertEqual(codigos("SPIDER-MAN")[:2], codigos("spiderman")[:2])

    def test_carta_de_dos_caras_devuelve_ambas(self):
        resultado = codigos("spiderman")
        self.assertIn("01001a", resultado)
        self.assertIn("01001b", resultado)

    def test_sin_resultados(self):
        self.assertEqual(bot.obtener_carta("xyzzyqwerty", bot.cartas_por_nombre, bot.etapas), (None, False))

    def test_resultados_sin_repetir(self):
        for nombre in ("spider", "ataque", "a"):
            resultado = codigos(nombre)
            self.assertEqual(len(resultado), len(set(resultado)), nombre)


class TestEtapas(unittest.TestCase):
    def test_etapas_romanas(self):
        self.assertEqual(codigos("Rino I"), ["01094"])
        self.assertEqual(codigos("Rino II"), ["01095"])
        self.assertEqual(codigos("Klaw III"), ["01115"])

    def test_etapas_a_b(self):
        self.assertIn("45081a", codigos("Guerra A"))

    def test_forma_etapa_acepta_numeros_y_romanos(self):
        self.assertEqual(bot.forma_etapa(2), "II")
        self.assertEqual(bot.forma_etapa("2"), "II")
        self.assertEqual(bot.forma_etapa("ii"), "II")
        self.assertEqual(bot.forma_etapa(None), "")
        self.assertEqual(bot.forma_etapa("1A"), "1A")

    def test_titulo_con_etapa(self):
        self.assertEqual(bot.comprobar_villano(bot.cartas_por_codigo["01095"]), "Rino II")
        self.assertEqual(bot.comprobar_villano(bot.cartas_por_codigo["39012a"]), "Espiral I Fugada")


class TestCodigos(unittest.TestCase):
    def test_reimpresion_usa_el_original(self):
        self.assertEqual(bot.codigo_carta_duplicados("42015"), "17030")

    def test_codigo_inexistente_no_falla(self):
        self.assertEqual(bot.codigo_carta_duplicados("99999"), "99999")


if __name__ == "__main__":
    unittest.main()
