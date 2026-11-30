# =========================================
# BLOQUE 1: CARGA DE DATOS Y DEFINICIONES
# =========================================
import functools
import html
import json
import logging
import asyncio
import re
import secrets
import unicodedata
import os
from pathlib import Path
from typing import Optional
from threading import Lock
from queue import Empty, Queue
from dotenv import load_dotenv
from rapidfuzz import process, fuzz
from telegram import (Update, Message, InputTextMessageContent, InlineQueryResultCachedPhoto,
                      InlineQueryResultArticle, InlineKeyboardButton, InlineKeyboardMarkup)
from telegram.ext import Application, CommandHandler, CallbackContext, CallbackQueryHandler, InlineQueryHandler, filters
from telegram.error import BadRequest, NetworkError, RetryAfter, TimedOut
from cachetools import TTLCache
from telegram.constants import ParseMode
from live_update.soft_updater import run_soft_update, check_soft_update, run_image_reprocess
from live_update import historial_imagenes

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR.parent / ".env")
ADMIN_IDS_FILE = BASE_DIR / "admin_ids.txt"
BACKUP_DIR = BASE_DIR / "backups"
LOGS_DIR = BASE_DIR / "logs"
BACKUP_KEEP = os.getenv("BOT_UPDATE_BACKUP_KEEP", "4")


def cargar_admin_ids() -> set[int]:
    """Carga IDs admin desde BOT_ADMIN_IDS y/o desde current/admin_ids.txt."""
    raw_values = []

    env_value = os.getenv("BOT_ADMIN_IDS", "")
    if env_value:
        raw_values.extend(env_value.replace("\n", ",").split(","))

    if ADMIN_IDS_FILE.exists():
        with open(ADMIN_IDS_FILE, "r", encoding="utf-8") as f:
            for line in f:
                clean = line.strip()
                if not clean or clean.startswith("#"):
                    continue
                raw_values.extend(clean.replace(" ", ",").split(","))

    return {int(value.strip()) for value in raw_values if value.strip().isdigit()}


BOT_ADMIN_IDS = cargar_admin_ids()
UPDATE_LOCK = Lock()

# Configuración de logging
logging.basicConfig(format="%(asctime)s - %(levelname)s - %(message)s", level=logging.INFO)

# Diccionario para representar las etapas del juego
etapas = {'I': 1, 'II': 2, 'III': 3, 'IV': 4, 'A': 'A', 'B': 'B'}


def normalize(text: str) -> str:
    """Minúsculas, sin tildes y solo letras/números/espacios: 'Telaraña Ágil' -> 'telarana agil'."""
    text = text.lower()
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9\s]", "", text).strip()


# Carga los archivos JSON necesarios con datos del juego
def cargar_datos():
    archivos = ["marvelcdb_spanish.json", "types.json", "factions.json", "sets.json", "packs.json"]
    datos = {}
    for archivo in archivos:
        with open(BASE_DIR / "data" / archivo, "r", encoding="utf-8") as f:
            datos[archivo] = json.load(f)
    return datos


def _traducciones(lista: list) -> dict:
    """{código: nombre} con la entrada vacía '' para cartas sin ese campo."""
    traduccion = {item["code"]: item["name"] for item in lista}
    traduccion[""] = ""
    return traduccion


def construir_indices(datos: dict) -> dict:
    """Construye todas las estructuras de búsqueda a partir de los JSON cargados.

    Es una función pura (no toca variables globales): así se usa igual al arrancar
    y al recargar en caliente, y se puede probar sin el bot.
    """
    cartas = datos["marvelcdb_spanish.json"]["cartas"]

    # Indexa las cartas por nombre, incluyendo nombres secundarios (subname)
    por_nombre: dict = {}
    for carta in cartas:
        nombre = carta.get("name", "").lower()
        if len(nombre) > 2:
            por_nombre.setdefault(nombre, []).append(carta)
        if "subname" in carta:
            nombre_sub = f"{nombre} {carta['subname'].lower()}"
            por_nombre.setdefault(nombre_sub, []).append(carta)

    # Versión normalizada (sin tildes ni signos) de los nombres, para buscar
    por_nombre_norm: dict = {}
    for nombre, lista in por_nombre.items():
        por_nombre_norm.setdefault(normalize(nombre), []).extend(lista)

    return {
        "datos": datos,
        "CARTAS": cartas,
        "trad_tipos": _traducciones(datos["types.json"]),
        "trad_aspecto": _traducciones(datos["factions.json"]),
        "trad_sets": _traducciones(datos["sets.json"]),
        "trad_packs": _traducciones(datos["packs.json"]),
        "cartas_por_nombre": por_nombre,
        "cartas_por_codigo": {carta["code"]: carta for carta in cartas if "code" in carta},
        "cartas_por_nombre_norm": por_nombre_norm,
    }


def recargar_cache_file_ids() -> None:
    """Carga los file_id de Telegram de las imágenes ya subidas."""
    global cache_file_ids
    with open(BASE_DIR / "data" / "IC_file_id_cache.json", encoding="utf-8") as f:
        cache_file_ids = json.load(f)


def recargar_datos_en_memoria() -> None:
    """Carga (o recarga en caliente) datos, índices y caché de imágenes sin reiniciar el bot.

    Todo se construye primero en variables locales y se asigna al final, para que
    si algo falla a mitad (JSON roto...) el bot siga con los datos anteriores.
    """
    global datos, CARTAS, trad_tipos, trad_aspecto, trad_sets, trad_packs
    global cartas_por_nombre, cartas_por_codigo, cartas_por_nombre_norm

    indices = construir_indices(cargar_datos())
    recargar_cache_file_ids()

    datos = indices["datos"]
    CARTAS = indices["CARTAS"]
    trad_tipos = indices["trad_tipos"]
    trad_aspecto = indices["trad_aspecto"]
    trad_sets = indices["trad_sets"]
    trad_packs = indices["trad_packs"]
    cartas_por_nombre = indices["cartas_por_nombre"]
    cartas_por_codigo = indices["cartas_por_codigo"]
    cartas_por_nombre_norm = indices["cartas_por_nombre_norm"]


# Carga inicial al arrancar
recargar_datos_en_memoria()

# ====================================================
# BLOQUE 2: FUNCIONES AUXILIARES (AYUDA, MENSAJES)
# ====================================================

async def auto_delete_message(message: Message, time: int):
    """Elimina un mensaje tras un retardo."""
    await asyncio.sleep(time)
    try:
        await message.delete()
    except Exception as e:
        logging.warning(f"No se pudo eliminar el mensaje: {e}")

async def ayuda(update: Update, context: CallbackContext):
    """Envía un mensaje de ayuda con todos los comandos disponibles."""
    mensaje = '''*Lista de comandos disponibles:*
- * @InfoCartas_bot* nombre/código 
    Este irá actualizandose mientras escribes y te saldrá un desplegable con las opciones y pinchas sobre la deseada.
    
    Si estas en móvil, te saldrá a pantalla completa y tendras que confirmar el envío, si estas en PC puede dejar pulsado sobre la imagen para verla en grande.
    
    Ejemplo: *@InfoCartas_bot* Vengadores
    
- */buscar* filtro=valor - Filtros por tipo, aspecto, rasgo, pack, set, coste, INT, ATQ, DEF y/o Vida, separado por comas. No importan tildes ni mayúsculas y vale parte del nombre. Los números admiten <, >, <=, >= y != (coste=x para coste variable).

    Ejemplo: /buscar set=SP//dr, tipo=evento, coste<=2
    Escribe solo /buscar para ver todas las opciones.

- */ayuda* - Muestra esta ayuda.
- */mi_id* - Muestra tu ID de Telegram.
- */actualizar* - (Admin) Actualiza datos desde GitHub y recarga en memoria sin reiniciar.
- */actualizar force* - (Admin) Fuerza la actualización completa aunque no haya cambios remotos.
- */check_update* - (Admin) Comprueba si hay cambios remotos sin aplicar actualización.
- */estado_update* - (Admin) Estado de la actualización en caliente, backups y logs.
- */fallidas* - (Admin) Cartas con problemas de imagen (errores repetidos, no publicadas...).
- */reprocesar* códigos - (Admin) Vuelve a generar y subir la imagen de esas cartas.
- */verificar_imagenes* [códigos] - (Admin) Comprueba que las imágenes guardadas siguen funcionando.'''
    await responder_temporal(update, mensaje, 60, parse_mode=ParseMode.MARKDOWN)


