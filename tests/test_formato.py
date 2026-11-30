"""Conversión del formato de las cartas a HTML de Telegram y recorte de mensajes."""
import asyncio
import unittest

from contexto import bot


class TestMarkdownAHtml(unittest.TestCase):
    def test_negrita_y_cursiva(self):
        self.assertEqual(bot.markdown_a_html("*Acción* _(ataque)_"), "<b>Acción</b> <i>(ataque)</i>")

    def test_marcador_sin_cierre_llega_hasta_el_final(self):
        # Caso real de la carta 01127: falta el '_' de cierre
        self.assertEqual(bot.markdown_a_html("Klaw recibe +10. _(Cuando se derrote)"),
                         "Klaw recibe +10. <i>(Cuando se derrote)</i>")

    def test_sin_anidar_como_el_markdown_clasico(self):
        self.assertEqual(bot.markdown_a_html("*a _b_ c*"), "<b>a _b_ c</b>")

    def test_etiquetas_rotas_del_origen_son_negrita(self):
        # Casos reales: 56209 (<b/>), 27085 (</>), 04120 (<B>)
        self.assertEqual(bot.markdown_a_html("*Acción<b/>: elige"), "<b>Acción</b>: elige")
        self.assertEqual(bot.markdown_a_html("*Respuesta: </>después"), "<b>Respuesta: </b>después")
        self.assertEqual(bot.markdown_a_html("<B>Cuando se muestre:* Zola"), "<b>Cuando se muestre:</b> Zola")

    def test_separador_hr(self):
        self.assertEqual(bot.markdown_a_html("a<hr/>b"), f"a{bot.SEPARADOR_HR}b")

    def test_escapa_caracteres_html(self):
        self.assertEqual(bot.markdown_a_html("a < b & *c > d*"), "a &lt; b &amp; <b>c &gt; d</b>")

    def test_vacios(self):
        self.assertEqual(bot.markdown_a_html(None), "")
        self.assertEqual(bot.markdown_a_html(""), "")
        self.assertEqual(bot.markdown_a_html("**"), "")


class TestFichaCarta(unittest.TestCase):
    def test_escapa_el_nombre(self):
        ficha = asyncio.run(bot.generar_mensaje_carta({"code": "00001", "name": "A<B", "text": "x"}))
        self.assertTrue(ficha.startswith("<b>A&lt;B</b> (00001)"))

    def test_incluye_errata(self):
        ficha = asyncio.run(bot.generar_mensaje_carta({"code": "00001", "name": "A", "errata": "_cambio_"}))
        self.assertIn("<b>ERRATA:</b>\n<i>cambio</i>", ficha)


class TestRecortarTexto(unittest.TestCase):
    def test_texto_corto_no_cambia(self):
        self.assertEqual(bot.recortar_texto("hola"), "hola")

    def test_texto_largo_cabe_y_conserva_inicio_y_final(self):
        texto = "INICIO" + "x" * 10_000 + "FINAL"
        recortado = bot.recortar_texto(texto)
        self.assertLessEqual(len(recortado), bot.TELEGRAM_MAX_LEN)
        self.assertTrue(recortado.startswith("INICIO"))
        self.assertTrue(recortado.endswith("FINAL"))
        self.assertIn("recortado", recortado)


if __name__ == "__main__":
    unittest.main()
