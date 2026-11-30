"""Utilidades comunes de los tests.

Carga bot/main.py igual que el bot (con los datos reales de bot/data/), pero sin
arrancarlo ni conectarse a Telegram. Incluye objetos falsos de Telegram para
probar los manejadores.

Ejecutar todos los tests, desde la raíz del repo:
    python -m unittest discover tests
"""
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

RAIZ = Path(__file__).resolve().parent.parent
BOT_DIR = RAIZ / "bot"
if str(BOT_DIR) not in sys.path:
    sys.path.insert(0, str(BOT_DIR))

import main as bot  # noqa: E402
from live_update import historial_imagenes  # noqa: E402

__all__ = ["bot", "historial_imagenes", "ADMIN_ID", "NO_ADMIN_ID", "MensajeFalso", "BotFalso",
           "update_comando", "update_inline"]

# Los tests provocan errores a propósito: que no llenen la salida de avisos
logging.disable(logging.CRITICAL)

ADMIN_ID = 111
NO_ADMIN_ID = 999_999_999


class MensajeFalso:
    """Imita telegram.Message: guarda lo que el bot responde y edita."""

    def __init__(self, texto=""):
        self.text = texto
        self.ediciones = []
        self.respuestas = []
        self.borrado = False
        self.kwargs = {}

    async def reply_text(self, texto, **kwargs):
        respuesta = MensajeFalso(texto)
        respuesta.kwargs = kwargs
        self.respuestas.append(respuesta)
        return respuesta

    async def edit_text(self, texto, **kwargs):
        self.ediciones.append(texto)

    async def delete(self):
        self.borrado = True
        return True

    @property
    def texto_final(self):
        return self.ediciones[-1] if self.ediciones else self.text


class BotFalso:
    """Imita telegram.Bot: guarda los mensajes enviados; puede fallar a propósito."""

    def __init__(self, fallo=None):
        self.enviados = []
        self.fallo = fallo

    async def send_message(self, chat_id, texto, **kwargs):
        if self.fallo:
            raise self.fallo
        self.enviados.append((chat_id, texto))


def update_comando(texto, user_id=ADMIN_ID):
    """Update de un comando escrito por un usuario."""
    return SimpleNamespace(
        message=MensajeFalso(texto),
        effective_user=SimpleNamespace(id=user_id, username="tester"),
        effective_message=None,
        inline_query=None,
    )


class ConsultaInlineFalsa:
    """Imita InlineQuery.answer; 'fallos' es una lista de excepciones a lanzar en orden."""

    def __init__(self, query, fallos=None):
        self.query = query
        self.fallos = list(fallos or [])
        self.respuestas = []

    async def answer(self, results, cache_time=0, is_personal=False):
        self.respuestas.append(results)
        if self.fallos:
            raise self.fallos.pop(0)


def update_inline(query, fallos=None):
    consulta = ConsultaInlineFalsa(query, fallos)
    return SimpleNamespace(inline_query=consulta, effective_user=SimpleNamespace(id=ADMIN_ID, username="tester")), consulta
