"""Manejadores del bot con Telegram simulado: permisos, búsqueda inline y avisos de error."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest import mock

from telegram.error import BadRequest, NetworkError

from contexto import ADMIN_ID, NO_ADMIN_ID, BotFalso, bot, update_comando, update_inline


def ejecutar(corrutina):
    return asyncio.run(corrutina)


class ConAdmins(unittest.TestCase):
    """El único admin es ADMIN_ID (sin depender de .env ni de bot/admin_ids.txt)."""

    def setUp(self):
        parche = mock.patch.object(bot, "cargar_admin_ids", return_value={ADMIN_ID})
        parche.start()
        self.addCleanup(parche.stop)
        bot.ERRORES_NOTIFICADOS.clear()


class TestSoloAdmin(ConAdmins):
    def test_rechaza_a_quien_no_es_admin(self):
        llamado = []

        @bot.solo_admin
        async def comando(update, context):
            llamado.append(True)

        update = update_comando("/x", user_id=NO_ADMIN_ID)
        ejecutar(comando(update, SimpleNamespace(args=[])))
        self.assertEqual(llamado, [])
        self.assertIn("No tienes permisos", update.message.respuestas[0].text)

    def test_deja_pasar_al_admin(self):
        llamado = []

        @bot.solo_admin
        async def comando(update, context):
            llamado.append(True)

        ejecutar(comando(update_comando("/x"), SimpleNamespace(args=[])))
        self.assertEqual(llamado, [True])

    def test_comandos_de_admin_protegidos(self):
        for comando in (bot.actualizar_servidor, bot.estado_actualizacion, bot.check_actualizacion,
                        bot.reprocesar, bot.fallidas, bot.verificar_imagenes):
            with self.subTest(comando=comando.__name__):
                update = update_comando("/x", user_id=NO_ADMIN_ID)
                ejecutar(comando(update, SimpleNamespace(args=[])))
                self.assertIn("No tienes permisos", update.message.respuestas[0].text)


class TestParsearCodigos(unittest.TestCase):
    def test_validos_invalidos_y_reimpresiones(self):
        validos, invalidos, redirigidos = bot.parsear_codigos(["50039,zzz", "42015", "50039"])
        self.assertEqual(validos, ["50039", "17030"])
        self.assertEqual(invalidos, ["zzz"])
        self.assertEqual(redirigidos, {"42015": "17030"})


class TestInline(ConAdmins):
    def contexto(self):
        return SimpleNamespace(bot=BotFalso())

    def test_codigo_inexistente_no_falla(self):
        update, consulta = update_inline("99999")
        ejecutar(bot.inline_query_handler(update, self.contexto()))
        self.assertEqual(consulta.respuestas, [])

    def test_busqueda_por_nombre(self):
        update, consulta = update_inline("klaw")
        ejecutar(bot.inline_query_handler(update, self.contexto()))
        self.assertTrue(any(r.id.startswith("01127_") for r in consulta.respuestas[0]))

    def test_imagen_rota_reintenta_sin_imagen_y_avisa(self):
        update, consulta = update_inline("50039", fallos=[BadRequest("Wrong file identifier/http url specified")])
        contexto = self.contexto()
        ejecutar(bot.inline_query_handler(update, contexto))
        tipos = [[type(r).__name__ for r in respuesta] for respuesta in consulta.respuestas]
        self.assertEqual(tipos, [["InlineQueryResultCachedPhoto"], ["InlineQueryResultArticle"]])
        self.assertEqual(len(contexto.bot.enviados), 1)
        self.assertIn("/verificar_imagenes 50039", contexto.bot.enviados[0][1])

    def test_consulta_caducada_no_reintenta_ni_avisa(self):
        update, consulta = update_inline("klaw", fallos=[BadRequest("Query is too old and response timeout expired")])
        contexto = self.contexto()
        ejecutar(bot.inline_query_handler(update, contexto))
        self.assertEqual(len(consulta.respuestas), 1)
        self.assertEqual(contexto.bot.enviados, [])


class TestErrorHandler(ConAdmins):
    def test_errores_de_red_no_avisan(self):
        contexto = SimpleNamespace(bot=BotFalso(), error=NetworkError("conexión perdida"))
        ejecutar(bot.error_handler(None, contexto))
        self.assertEqual(contexto.bot.enviados, [])

    def test_error_real_avisa_una_sola_vez(self):
        contexto = SimpleNamespace(bot=BotFalso(), error=KeyError("ejemplo"))
        ejecutar(bot.error_handler(None, contexto))
        ejecutar(bot.error_handler(None, contexto))
        self.assertEqual(len(contexto.bot.enviados), 1)
        self.assertIn("KeyError", contexto.bot.enviados[0][1])


if __name__ == "__main__":
    unittest.main()