TELEGRAM_MAX_LEN = 4096


def recortar_texto(texto: str, limite: int = TELEGRAM_MAX_LEN - 96) -> str:
    """Recorta un texto para que quepa en un mensaje de Telegram.

    Conserva el inicio y el final (donde suele estar el error real) y marca el corte.
    """
    if len(texto) <= limite:
        return texto
    marca = "\n[...recortado...]\n"
    cabeza = limite // 3
    cola = limite - cabeza - len(marca)
    return texto[:cabeza] + marca + texto[-cola:]


async def editar_estado(msg: Message, texto: str) -> None:
    """edit_text seguro: recorta a la longitud máxima de Telegram."""
    await msg.edit_text(recortar_texto(texto))


async def borrar_comando(update: Update) -> None:
    """Borra el mensaje del comando del usuario (si el bot tiene permiso para ello)."""
    try:
        await update.message.delete()
    except BadRequest as e:
        logging.warning("No se pudo borrar el comando: %s", e)


async def responder_temporal(update: Update, texto: str, segundos: int = 10, parse_mode=None) -> None:
    """Responde con un mensaje que se borra solo y elimina el comando del usuario."""
    msg = await update.message.reply_text(recortar_texto(texto), parse_mode=parse_mode)
    asyncio.create_task(auto_delete_message(msg, segundos))
    await borrar_comando(update)


# Evita avisar a los admins varias veces del mismo error en poco tiempo
ERRORES_NOTIFICADOS = TTLCache(maxsize=500, ttl=1800)


async def notificar_admins(bot, texto: str, clave: Optional[str] = None) -> None:
    """Envía un aviso por privado a cada admin (como mucho una vez cada 30 min por error).

    Para recibirlo, cada admin debe haber abierto antes un chat privado con el bot.
    """
    clave = clave or texto
    if clave in ERRORES_NOTIFICADOS:
        return
    ERRORES_NOTIFICADOS[clave] = True
    for admin_id in cargar_admin_ids():
        try:
            await bot.send_message(admin_id, recortar_texto(texto))
        except Exception as e:
            logging.warning("No se pudo avisar al admin %s: %s", admin_id, e)


def describir_update(update: object) -> str:
    """Resume qué estaba haciendo el usuario cuando ocurrió el error."""
    if not isinstance(update, Update):
        return "(sin update: error interno o de conexión)"
    user = update.effective_user
    if user:
        quien = f"usuario {user.id}" + (f" (@{user.username})" if user.username else "")
    else:
        quien = "usuario desconocido"
    if update.inline_query:
        return f"Búsqueda inline {update.inline_query.query!r} de {quien}"
    if update.effective_message and update.effective_message.text:
        return f"Mensaje {update.effective_message.text!r} de {quien}"
    return f"Update de {quien}"


async def error_handler(update: object, context: CallbackContext) -> None:
    """Registra cualquier error no capturado y avisa a los admins."""
    error = context.error
    logging.error("Error procesando update: %s", describir_update(update), exc_info=error)

    # Errores esperables que no merecen aviso
    if isinstance(error, (NetworkError, TimedOut)) and not isinstance(error, BadRequest):
        return  # cortes de red puntuales; la librería reintenta sola
    if isinstance(error, BadRequest) and es_query_caducada(error):
        return

    texto = (
        "⚠️ Error en el bot\n"
        f"Tipo: {type(error).__name__}\n"
        f"Detalle: {error}\n"
        f"Contexto: {describir_update(update)}"
    )
    await notificar_admins(context.bot, texto, clave=f"{type(error).__name__}:{error}")


def usuario_autorizado(update: Update) -> bool:
    global BOT_ADMIN_IDS
    user = update.effective_user
    if not user:
        return False
    BOT_ADMIN_IDS = cargar_admin_ids()
    return user.id in BOT_ADMIN_IDS


def solo_admin(funcion):
    """Decorador para comandos de admin: si no lo es, responde 'sin permisos' y no ejecuta nada."""
    @functools.wraps(funcion)
    async def envoltura(update: Update, context: CallbackContext):
        if not usuario_autorizado(update):
            await responder_temporal(update, "No tienes permisos para este comando.")
            return None
        return await funcion(update, context)
    return envoltura


async def ejecutar_con_progreso(status_msg: Message, texto_inicial: str, nombre: str, funcion, *args) -> dict:
    """Ejecuta una función del updater en un hilo y va editando status_msg con su progreso.

    La función debe aceptar un callback de progreso como último argumento.
    """
    progress_queue: Queue = Queue()
    tarea = asyncio.create_task(asyncio.to_thread(funcion, *args, progress_queue.put))
    ultimo_render = texto_inicial

    while not tarea.done():
        ultimo_evento = None
        while True:
            try:
                ultimo_evento = progress_queue.get_nowait()
            except Empty:
                break

        if ultimo_evento:
            detalle = ultimo_evento.get("detail", "")
            texto = f"{nombre} en curso: {ultimo_evento.get('percent', 0)}%\nPaso: {ultimo_evento.get('step', 'desconocido')}"
            if detalle:
                texto += f"\nDetalle: {detalle}"
            if texto != ultimo_render:
                try:
                    await editar_estado(status_msg, texto)
                    ultimo_render = texto
                except BadRequest as e:
                    logging.warning("No se pudo actualizar el mensaje de progreso: %s", e)

        await asyncio.sleep(1.2)

    return await tarea


# Aviso de cartas nuevas tras /actualizar (opcional: solo si se configura el chat)
MAX_CARTAS_NUEVAS_ANUNCIABLES = 400   # más que esto suele ser un cambio de formato, no un pack nuevo


def chat_de_novedades():
    """Chat donde anunciar cartas nuevas (TELEGRAM_NEWS_CHAT_ID), o None si no está configurado.

    Admite un id numérico (-100123...) o un @canal.
    """
    valor = os.getenv("TELEGRAM_NEWS_CHAT_ID", "").strip()
    if not valor:
        return None
    return int(valor) if valor.lstrip("-").isdigit() else valor


def detectar_cartas_nuevas(codigos_antes: set, cartas: list) -> tuple[list[dict], list[dict]]:
    """Compara con los códigos de antes de recargar. Devuelve (cartas nuevas, reimpresiones nuevas)."""
    nuevas = [c for c in cartas if c.get("code") and c["code"] not in codigos_antes]
    originales = [c for c in nuevas if "duplicate_of" not in c]
    reimpresiones = [c for c in nuevas if "duplicate_of" in c]
    return originales, reimpresiones


