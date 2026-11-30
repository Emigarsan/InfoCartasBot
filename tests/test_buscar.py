"""Comando /buscar: filtros, errores y paginación."""
import asyncio
import unittest
from types import SimpleNamespace

from contexto import bot, update_comando


def filtrar(texto):
    return bot.filtrar_cartas(texto)[0]


class TestParsearFiltros(unittest.TestCase):
    def test_basico(self):
        self.assertEqual(bot.parsear_filtros("tipo=aliado, coste<=2"),
                         [("tipo", "=", "aliado"), ("coste", "<=", "2")])

    def test_espacios_simbolos_y_alias(self):
        self.assertEqual(bot.parsear_filtros(" Ataque ≥ 3 ,, rasgos = vengador "),
                         [("atq", ">=", "3"), ("rasgo", "=", "vengador")])

    def test_errores(self):
        for texto in ("color=rojo", "tipo=", "basura", "aspecto<justicia", ""):
            with self.subTest(texto=texto), self.assertRaises(bot.ErrorFiltro):
                bot.parsear_filtros(texto)


class TestFiltrarCartas(unittest.TestCase):
    def test_sin_tildes_ni_mayusculas(self):
        self.assertEqual(filtrar("aspecto=PROTECCIÓN"), filtrar("aspecto=proteccion"))
        self.assertTrue(filtrar("aspecto=proteccion"))

    def test_parte_del_nombre(self):
        tipos = {c.get("type_code") for c in filtrar("tipo=plan")}
        self.assertGreater(len(tipos), 1)  # plan principal, secundario...

    def test_exacto_tiene_prioridad_sobre_parcial(self):
        sets = {bot.trad_sets[c["set_code"]] for c in filtrar("set=sp//dr")}
        self.assertEqual(sets, {"SP//dr"})  # no incluye "Archienemigo de SP//dr"

    def test_rangos_numericos(self):
        cartas = filtrar("tipo=aliado, coste<=1")
        self.assertTrue(cartas)
        self.assertTrue(all(isinstance(c["cost"], int) and 0 <= c["cost"] <= 1 for c in cartas))

    def test_coste_x(self):
        cartas = filtrar("coste=x")
        self.assertTrue(cartas)
        self.assertTrue(all(c["cost"] == bot.VALOR_X for c in cartas))
        self.assertFalse(any(c.get("cost") == bot.VALOR_X for c in filtrar("coste<=2")))

    def test_distinto(self):
        self.assertFalse(any(c.get("type_code") == "event" for c in filtrar("tipo!=evento, rasgo=vengador")))

    def test_igual_numerico_como_antes(self):
        self.assertTrue(all(str(c.get("cost")) == "2" for c in filtrar("coste=2")))

    def test_valor_desconocido_sugiere(self):
        with self.assertRaises(bot.ErrorFiltro) as error:
            filtrar("aspecto=justcia")
        self.assertIn("Justicia", str(error.exception))

    def test_valor_no_numerico(self):
        with self.assertRaises(bot.ErrorFiltro):
            filtrar("coste<abc")


class TestPaginacion(unittest.TestCase):
    def setUp(self):
        self.codigos = [c["code"] for c in bot.CARTAS[:25]]
        self.busqueda = {"descripcion": "prueba", "codigos": self.codigos}

    def botones(self, teclado):
        return [b.text for b in teclado.inline_keyboard[0]]

    def test_primera_pagina(self):
        texto, teclado = bot.render_pagina_busqueda("t", self.busqueda, 1)
        self.assertIn("Página 1/3", texto)
        self.assertEqual(texto.count("\n- "), 10)
        self.assertEqual(self.botones(teclado), ["1/3", "Siguiente ▶"])

    def test_ultima_pagina_y_fuera_de_rango(self):
        texto, teclado = bot.render_pagina_busqueda("t", self.busqueda, 99)
        self.assertIn("Página 3/3", texto)
        self.assertEqual(texto.count("\n- "), 5)
        self.assertEqual(self.botones(teclado), ["◀ Anterior", "3/3"])

    def test_una_sola_pagina_sin_botones(self):
        _, teclado = bot.render_pagina_busqueda("t", {"descripcion": "x", "codigos": self.codigos[:3]}, 1)
        self.assertIsNone(teclado)

    def test_reimpresion_muestra_nombre_del_original(self):
        self.assertEqual(bot.nombre_para_lista(bot.cartas_por_codigo["42015"]),
                         bot.cartas_por_codigo["17030"]["name"])


class TestComandoBuscar(unittest.TestCase):
    def test_respuesta_paginada(self):
        update = update_comando("/buscar tipo=aliado")
        asyncio.run(bot.buscar_cartas_por_filtro(update, SimpleNamespace(args=[])))
        respuesta = update.message.respuestas[0]
        self.assertIn("Página 1/", respuesta.text)
        self.assertIsNotNone(respuesta.kwargs.get("reply_markup"))
        self.assertTrue(update.message.borrado)

    def test_sin_filtros_muestra_ayuda(self):
        update = update_comando("/buscar")
        asyncio.run(bot.buscar_cartas_por_filtro(update, SimpleNamespace(args=[])))
        self.assertIn("Uso: /buscar", update.message.respuestas[0].text)

    def test_boton_de_busqueda_caducada(self):
        avisos = []

        async def answer(texto=None, show_alert=False):
            avisos.append(texto)

        query = SimpleNamespace(data="buscar:noexiste:2", answer=answer)
        asyncio.run(bot.paginar_busqueda(SimpleNamespace(callback_query=query), None))
        self.assertIn("caducado", avisos[0])

    def test_boton_cambia_de_pagina(self):
        bot.BUSQUEDAS_RECIENTES["abc"] = {"descripcion": "x", "codigos": [c["code"] for c in bot.CARTAS[:25]]}
        ediciones = []

        async def answer(texto=None, show_alert=False):
            pass

        async def edit_message_text(texto, **kwargs):
            ediciones.append(texto)

        query = SimpleNamespace(data="buscar:abc:2", answer=answer, edit_message_text=edit_message_text)
        asyncio.run(bot.paginar_busqueda(SimpleNamespace(callback_query=query), None))
        self.assertIn("Página 2/3", ediciones[0])


if __name__ == "__main__":
    unittest.main()
