"""Comprobaciones de los datos de bot/data/.

Si después de un /actualizar falla alguno de estos tests, lo más probable es que
los datos de origen hayan traído algo raro (no un fallo del código).
"""
import asyncio
import html
import re
import unittest
from html.parser import HTMLParser

from contexto import bot

# Límite de Telegram para el pie de foto (texto visible, sin etiquetas)
MAX_PIE_FOTO = 1024

# set_code que ya venían sin traducción en sets.json al escribir estos tests.
# Si aparece uno nuevo, el test avisa; para silenciarlo, añádelo aquí o
# completa sets.json (ver DECISIONES.md).
SETS_SIN_TRADUCCION_CONOCIDOS = {"aoa_basic_campaign", "s.h.i.e.l.d."}


class ValidadorHTML(HTMLParser):
    """Comprueba que solo hay <b>/<i> bien cerradas (lo que acepta Telegram sin error)."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.pila, self.errores = [], []

    def handle_starttag(self, tag, attrs):
        if tag not in ("b", "i"):
            self.errores.append(f"etiqueta no permitida <{tag}>")
        self.pila.append(tag)

    def handle_endtag(self, tag):
        if not self.pila or self.pila.pop() != tag:
            self.errores.append(f"cierre inesperado </{tag}>")

    def errores_de(self, texto):
        self.feed(texto)
        self.close()
        return self.errores + ([f"sin cerrar: {self.pila}"] if self.pila else [])


def texto_visible(ficha_html):
    return html.unescape(re.sub(r"<[^>]+>", "", ficha_html))


class TestIntegridadDatos(unittest.TestCase):
    def test_codigos_unicos(self):
        codigos = [c["code"] for c in bot.CARTAS]
        self.assertEqual(len(codigos), len(set(codigos)))

    def test_cartas_no_reimpresas_tienen_nombre(self):
        sin_nombre = [c["code"] for c in bot.CARTAS if "duplicate_of" not in c and not c.get("name")]
        self.assertEqual(sin_nombre, [])

    def test_reimpresiones_llevan_a_una_carta_con_nombre(self):
        rotas = []
        for carta in bot.CARTAS:
            if "duplicate_of" in carta:
                destino = bot.cartas_por_codigo.get(bot.codigo_carta_duplicados(carta["code"]))
                if not destino or not destino.get("name"):
                    rotas.append(carta["code"])
        self.assertEqual(rotas, [])

    def test_tipos_aspectos_y_packs_traducidos(self):
        for campo, traduccion in (("type_code", bot.trad_tipos), ("faction_code", bot.trad_aspecto),
                                  ("pack_code", bot.trad_packs)):
            faltan = {c[campo] for c in bot.CARTAS if campo in c and c[campo] not in traduccion}
            self.assertEqual(faltan, set(), campo)

    def test_sets_traducidos(self):
        faltan = {c["set_code"] for c in bot.CARTAS if "set_code" in c and c["set_code"] not in bot.trad_sets}
        self.assertEqual(faltan - SETS_SIN_TRADUCCION_CONOCIDOS, set())


class TestFichas(unittest.TestCase):
    """Todas las fichas deben poder enviarse a Telegram sin error."""

    @classmethod
    def setUpClass(cls):
        cls.fichas = {c["code"]: asyncio.run(bot.generar_mensaje_carta(c)) for c in bot.CARTAS if c.get("name")}

    def test_html_valido(self):
        malas = {codigo: errores for codigo, ficha in self.fichas.items()
                 if (errores := ValidadorHTML().errores_de(ficha))}
        self.assertEqual(malas, {})

    def test_caben_en_un_pie_de_foto(self):
        largas = {codigo: len(texto_visible(f)) for codigo, f in self.fichas.items()
                  if len(texto_visible(f)) > MAX_PIE_FOTO}
        # Si falla, esas cartas se enviarán como texto (sin imagen) por el respaldo del bot
        self.assertEqual(largas, {})


if __name__ == "__main__":
    unittest.main()