def texto_cartas_nuevas(nuevas: list[dict], reimpresiones: list[dict], packs: dict) -> str:
    """Texto (sin formato) con las cartas nuevas agrupadas por pack.

    Si la lista completa no cabe en un mensaje, solo se indica cuántas hay por pack.
    """
    por_pack: dict[str, list[dict]] = {}
    for carta in nuevas:
        por_pack.setdefault(packs.get(carta.get("pack_code", ""), "") or "Sin pack", []).append(carta)

    cabecera = f"🆕 Cartas nuevas: {len(nuevas)}"
    if reimpresiones:
        cabecera += f" (+{len(reimpresiones)} reimpresiones)"

    detalle = [cabecera]
    for pack, cartas in por_pack.items():
        detalle.append(f"\n📦 {pack} ({len(cartas)})")
        detalle.extend(f"• {c.get('name', '?')} ({c['code']})" for c in cartas)
    texto = "\n".join(detalle)
    if len(texto) <= TELEGRAM_MAX_LEN - 96:
        return texto

    resumido = [cabecera] + [f"📦 {pack}: {len(cartas)} cartas" for pack, cartas in por_pack.items()]
    return recortar_texto("\n".join(resumido))


async def avisar_cartas_nuevas(bot, codigos_antes: set) -> str:
    """Tras recargar datos, anuncia las cartas nuevas. Devuelve una línea para el resumen de admins."""
    nuevas, reimpresiones = detectar_cartas_nuevas(codigos_antes, CARTAS)
    if not nuevas and not reimpresiones:
        return "Cartas nuevas: ninguna."

    resumen = f"Cartas nuevas: {len(nuevas)}" + (f" (+{len(reimpresiones)} reimpresiones)" if reimpresiones else "")
    chat = chat_de_novedades()
    if chat is None:
        return resumen + ". (Configura TELEGRAM_NEWS_CHAT_ID para anunciarlas en un canal o grupo.)"
    if len(nuevas) + len(reimpresiones) > MAX_CARTAS_NUEVAS_ANUNCIABLES:
        return (resumen + f". NO se han anunciado: son más de {MAX_CARTAS_NUEVAS_ANUNCIABLES}, "
                "probablemente un cambio de formato de los datos y no un pack nuevo.")
    if not nuevas:
        return resumen + ". Solo hay reimpresiones: no se anuncian."
    try:
        await bot.send_message(chat, texto_cartas_nuevas(nuevas, reimpresiones, trad_packs))
        return resumen + f". Anunciadas en {chat}."
    except Exception as e:  # nunca debe romper la actualización
        logging.warning("No se pudieron anunciar las cartas nuevas en %s: %s", chat, e)
        return resumen + f". ⚠️ No se pudieron anunciar en {chat}: {e}"


@solo_admin
async def actualizar_servidor(update: Update, context: CallbackContext) -> None:
    """Ejecuta actualización en caliente y recarga datos en memoria si hubo cambios."""
    acquired = UPDATE_LOCK.acquire(blocking=False)
    if not acquired:
        await responder_temporal(update, "Ya hay una actualización en curso. Espera a que termine.")
        return

    force_update = bool(context.args and context.args[0].strip().lower() in {"force", "forzar", "--force", "-f"})
    inicio = "Iniciando actualización forzada en caliente..." if force_update else "Iniciando actualización en caliente..."
    status_msg = await update.message.reply_text(inicio, )
    try:
        result = await ejecutar_con_progreso(status_msg, inicio, "Actualización", run_soft_update, BASE_DIR, force_update)
        resumen_imagenes = result.get("resumen_imagenes", "")
        if result["status"] == "error":
            texto = "Error durante la actualización:\n" + "\n".join(result["messages"][-5:])
            cola = ""
            if resumen_imagenes:
                cola += f"\n\n{resumen_imagenes}"
            if result.get("logs_dir"):
                cola += f"\n\nLogs: {result['logs_dir']}"
            # Recorta solo el detalle para que el resumen y la ruta de logs siempre queden visibles
            texto = recortar_texto(texto, TELEGRAM_MAX_LEN - 96 - len(cola)) + cola
            await editar_estado(status_msg, texto)
            return

        if result["changes_applied"]:
            codigos_antes = set(cartas_por_codigo)
            recargar_datos_en_memoria()
            linea_nuevas = await avisar_cartas_nuevas(context.bot, codigos_antes)
            resumen = [
                "Actualización completada y datos recargados en memoria.",
                f"Repositorios actualizados: {', '.join(result['updated_repos'])}",
                linea_nuevas,
            ]
            if result["messages"]:
                resumen.append("Ultimo detalle: " + result["messages"][-1])
                backups = [m for m in result["messages"] if m.startswith("Backup completo guardado en ")]
                if backups:
                    resumen.append(backups[-1])
            if resumen_imagenes:
                resumen.append("\n" + resumen_imagenes)
            if result.get("logs_dir"):
                resumen.append(f"Logs: {result['logs_dir']}")
            await editar_estado(status_msg, "\n".join(resumen))
        else:
            await editar_estado(status_msg, "No se detectaron cambios en los repositorios. No se recargaron datos. Usa /actualizar force para forzar ejecución.")
    except Exception as e:
        logging.exception("Fallo en actualización en caliente")
        await editar_estado(status_msg, f"Error inesperado al actualizar: {e}")
    finally:
        UPDATE_LOCK.release()
        await borrar_comando(update)


@solo_admin
async def estado_actualizacion(update: Update, context: CallbackContext) -> None:
    """Muestra estado rápido de configuración de actualización en caliente."""
    estado_lock = "en curso" if UPDATE_LOCK.locked() else "inactiva"
    mensaje = (
        "Estado de actualización en caliente:\n"
        f"- Proceso: {estado_lock}\n"
        f"- Admin IDs cargados: {len(BOT_ADMIN_IDS)}\n"
        f"- Archivo admins: {ADMIN_IDS_FILE}\n"
        f"- Backups: {BACKUP_DIR}\n"
        f"- Retención backups: {BACKUP_KEEP}\n"
        f"- Logs updates: {LOGS_DIR}\n"
        f"- Base dir: {BASE_DIR}"
    )
    await responder_temporal(update, mensaje, 20)


@solo_admin
async def check_actualizacion(update: Update, context: CallbackContext) -> None:
    """Comprueba si hay cambios remotos sin ejecutar la actualización completa."""
    status_msg = await update.message.reply_text("Comprobando cambios remotos...", )
    try:
        result = await asyncio.to_thread(check_soft_update, BASE_DIR)
        if result["status"] == "error":
            texto = "Error al comprobar cambios:\n" + "\n".join(result["messages"][-5:])
            await editar_estado(status_msg, texto)
            return

        if result["changes_detected"]:
            texto = "Hay cambios pendientes en:\n"
            texto += "\n".join(f"- {repo}" for repo in result["repos_with_changes"])
            texto += "\n\nUsa /actualizar para aplicarlos y recargar en memoria."
            await editar_estado(status_msg, texto)
        else:
            await editar_estado(status_msg, "No hay cambios remotos en los repositorios configurados.")
    except Exception as e:
        logging.exception("Fallo en check de actualización")
        await editar_estado(status_msg, f"Error inesperado al comprobar cambios: {e}")
    finally:
        await borrar_comando(update)


# ==========================================================
# BLOQUE 2b: COMANDOS ADMIN DE MANTENIMIENTO DE IMÁGENES
# ==========================================================

MAX_CODIGOS_REPROCESAR = 50
CONCURRENCIA_VERIFICACION = 8


