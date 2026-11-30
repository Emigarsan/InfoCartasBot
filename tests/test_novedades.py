"""Aviso de cartas nuevas tras /actualizar."""
import asyncio
import os
import unittest
from unittest import mock

from contexto import BotFalso, bot

PACKS = {"core": "Caja básica", "nuevo": "Pack nuevo", "": ""}


def carta(codigo, pack="nuevo", **extra):
    return {"code": codigo, "name": f"Carta {codigo}", "pack_code": pack, **extra}


class TestDetectar(unittest.TestCase):
    def test_separa_nuevas_y_reimpresiones(self):
        cartas = [carta("1"), carta("2"), carta("3", duplicate_of="1"), carta("4")]
        nuevas, reimpresiones = bot.detectar_cartas_nuevas({"1"}, cartas)
        self.assertEqual([c["code"] for c in nuevas], ["2", "4"])
        self.assertEqual([c["code"] for c in reimpresiones], ["3"])


class TestTexto(unittest.TestCase):
    def test_agrupa_por_pack(self):
        texto = bot.texto_cartas_nuevas([carta("1", "core"), carta("2"), carta("3")], [carta("9")], PACKS)
        self.assertIn("Cartas nuevas: 3 (+1 reimpresiones)", texto)
        self.assertIn("📦 Caja básica (1)", texto)
        self.assertIn("📦 Pack nuevo (2)", texto)
        self.assertIn("• Carta 2 (2)", texto)

    def test_lista_larga_se_resume_por_pack(self):
        muchas = [carta(f"{i:05d}") for i in range(400)]
        texto = bot.texto_cartas_nuevas(muchas, [], PACKS)
        self.assertLessEqual(len(texto), bot.TELEGRAM_MAX_LEN)
        self.assertIn("Pack nuevo: 400 cartas", texto)


class TestAvisar(unittest.TestCase):
    def avisar(self, cartas, chat=None, bot_falso=None, antes=frozenset({"1"})):
        bot_falso = bot_falso or BotFalso()
        entorno = {"TELEGRAM_NEWS_CHAT_ID": chat} if chat else {}
        with mock.patch.dict(os.environ, entorno), mock.patch.object(bot, "CARTAS", cartas), \
                mock.patch.object(bot, "trad_packs", PACKS):
            if not chat:
                os.environ.pop("TELEGRAM_NEWS_CHAT_ID", None)
            linea = asyncio.run(bot.avisar_cartas_nuevas(bot_falso, set(antes)))
        return linea, bot_falso.enviados

    def test_sin_novedades(self):
        linea, enviados = self.avisar([carta("1")], chat="-100")
        self.assertIn("ninguna", linea)
        self.assertEqual(enviados, [])

    def test_sin_chat_configurado_no_publica(self):
        linea, enviados = self.avisar([carta("1"), carta("2")])
        self.assertIn("TELEGRAM_NEWS_CHAT_ID", linea)
        self.assertEqual(enviados, [])

    def test_publica_en_el_chat_configurado(self):
        linea, enviados = self.avisar([carta("1"), carta("2")], chat="-100123")
        self.assertEqual(enviados[0][0], -100123)
        self.assertIn("Carta 2", enviados[0][1])
        self.assertIn("Anunciadas", linea)

    def test_acepta_nombre_de_canal(self):
        _, enviados = self.avisar([carta("1"), carta("2")], chat="@micanal")
        self.assertEqual(enviados[0][0], "@micanal")

    def test_demasiadas_no_se_publican(self):
        cartas = [carta(f"{i:05d}") for i in range(bot.MAX_CARTAS_NUEVAS_ANUNCIABLES + 1)]
        linea, enviados = self.avisar(cartas, chat="-100", antes=frozenset())
        self.assertIn("NO se han anunciado", linea)
        self.assertEqual(enviados, [])

    def test_solo_reimpresiones_no_se_publican(self):
        linea, enviados = self.avisar([carta("1"), carta("2", duplicate_of="1")], chat="-100")
        self.assertIn("Solo hay reimpresiones", linea)
        self.assertEqual(enviados, [])

    def test_si_falla_el_envio_no_rompe(self):
        linea, _ = self.avisar([carta("1"), carta("2")], chat="-100", bot_falso=BotFalso(fallo=RuntimeError("sin permisos")))
        self.assertIn("No se pudieron anunciar", linea)


if __name__ == "__main__":
    unittest.main()