def parsear_codigos(args) -> tuple[list[str], list[str], dict[str, str]]:
    """Convierte los argumentos de un comando en códigos de carta.

    Devuelve (códigos válidos sin repetir, entradas no válidas, {duplicado: original}).
    Las cartas que son reimpresión de otra (duplicate_of) usan la imagen del original.
    """
    validos, invalidos, redirigidos = [], [], {}
    for token in re.split(r"[\s,]+", " ".join(args or [])):
        token = token.strip().lower()
        if not token:
            continue
        if not CODE_RE.match(token) or token not in cartas_por_codigo:
            invalidos.append(token)
            continue
        codigo = codigo_carta_duplicados(token)
        if codigo != token:
            redirigidos[token] = codigo
        if codigo not in validos:
            validos.append(codigo)
    return validos, invalidos, redirigidos


def segundos_retry_after(error: RetryAfter) -> float:
    """retry_after es un int o un timedelta según la versión de python-telegram-bot."""
    valor = error.retry_after
    return valor.total_seconds() if hasattr(valor, "total_seconds") else float(valor)


def nombre_carta(codigo: str) -> str:
    carta = cartas_por_codigo.get(codigo) or {}
    return carta.get("name", "?")


@solo_admin
async def reprocesar(update: Update, context: CallbackContext) -> None:
    """/reprocesar <códigos>: vuelve a generar y subir la imagen de cartas concretas."""
    codigos, invalidos, redirigidos = parsear_codigos(context.args)
    if not codigos:
        texto = "Uso: /reprocesar <código> [código ...]\nEjemplo: /reprocesar 50039 60035"
        if invalidos:
            texto += f"\n\nCódigos no encontrados: {', '.join(invalidos)}"
        await responder_temporal(update, texto, 20)
        return
    if len(codigos) > MAX_CODIGOS_REPROCESAR:
        await responder_temporal(update, f"Como mucho {MAX_CODIGOS_REPROCESAR} cartas por comando (has pedido {len(codigos)}).", 20)
        return

    if not UPDATE_LOCK.acquire(blocking=False):
        await responder_temporal(update, "Ya hay una actualización o verificación en curso. Espera a que termine.")
        return

    inicio = f"Reprocesando {len(codigos)} carta(s): {', '.join(codigos)}"
    status_msg = await update.message.reply_text(recortar_texto(inicio))
    try:
        file_ids_antes = {codigo: cache_file_ids.get(codigo) for codigo in codigos}
        result = await ejecutar_con_progreso(status_msg, inicio, "Reprocesado", run_image_reprocess, BASE_DIR, codigos)
        recargar_cache_file_ids()
        hist = historial_imagenes.cargar()

        lineas = [f"Reprocesado terminado ({len(codigos)} carta(s)):"]
        for codigo in codigos:
            nuevo = cache_file_ids.get(codigo)
            if nuevo and nuevo != file_ids_antes[codigo]:
                lineas.append(f"✅ {codigo} {nombre_carta(codigo)}: imagen nueva subida")
            else:
                entrada = hist.get(codigo, {})
                motivo = historial_imagenes.DESCRIPCION_ESTADOS.get(entrada.get("estado"), "sin cambios")
                error = f" ({entrada['ultimo_error']})" if entrada.get("ultimo_error") else ""
                conserva = " Se mantiene la imagen anterior." if nuevo else ""
                lineas.append(f"❌ {codigo} {nombre_carta(codigo)}: {motivo}{error}.{conserva}")
        if redirigidos:
            lineas.append("\nReimpresiones (usan la imagen del original): "
                          + ", ".join(f"{d}→{o}" for d, o in redirigidos.items()))
        if invalidos:
            lineas.append(f"\nCódigos no encontrados: {', '.join(invalidos)}")
        if result["status"] == "error":
            lineas.append("\nError en el proceso:\n" + "\n".join(result["messages"][-2:]))
        cola = f"\n\nLogs: {result['logs_dir']}" if result.get("logs_dir") else ""
        texto = "\n".join(lineas)
        await editar_estado(status_msg, recortar_texto(texto, TELEGRAM_MAX_LEN - 96 - len(cola)) + cola)
    except Exception as e:
        logging.exception("Fallo en reprocesado de imágenes")
        await editar_estado(status_msg, f"Error inesperado al reprocesar: {e}")
    finally:
        UPDATE_LOCK.release()
        await borrar_comando(update)


@solo_admin
async def fallidas(update: Update, context: CallbackContext) -> None:
    """/fallidas: lista las cartas con problemas de imagen según el historial."""
    hist = historial_imagenes.cargar()
    if not hist:
        await responder_temporal(update, "No hay cartas con problemas de imagen registradas. 🎉", 30)
        return

    grupos = historial_imagenes.agrupar(hist)
    iconos = {
        historial_imagenes.ERROR: "❌",
        historial_imagenes.ERROR_SUBIDA: "📤",
        historial_imagenes.IMAGEN_ROTA: "💔",
        historial_imagenes.NO_PUBLICADA: "⏳",
    }
    lineas = [f"Cartas con problemas de imagen: {len(hist)}"]
    reintentables = []
    for estado in (historial_imagenes.ERROR, historial_imagenes.ERROR_SUBIDA,
                   historial_imagenes.IMAGEN_ROTA, historial_imagenes.NO_PUBLICADA):
        codigos = grupos.get(estado, [])
        if not codigos:
            continue
        lineas.append(f"\n{iconos[estado]} {historial_imagenes.DESCRIPCION_ESTADOS[estado]} ({len(codigos)})")
        if estado == historial_imagenes.NO_PUBLICADA:
            # Suelen ser muchas y es normal: solo códigos
            lineas.append(", ".join(f"{c}×{hist[c].get('intentos', 1)}" for c in codigos))
            continue
        reintentables.extend(codigos)
        for c in codigos:
            e = hist[c]
            fecha = str(e.get("ultimo_fallo", ""))[:10]
            n = int(e.get("intentos", 1))
            veces = "1 fallo" if n == 1 else f"{n} fallos seguidos"
            error = str(e.get("ultimo_error", ""))
            if len(error) > 120:
                error = error[:117] + "..."
            lineas.append(f"• {c} {nombre_carta(c)} — {veces}, último {fecha}: {error}")

    lineas.append("\n(×N = intentos seguidos sin imagen)")
    if reintentables:
        lineas.append("Para reintentarlas ahora:\n/reprocesar " + " ".join(reintentables[:MAX_CODIGOS_REPROCESAR]))
    await responder_temporal(update, "\n".join(lineas), 300)


@solo_admin
async def verificar_imagenes(update: Update, context: CallbackContext) -> None:
    """/verificar_imagenes [códigos]: comprueba con Telegram que los file_id guardados siguen funcionando."""
    if context.args:
        codigos, invalidos, _ = parsear_codigos(context.args)
        if not codigos:
            await responder_temporal(update, f"Códigos no encontrados: {', '.join(invalidos)}", 20)
            return
    else:
        codigos, invalidos = sorted(cache_file_ids.keys()), []

    if not UPDATE_LOCK.acquire(blocking=False):
        await responder_temporal(update, "Ya hay una actualización o verificación en curso. Espera a que termine.")
        return

    status_msg = await update.message.reply_text(f"Verificando {len(codigos)} imágenes en Telegram...")
    rotas: dict[str, str] = {}
    sin_imagen: list[str] = []
    no_comprobadas: list[str] = []
    semaforo = asyncio.Semaphore(CONCURRENCIA_VERIFICACION)

    async def comprobar(codigo: str) -> None:
        file_id = cache_file_ids.get(codigo)
        if not file_id:
            sin_imagen.append(codigo)
            return
        async with semaforo:
            for _ in range(3):
                try:
                    await context.bot.get_file(file_id)
                    return
                except RetryAfter as e:
                    await asyncio.sleep(segundos_retry_after(e) + 1)
                except BadRequest as e:
                    rotas[codigo] = str(e)
                    return
                except (TimedOut, NetworkError):
                    await asyncio.sleep(2)
            no_comprobadas.append(codigo)

    try:
        bloque = 200
        for i in range(0, len(codigos), bloque):
            await asyncio.gather(*(comprobar(c) for c in codigos[i:i + bloque]))
            hechas = min(i + bloque, len(codigos))
            if hechas < len(codigos):
                try:
                    await status_msg.edit_text(f"Verificando imágenes: {hechas}/{len(codigos)} (rotas hasta ahora: {len(rotas)})")
                except BadRequest:
                    pass

        # Guardar el resultado en el historial para que aparezca en /fallidas
        hist = historial_imagenes.cargar()
        for codigo, error in rotas.items():
            historial_imagenes.registrar_fallo(hist, codigo, historial_imagenes.IMAGEN_ROTA, error)
        for codigo in codigos:
            if codigo not in rotas and codigo not in no_comprobadas and codigo not in sin_imagen:
                historial_imagenes.registrar_exito(hist, codigo, solo_estados={historial_imagenes.IMAGEN_ROTA})
        historial_imagenes.guardar(hist)

        lineas = [f"Verificación terminada: {len(codigos)} cartas comprobadas."]
        if rotas:
            lineas.append(f"\n💔 Imágenes rotas: {len(rotas)}")
            lineas.extend(f"• {c} {nombre_carta(c)}: {err}" for c, err in sorted(rotas.items()))
            lineas.append("\nPara repararlas:\n/reprocesar " + " ".join(sorted(rotas)[:MAX_CODIGOS_REPROCESAR]))
        else:
            lineas.append("✅ Todas las imágenes guardadas funcionan.")
        if sin_imagen:
            lineas.append(f"\nSin imagen en caché: {', '.join(sin_imagen)}")
        if invalidos:
            lineas.append(f"\nCódigos no encontrados: {', '.join(invalidos)}")
        if no_comprobadas:
            lineas.append(f"\nNo se pudieron comprobar (red): {', '.join(no_comprobadas)}")
        await editar_estado(status_msg, "\n".join(lineas))
    except Exception as e:
        logging.exception("Fallo en verificación de imágenes")
        await editar_estado(status_msg, f"Error inesperado al verificar: {e}")
    finally:
        UPDATE_LOCK.release()
        await borrar_comando(update)


async def mi_id(update: Update, context: CallbackContext) -> None:
    """Devuelve el ID de Telegram del usuario que ejecuta el comando."""
    user = update.effective_user
    if not user:
        await responder_temporal(update, "No pude obtener tu ID.")
        return

    await responder_temporal(update, f"Tu Telegram ID es: {user.id}", 30)

MARCADORES_A_HTML = {"*": "b", "_": "i"}
SEPARADOR_HR = "-" * 42
_HR_RE = re.compile(r"<\s*hr\s*/?\s*>", re.IGNORECASE)
# Restos de etiquetas mal escritas en el origen: <b/>, </>, <B> son negritas rotas
_NEGRITA_ROTA_RE = re.compile(r"</?\s*[bB]?\s*/?>")
_ETIQUETA_SUELTA_RE = re.compile(r"</?\s*[a-zA-Z]{0,4}\s*/?>")


def markdown_a_html(texto) -> str:
    """Convierte el formato de las cartas (*negrita*, _cursiva_) a HTML de Telegram.

    Mismas reglas que el Markdown clásico de Telegram (sin anidar: dentro de una
    negrita, '_' es literal), pero tolerante con datos rotos: un marcador sin
    cierre se aplica hasta el final del texto en vez de hacer fallar el envío.
    Todo el contenido se escapa, así que el resultado siempre es HTML válido.
    """
    if not texto:
        return ""
    texto = _HR_RE.sub(SEPARADOR_HR, str(texto))
    texto = _NEGRITA_ROTA_RE.sub("*", texto)
    texto = _ETIQUETA_SUELTA_RE.sub("", texto)

    partes = []
    i, n = 0, len(texto)
    while i < n:
        marcador = texto[i]
        if marcador in MARCADORES_A_HTML:
            fin = texto.find(marcador, i + 1)
            if fin == -1:
                fin = n  # Sin cierre: aplicar hasta el final
            contenido = html.escape(texto[i + 1:fin], quote=False)
            if contenido.strip():
                etiqueta = MARCADORES_A_HTML[marcador]
                partes.append(f"<{etiqueta}>{contenido}</{etiqueta}>")
            else:
                partes.append(contenido)
            i = fin + 1
        else:
            j = i
            while j < n and texto[j] not in MARCADORES_A_HTML:
                j += 1
            partes.append(html.escape(texto[i:j], quote=False))
            i = j
    return "".join(partes)


async def generar_mensaje_carta(carta):
    """Genera un mensaje (HTML de Telegram) con información formateada de una carta."""
    mensaje = f"<b>{html.escape(carta.get('name', ''), quote=False)}</b> ({carta['code']})\n"
    mensaje += f"<b>Rasgos:</b> {markdown_a_html(carta.get('traits', ''))}\n"
    mensaje += f"<b>Texto:</b>\n{markdown_a_html(carta.get('text', 'Sin descripción.'))}\n"
    if "errata" in carta:
        mensaje += f"\n<b>ERRATA:</b>\n{markdown_a_html(carta.get('errata'))}\n"
    return mensaje


# ==============================================================
# BLOQUE 3: FUNCIONES DE COINCIDENCIAS Y OBTENCIÓN DE RESULTADOS
# ==============================================================

def extraer_nombre_etapa(nombre_carta, etapas):
    """Extrae nombre base y etapa si la carta la contiene (I, II, A, B...)."""
    regex_etapa = re.compile(r"( I| II| III| IV| A| B)$")
    match = regex_etapa.search(nombre_carta)
    if match:
        return nombre_carta[:match.start()].strip().lower(), etapas.get(match.group().strip())
    return nombre_carta.lower(), None

def _anadir_sin_repetir(cartas, coincidencias, seen) -> None:
    """Añade las cartas que no estén ya en 'seen' (identificadas por su código, que es único)."""
    for carta in cartas:
        clave = carta.get("code") or id(carta)
        if clave not in seen:
            seen.add(clave)
            coincidencias.append(carta)


def buscar_coincidencias_exactas(nombre_base, cartas_por_nombre_norm, seen):
    """Primero busca substring directo, luego fuzzy con token_set_ratio."""
    nombre_base_norm = normalize(nombre_base)
    coincidencias = []
    for clave_norm, lista in cartas_por_nombre_norm.items():
        if nombre_base_norm in clave_norm:
            _anadir_sin_repetir(lista, coincidencias, seen)
    if not coincidencias:
        mejores = process.extract(nombre_base_norm, list(cartas_por_nombre_norm.keys()), scorer=fuzz.token_set_ratio, limit=10)
        for match, score, _ in mejores:
            if score >= 90:
                _anadir_sin_repetir(cartas_por_nombre_norm[match], coincidencias, seen)
    return coincidencias

def buscar_coincidencias_relajadas(nombre_base, cartas_por_nombre_norm, seen):
    """Similar a la anterior pero usando fuzzy parcial (partial_ratio)."""
    nombre_base_norm = normalize(nombre_base)
    coincidencias = []
    for clave_norm, lista in cartas_por_nombre_norm.items():
        if nombre_base_norm in clave_norm:
            _anadir_sin_repetir(lista, coincidencias, seen)
    mejores = process.extract(nombre_base_norm, list(cartas_por_nombre_norm.keys()), scorer=fuzz.partial_ratio, limit=10)
    for match, score, _ in mejores:
        if score >= 80:
            _anadir_sin_repetir(cartas_por_nombre_norm[match], coincidencias, seen)
    return coincidencias

NUMERO_A_ROMANO = {1: "I", 2: "II", 3: "III", 4: "IV"}
ETAPAS_EN_TITULO = {"I", "II", "III", "IV", "A", "B"}


def forma_etapa(valor) -> str:
    """Etapa en forma comparable: 2, '2' y 'II' -> 'II'; 'a' -> 'A'; None -> ''.

    Los datos han guardado la etapa como número y ahora como texto romano;
    aceptar ambos evita que la búsqueda por etapa deje de funcionar si vuelve a cambiar.
    """
    if valor is None or isinstance(valor, bool):
        return ""
    if isinstance(valor, int):
        return NUMERO_A_ROMANO.get(valor, str(valor))
    texto = str(valor).strip().upper()
    if texto.isdigit():
        return NUMERO_A_ROMANO.get(int(texto), texto)
    return texto


def filtrar_por_etapa(coincidencias, etapa):
    if not etapa:
        return coincidencias
    buscada = forma_etapa(etapa)
    return [c for c in coincidencias if forma_etapa(c.get("stage")) == buscada]

def cartas_multiples_buscar(codigo, lista):
    """Expande a cartas con varias caras a/b/c/d."""
    if codigo[-1] in ['a', 'b', 'c', 'd']:
        for letra in ['a', 'b', 'c', 'd']:
            doble = codigo[:-1] + letra
            if doble in cartas_por_codigo:
                lista.append(cartas_por_codigo[doble])
    return lista

def expandir_coincidencias(coincidencias):
    return cartas_multiples_buscar(coincidencias[0]['code'], coincidencias.copy()) if coincidencias else []

def obtener_resultado_final(coincidencias):
    """Elimina duplicados y ordena por código."""
    return sorted({c['code']: c for c in coincidencias}.values(), key=lambda x: x['code'])

def obtener_carta(nombre_carta, cartas_por_nombre, etapas):
    seen = set()
    nombre_base, etapa = extraer_nombre_etapa(nombre_carta, etapas)
    exactas = buscar_coincidencias_exactas(nombre_base, cartas_por_nombre_norm, seen)
    if exactas:
        exactas = expandir_coincidencias(filtrar_por_etapa(exactas, etapa))
        return obtener_resultado_final(exactas), True
    relajadas = buscar_coincidencias_relajadas(nombre_base, cartas_por_nombre_norm, seen)
    if relajadas:
        relajadas = expandir_coincidencias(filtrar_por_etapa(relajadas, etapa))
        return obtener_resultado_final(relajadas), False
    return None, False

def obtener_codigo_carta(carta):
    return carta['duplicate_of'] if 'duplicate_of' in carta else carta['code']

def codigo_carta_duplicados(codigo):
    carta = cartas_por_codigo.get(codigo)
    return obtener_codigo_carta(carta) if carta else codigo

def comprobar_villano(carta):
    """Título de la carta con su etapa (Rino II) y, en villanos especiales, su rasgo distintivo."""
    nombre = carta['name']
    etapa = forma_etapa(carta.get('stage'))
    stage = etapa if etapa in ETAPAS_EN_TITULO else ""
    rasgos = [r.strip() for r in carta.get('traits', '').split('.')]
    if nombre == "Espiral":
        return " ".join(p for p in (nombre, stage, rasgos[0]) if p)
    elif nombre in ["El Coleccionista", "Barón Zemo"] and stage in ["A", "B"] and len(rasgos) > 1:
        return " ".join(p for p in (nombre, stage, rasgos[1]) if p)
    return f"{nombre} {stage}" if stage else nombre

def obtener_info_carta(codigo):
    return cartas_por_codigo.get(codigo)



# ======================================
# BLOQUE 4: MANEJO DE CONSULTAS INLINE
# ======================================

CODE_RE = re.compile(r"^\d{5}[abcd]?$", re.IGNORECASE)  # Coincide con códigos como 12345 o 12345a


def construir_resultados(entradas, con_fotos: bool = True) -> list:
    """Crea los resultados inline a partir de (id, codigo, titulo, caption).

    Con con_fotos=False todo se envía como texto: se usa como respaldo cuando
    Telegram rechaza la respuesta por un file_id de imagen roto.
    """
    items = []
    for result_id, codigo, title, caption in entradas:
        file_id = cache_file_ids.get(codigo) if con_fotos else None
        if file_id:
            items.append(InlineQueryResultCachedPhoto(
                id=result_id,
                photo_file_id=file_id,
                title=title,
                caption=caption,
                parse_mode=ParseMode.HTML,
            ))
        else:
            items.append(InlineQueryResultArticle(
                id=result_id,
                title=title,
                input_message_content=InputTextMessageContent(
                    message_text=caption,
                    parse_mode=ParseMode.HTML,
                ),
            ))
    return items


def es_query_caducada(error: Exception) -> bool:
    """Telegram rechaza respuestas a búsquedas inline ya caducadas (el usuario siguió escribiendo)."""
    texto = str(error).lower()
    return "query is too old" in texto or "query id is invalid" in texto


async def responder_inline(update: Update, context: CallbackContext, entradas, cache_time: int) -> None:
    """Responde a la búsqueda inline; si Telegram la rechaza, reintenta solo con texto y avisa a los admins."""
    try:
        await update.inline_query.answer(results=construir_resultados(entradas), cache_time=cache_time, is_personal=True)
        return
    except BadRequest as error:
        if es_query_caducada(error):
            return
        primer_error = error

    codigos_con_foto = [codigo for _, codigo, _, _ in entradas if codigo in cache_file_ids]
    if not codigos_con_foto:
        raise primer_error  # No es problema de imágenes: lo gestiona el error handler

    logging.warning("Respuesta inline rechazada (%s); reintentando sin imágenes. Cartas con imagen: %s",
                    primer_error, codigos_con_foto)
    await notificar_admins(
        context.bot,
        "⚠️ Telegram rechazó una búsqueda inline y se respondió sin imágenes.\n"
        f"Búsqueda: {update.inline_query.query!r}\n"
        f"Error: {primer_error}\n"
        f"Cartas con imagen en la respuesta: {', '.join(codigos_con_foto)}\n"
        "Si el error habla de 'file identifier', alguna de esas imágenes está rota. "
        f"Compruébalas con /verificar_imagenes {' '.join(codigos_con_foto)} "
        "y repara las rotas con /reprocesar.",
        clave=f"inline:{primer_error}:{','.join(codigos_con_foto)}",
    )
    try:
        await update.inline_query.answer(results=construir_resultados(entradas, con_fotos=False),
                                         cache_time=cache_time, is_personal=True)
    except BadRequest as error:
        if not es_query_caducada(error):
            raise


async def inline_query_handler(update: Update, context: CallbackContext) -> None:
    """Responde a una consulta inline del usuario con resultados de cartas."""
    q = update.inline_query.query.strip()
    if not q:
        return

    # 1) Si es código exacto (por ejemplo: 01001a)
    if CODE_RE.match(q):
        codigo = codigo_carta_duplicados(q.lower())
        carta = cartas_por_codigo.get(codigo)
        if carta:
            caption = await generar_mensaje_carta(carta)
            title = f"{carta.get('name', '')} ({codigo})"
            await responder_inline(update, context, [(f"code_{codigo}", codigo, title, caption)], cache_time=0)
            return

    # 2) Si no es código, buscar por nombre normalizado
    resultados, exacto = obtener_carta(q, cartas_por_nombre, etapas)
    if not resultados:
        return

    entradas = []
    for idx, carta in enumerate(resultados[:20]):
        codigo = obtener_codigo_carta(carta)
        info = obtener_info_carta(codigo) or carta
        title = f"{comprobar_villano(carta)} ({codigo})"
        caption = await generar_mensaje_carta(carta)

        if info.get('type_code', '') not in ['villain', 'treachery', 'side_scheme', 'obligation', 'minion', 'main_scheme', 'hero', 'environment', 'attachment', 'alter_ego']:
            title += f" - Aspecto: {trad_aspecto.get(info.get('faction_code', ''), '')}"
        else:
            title += f" - Set: {trad_sets.get(info.get('set_code', ''), '')}"
        entradas.append((f"{codigo}_{idx}", codigo, title, caption))

    await responder_inline(update, context, entradas, cache_time=1)


# ===================================================
# BLOQUE 5: BÚSQUEDA POR FILTROS Y CUMPLIMIENTO
# ===================================================

CARTAS_POR_PAGINA = 10
SEGUNDOS_BUSQUEDA_UNA_PAGINA = 40      # como antes
SEGUNDOS_BUSQUEDA_PAGINADA = 180       # más tiempo para poder pasar páginas
VALOR_X = -1                           # en los datos, coste/estadística "X" se guarda como -1

# Filtros de texto: nombre del filtro -> (campo de la carta, diccionario de traducción global)
FILTROS_TEXTO = {
    "tipo": ("type_code", "trad_tipos"),
    "aspecto": ("faction_code", "trad_aspecto"),
    "set": ("set_code", "trad_sets"),
    "pack": ("pack_code", "trad_packs"),
}
FILTROS_NUMERICOS = {"coste": "cost", "atq": "attack", "int": "thwart", "def": "defense", "vida": "health"}
ALIAS_FILTROS = {"rasgos": "rasgo", "ataque": "atq", "defensa": "def", "intervencion": "int"}
OPERADORES = {"=", "!=", "<", ">", "<=", ">="}
SIMBOLOS_OPERADOR = {"=": "=", "!=": "≠", "<": "<", ">": ">", "<=": "≤", ">=": "≥"}
_FILTRO_RE = re.compile(r"^\s*([^\s<>=!]+)\s*(<=|>=|!=|=|<|>)\s*(.*?)\s*$")

AYUDA_BUSCAR = (
    "Uso: /buscar filtro=valor, filtro=valor...\n\n"
    "Filtros de texto: tipo, aspecto, rasgo, set, pack\n"
    "  · Sin importar tildes ni mayúsculas; vale una parte del nombre.\n"
    "  · Operadores: = y != (distinto).\n"
    "Filtros numéricos: coste, atq, int, def, vida\n"
    "  · Operadores: =, !=, <, >, <=, >=\n"
    "  · Usa X para coste variable (coste=x).\n\n"
    "Ejemplos:\n"
    "/buscar tipo=aliado, aspecto=justicia, coste<=2\n"
    "/buscar rasgo=vengador, atq>=2\n"
    "/buscar set=sp//dr, tipo=evento"
)

# Búsquedas recientes, para poder pasar de página con los botones (se pierden al reiniciar)
BUSQUEDAS_RECIENTES = TTLCache(maxsize=500, ttl=1800)


class ErrorFiltro(ValueError):
    """Filtro de /buscar mal escrito; el mensaje se muestra tal cual al usuario."""


def clave_texto(texto) -> str:
    """Forma comparable de un nombre: sin tildes, signos, mayúsculas ni espacios repetidos."""
    return " ".join(normalize(str(texto)).split())


def rasgos_de(carta) -> list[str]:
    """Rasgos de la carta en forma comparable ('S.H.I.E.L.D. Soldado.' -> ['shield', 'soldado'])."""
    return [clave_texto(r) for r in carta.get("traits", "").split(". ") if clave_texto(r)]


def parsear_filtros(texto: str) -> list[tuple[str, str, str]]:
    """'tipo=aliado, coste<=2' -> [('tipo', '=', 'aliado'), ('coste', '<=', '2')]."""
    texto = texto.replace("≤", "<=").replace("≥", ">=").replace("==", "=")
    filtros = []
    for parte in texto.split(","):
        if not parte.strip():
            continue
        coincidencia = _FILTRO_RE.match(parte)
        if not coincidencia or not coincidencia.group(3):
            raise ErrorFiltro(f"No entiendo '{parte.strip()}'. Escribe filtro=valor, por ejemplo tipo=aliado.")
        nombre, operador, valor = coincidencia.groups()
        nombre = clave_texto(nombre)
        nombre = ALIAS_FILTROS.get(nombre, nombre)
        if nombre not in FILTROS_TEXTO and nombre not in FILTROS_NUMERICOS and nombre != "rasgo":
            validos = ", ".join([*FILTROS_TEXTO, "rasgo", *FILTROS_NUMERICOS])
            raise ErrorFiltro(f"No existe el filtro '{nombre}'. Filtros válidos: {validos}.")
        if nombre not in FILTROS_NUMERICOS and operador not in ("=", "!="):
            raise ErrorFiltro(f"El filtro '{nombre}' es de texto: solo admite = o !=.")
        filtros.append((nombre, operador, valor))
    if not filtros:
        raise ErrorFiltro("Debes indicar al menos un filtro.")
    return filtros


def _resolver_valor_texto(nombre: str, valor: str, candidatos: dict[str, str]) -> tuple[set[str], list[str]]:
    """Decide qué nombres acepta un filtro de texto.

    candidatos: {clave comparable: nombre visible}. Primero se busca coincidencia
    exacta (sin tildes/mayúsculas); si no hay, nombres que contengan el valor.
    Si tampoco, error con sugerencias. Devuelve (claves aceptadas, nombres visibles).
    """
    buscado = clave_texto(valor)
    exactos = {c for c in candidatos if c == buscado}
    aceptados = exactos or {c for c in candidatos if buscado and buscado in c}
    if not aceptados:
        sugerencias = process.extract(buscado, list(candidatos), scorer=fuzz.WRatio, limit=3)
        parecidos = [candidatos[c] for c, puntos, _ in sugerencias if puntos >= 60]
        texto = f"No conozco ningún {nombre} '{valor}'."
        if parecidos:
            texto += " ¿Quizás: " + ", ".join(parecidos) + "?"
        raise ErrorFiltro(texto)
    return aceptados, sorted(candidatos[c] for c in aceptados)


def _comparar(operador: str, a: int, b: int) -> bool:
    return {"=": a == b, "!=": a != b, "<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b}[operador]


def construir_condiciones(filtros: list[tuple[str, str, str]]) -> tuple[list, list[str]]:
    """Convierte los filtros en funciones carta -> bool y en una descripción legible."""
    condiciones, descripcion = [], []
    for nombre, operador, valor in filtros:
        simbolo = SIMBOLOS_OPERADOR[operador]
        if nombre in FILTROS_TEXTO or nombre == "rasgo":
            if nombre == "rasgo":
                candidatos = {}
                for carta in CARTAS:
                    for r in carta.get("traits", "").split(". "):
                        if clave_texto(r):
                            candidatos.setdefault(clave_texto(r), r.strip().rstrip("."))
                aceptados, visibles = _resolver_valor_texto(nombre, valor, candidatos)
                cumple = (lambda c, ok=aceptados: any(r in ok for r in rasgos_de(c)))
            else:
                campo, nombre_traduccion = FILTROS_TEXTO[nombre]
                traduccion = globals()[nombre_traduccion]
                candidatos = {clave_texto(n): n for n in traduccion.values() if n}
                aceptados, visibles = _resolver_valor_texto(nombre, valor, candidatos)
                cumple = (lambda c, ok=aceptados, campo=campo, tr=traduccion:
                          clave_texto(tr.get(c.get(campo, ""), "")) in ok)
            if operador == "!=":
                cumple = (lambda c, f=cumple: not f(c))
            descripcion.append(f"{nombre} {simbolo} {' | '.join(visibles)}")
        else:
            campo = FILTROS_NUMERICOS[nombre]
            valor_min = valor.strip().lower()
            if operador == "=" and valor_min == "x":
                cumple = (lambda c, campo=campo: c.get(campo) == VALOR_X)
            elif operador == "=" and not re.fullmatch(r"-?\d+", valor_min):
                raise ErrorFiltro(f"El valor de {nombre} debe ser un número o X (has puesto '{valor}').")
            elif operador == "=":
                # Igual que antes: comparación como texto del valor guardado
                cumple = (lambda c, campo=campo, v=valor_min: str(c.get(campo, "")) == v)
            else:
                if not re.fullmatch(r"-?\d+", valor_min):
                    raise ErrorFiltro(f"Para usar {simbolo} en {nombre} el valor debe ser un número (has puesto '{valor}').")
                numero = int(valor_min)
                # Solo cartas con ese valor numérico; las de valor X (-1) no se comparan
                cumple = (lambda c, campo=campo, n=numero, op=operador:
                          isinstance(c.get(campo), int) and not isinstance(c.get(campo), bool)
                          and c.get(campo) != VALOR_X and _comparar(op, c.get(campo), n))
            descripcion.append(f"{nombre} {simbolo} {valor.strip()}")
        condiciones.append(cumple)
    return condiciones, descripcion


def filtrar_cartas(texto_filtros: str) -> tuple[list[dict], str]:
    """Aplica los filtros de /buscar a todas las cartas. Lanza ErrorFiltro si están mal escritos."""
    condiciones, descripcion = construir_condiciones(parsear_filtros(texto_filtros))
    cartas = [carta for carta in CARTAS if all(cumple(carta) for cumple in condiciones)]
    return cartas, ", ".join(descripcion)


def nombre_para_lista(carta: dict) -> str:
    """Nombre de la carta; las reimpresiones (sin nombre propio) usan el de su original."""
    if carta.get("name"):
        return carta["name"]
    original = cartas_por_codigo.get(carta.get("duplicate_of", ""), {})
    return original.get("name", "?")


def render_pagina_busqueda(token: str, busqueda: dict, pagina: int):
    """Texto HTML y botones de una página de resultados de /buscar."""
    codigos = busqueda["codigos"]
    total_paginas = max(1, -(-len(codigos) // CARTAS_POR_PAGINA))
    pagina = min(max(1, pagina), total_paginas)
    inicio = (pagina - 1) * CARTAS_POR_PAGINA

    texto = (f"Cartas encontradas por la búsqueda '{html.escape(busqueda['descripcion'], quote=False)}': "
             f"{len(codigos)}\n")
    if total_paginas > 1:
        texto += f"Página {pagina}/{total_paginas}\n"
    for codigo in codigos[inicio:inicio + CARTAS_POR_PAGINA]:
        carta = cartas_por_codigo.get(codigo)
        if carta is None:  # desapareció tras una recarga en caliente
            continue
        texto += f"- <b>{html.escape(nombre_para_lista(carta), quote=False)}</b> ({codigo})\n"

    if total_paginas == 1:
        return texto, None
    botones = []
    if pagina > 1:
        botones.append(InlineKeyboardButton("◀ Anterior", callback_data=f"buscar:{token}:{pagina - 1}"))
    botones.append(InlineKeyboardButton(f"{pagina}/{total_paginas}", callback_data="buscar:nada"))
    if pagina < total_paginas:
        botones.append(InlineKeyboardButton("Siguiente ▶", callback_data=f"buscar:{token}:{pagina + 1}"))
    return texto, InlineKeyboardMarkup([botones])


async def buscar_cartas_por_filtro(update: Update, context: CallbackContext) -> None:
    """Maneja el comando /buscar con filtros como tipo, aspecto, coste, etc."""
    parametros = update.message.text.strip().split(maxsplit=1)
    if len(parametros) < 2:
        await responder_temporal(update, AYUDA_BUSCAR, 30)
        return

    try:
        cartas_filtradas, descripcion = filtrar_cartas(parametros[1])
    except ErrorFiltro as e:
        await responder_temporal(update, f"{e}\n\n{AYUDA_BUSCAR}", 30)
        return

    if not cartas_filtradas:
        await responder_temporal(update, f"No se encontraron cartas con los filtros: {descripcion}")
        return

    token = secrets.token_hex(4)
    busqueda = {"descripcion": descripcion, "codigos": [c["code"] for c in cartas_filtradas]}
    BUSQUEDAS_RECIENTES[token] = busqueda
    texto, teclado = render_pagina_busqueda(token, busqueda, 1)
    msg = await update.message.reply_text(texto, parse_mode=ParseMode.HTML, reply_markup=teclado)
    segundos = SEGUNDOS_BUSQUEDA_PAGINADA if teclado else SEGUNDOS_BUSQUEDA_UNA_PAGINA
    asyncio.create_task(auto_delete_message(msg, segundos))
    await borrar_comando(update)


async def paginar_busqueda(update: Update, context: CallbackContext) -> None:
    """Botones ◀ / ▶ de los resultados de /buscar."""
    query = update.callback_query
    partes = (query.data or "").split(":")
    if len(partes) != 3 or not partes[2].isdigit():
        await query.answer()  # botón del número de página: no hace nada
        return
    _, token, pagina = partes
    busqueda = BUSQUEDAS_RECIENTES.get(token)
    if busqueda is None:
        await query.answer("Esta búsqueda ha caducado. Vuelve a lanzar /buscar.", show_alert=True)
        return
    await query.answer()
    texto, teclado = render_pagina_busqueda(token, busqueda, int(pagina))
    try:
        await query.edit_message_text(texto, parse_mode=ParseMode.HTML, reply_markup=teclado)
    except BadRequest as e:
        if "not modified" not in str(e).lower():  # doble pulsación rápida: se ignora
            raise


# ===================================
# BLOQUE FINAL: PUNTO DE ENTRADA MAIN
# ===================================

def main():
    TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
    if not TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN no esta configurado (variable de entorno o .env).")
    application = Application.builder().token(TOKEN).build()
    comandos = {
        "ayuda": ayuda,
        "mi_id": mi_id,
        "buscar": buscar_cartas_por_filtro,
        "actualizar": actualizar_servidor,
        "check_update": check_actualizacion,
        "estado_update": estado_actualizacion,
        "reprocesar": reprocesar,
        "fallidas": fallidas,
        "verificar_imagenes": verificar_imagenes,
    }
    for nombre, funcion in comandos.items():
        # Solo mensajes nuevos: al editar un mensaje con un comando, update.message es None
        application.add_handler(CommandHandler(nombre, funcion, filters=filters.UpdateType.MESSAGE))
    application.add_handler(CallbackQueryHandler(paginar_busqueda, pattern=r"^buscar:"))
    application.add_handler(InlineQueryHandler(inline_query_handler))
    application.add_error_handler(error_handler)
    application.run_polling()


if __name__ == "__main__":
    main()
