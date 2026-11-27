# =========================================
# BLOQUE 1: CARGA DE DATOS Y DEFINICIONES
# =========================================
import html
import json
import logging
import asyncio
import re
import unicodedata
import os
from pathlib import Path
from typing import Optional
from threading import Lock
from queue import Empty, Queue
from dotenv import load_dotenv
from rapidfuzz import process, fuzz
from telegram import Update, Message, InlineQueryResultPhoto, InputTextMessageContent, InlineQueryResultCachedPhoto, InlineQueryResultArticle
from telegram.ext import Application, CommandHandler, CallbackContext, InlineQueryHandler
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

# Configuración de caché para cartas e imágenes
cache_cartas = TTLCache(maxsize=100, ttl=1800)
cache_imagenes = TTLCache(maxsize=100, ttl=600)

# Carga los archivos JSON necesarios con datos del juego
def cargar_datos():
    archivos = ["marvelcdb_spanish.json", "types.json", "factions.json", "sets.json", "packs.json"]
    datos = {}
    for archivo in archivos:
        with open(BASE_DIR / "data" / archivo, "r", encoding="utf-8") as f:
            datos[archivo] = json.load(f)
    return datos

# Cache de IDs de archivo previamente enviados en Telegram
with open(BASE_DIR / "data" / "IC_file_id_cache.json", encoding="utf-8") as f:
    cache_file_ids = json.load(f)

# Diccionarios y estructuras de datos

datos = cargar_datos()
CARTAS = datos["marvelcdb_spanish.json"]["cartas"]

trad_tipos = {t['code']: t['name'] for t in datos["types.json"]}; trad_tipos[''] = ''
trad_aspecto = {a['code']: a['name'] for a in datos["factions.json"]}; trad_aspecto[''] = ''
trad_sets = {s['code']: s['name'] for s in datos["sets.json"]}; trad_sets[''] = ''
trad_packs = {p['code']: p['name'] for p in datos["packs.json"]}; trad_packs[''] = ''

cartas_por_nombre = {}
cartas_por_codigo = {carta['code']: carta for carta in CARTAS if 'code' in carta}

# Indexa las cartas por nombre, incluyendo nombres secundarios (subname)
for carta in CARTAS:
    nombre = carta.get("name", "").lower()
    if len(nombre) > 2:
        cartas_por_nombre.setdefault(nombre, []).append(carta)
    if "subname" in carta:
        nombre_sub = f"{nombre} {carta['subname'].lower()}"
        cartas_por_nombre.setdefault(nombre_sub, []).append(carta)

# Diccionario para representar las etapas del juego
etapas = {'I': 1, 'II': 2, 'III': 3, 'IV': 4, 'A': 'A', 'B': 'B'}

# Preprocesamiento: crea una versión normalizada de nombres de cartas
cartas_por_nombre_norm = {}
def normalize(text: str) -> str:
    text = text.lower()
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9\s]", "", text).strip()

for nombre, cartas in cartas_por_nombre.items():
    clave = normalize(nombre)
    cartas_por_nombre_norm.setdefault(clave, []).extend(cartas)


def recargar_datos_en_memoria() -> None:
    """Recarga datos y cache en memoria sin reiniciar el proceso del bot."""
    global datos
    global CARTAS
    global trad_tipos
    global trad_aspecto
    global trad_sets
    global trad_packs
    global cartas_por_nombre
    global cartas_por_codigo
    global cartas_por_nombre_norm
    recargar_cache_file_ids()

    nuevos_datos = cargar_datos()
    nuevas_cartas = nuevos_datos["marvelcdb_spanish.json"]["cartas"]
    nuevos_tipos = {t["code"]: t["name"] for t in nuevos_datos["types.json"]}
    nuevos_tipos[""] = ""
    nuevos_aspectos = {a["code"]: a["name"] for a in nuevos_datos["factions.json"]}
    nuevos_aspectos[""] = ""
    nuevos_sets = {s["code"]: s["name"] for s in nuevos_datos["sets.json"]}
    nuevos_sets[""] = ""
    nuevos_packs = {p["code"]: p["name"] for p in nuevos_datos["packs.json"]}
    nuevos_packs[""] = ""

    nuevas_cartas_por_nombre = {}
    nuevas_cartas_por_codigo = {carta["code"]: carta for carta in nuevas_cartas if "code" in carta}
    for carta in nuevas_cartas:
        nombre = carta.get("name", "").lower()
        if len(nombre) > 2:
            nuevas_cartas_por_nombre.setdefault(nombre, []).append(carta)
        if "subname" in carta:
            nombre_sub = f"{nombre} {carta['subname'].lower()}"
            nuevas_cartas_por_nombre.setdefault(nombre_sub, []).append(carta)

    nuevas_norm = {}
    for nombre, cartas in nuevas_cartas_por_nombre.items():
        clave = normalize(nombre)
        nuevas_norm.setdefault(clave, []).extend(cartas)

    datos = nuevos_datos
    CARTAS = nuevas_cartas
    trad_tipos = nuevos_tipos
    trad_aspecto = nuevos_aspectos
    trad_sets = nuevos_sets
    trad_packs = nuevos_packs
    cartas_por_nombre = nuevas_cartas_por_nombre
    cartas_por_codigo = nuevas_cartas_por_codigo
    cartas_por_nombre_norm = nuevas_norm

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
    
- */buscar* filtro=valor - Filtros por tipo, aspecto, rasgo, pack, set, coste, INT, ATQ, DEF y/o Vida, separado por comas.

    Ejemplo: /buscar set=SP//dr, tipo=evento, coste=2

- */ayuda* - Muestra esta ayuda.
- */mi_id* - Muestra tu ID de Telegram.
- */actualizar* - (Admin) Actualiza datos desde GitHub y recarga en memoria sin reiniciar.
- */actualizar force* - (Admin) Fuerza la actualización completa aunque no haya cambios remotos.
- */check_update* - (Admin) Comprueba si hay cambios remotos sin aplicar actualización.
- */estado_update* - (Admin) Estado de la actualización en caliente, backups y logs.
- */fallidas* - (Admin) Cartas con problemas de imagen (errores repetidos, no publicadas...).
- */reprocesar* códigos - (Admin) Vuelve a generar y subir la imagen de esas cartas.
- */verificar_imagenes* [códigos] - (Admin) Comprueba que las imágenes guardadas siguen funcionando.'''
    msg = await update.message.reply_text(mensaje, parse_mode="Markdown", )
    asyncio.create_task(auto_delete_message(msg, 60))
    await update.message.delete()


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


async def actualizar_servidor(update: Update, context: CallbackContext) -> None:
    """Ejecuta actualización en caliente y recarga datos en memoria si hubo cambios."""
    if not usuario_autorizado(update):
        msg = await update.message.reply_text("No tienes permisos para este comando.", )
        asyncio.create_task(auto_delete_message(msg, 10))
        await update.message.delete()
        return

    acquired = UPDATE_LOCK.acquire(blocking=False)
    if not acquired:
        msg = await update.message.reply_text("Ya hay una actualización en curso. Espera a que termine.", )
        asyncio.create_task(auto_delete_message(msg, 10))
        await update.message.delete()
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
            recargar_datos_en_memoria()
            resumen = [
                "Actualización completada y datos recargados en memoria.",
                f"Repositorios actualizados: {', '.join(result['updated_repos'])}",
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
            await status_msg.edit_text("No se detectaron cambios en los repositorios. No se recargaron datos. Usa /actualizar force para forzar ejecución.")
    except Exception as e:
        logging.exception("Fallo en actualización en caliente")
        await editar_estado(status_msg, f"Error inesperado al actualizar: {e}")
    finally:
        UPDATE_LOCK.release()
        await update.message.delete()


async def estado_actualizacion(update: Update, context: CallbackContext) -> None:
    """Muestra estado rápido de configuración de actualización en caliente."""
    if not usuario_autorizado(update):
        msg = await update.message.reply_text("No tienes permisos para este comando.", )
        asyncio.create_task(auto_delete_message(msg, 10))
        await update.message.delete()
        return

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
    msg = await update.message.reply_text(mensaje, )
    asyncio.create_task(auto_delete_message(msg, 20))
    await update.message.delete()


async def check_actualizacion(update: Update, context: CallbackContext) -> None:
    """Comprueba si hay cambios remotos sin ejecutar la actualización completa."""
    if not usuario_autorizado(update):
        msg = await update.message.reply_text("No tienes permisos para este comando.", )
        asyncio.create_task(auto_delete_message(msg, 10))
        await update.message.delete()
        return

    status_msg = await update.message.reply_text("Comprobando cambios remotos...", )
    try:
        result = await asyncio.to_thread(check_soft_update, BASE_DIR)
        if result["status"] == "error":
            texto = "Error al comprobar cambios:\n" + "\n".join(result["messages"][-5:])
            await status_msg.edit_text(texto)
            return

        if result["changes_detected"]:
            texto = "Hay cambios pendientes en:\n"
            texto += "\n".join(f"- {repo}" for repo in result["repos_with_changes"])
            texto += "\n\nUsa /actualizar para aplicarlos y recargar en memoria."
            await status_msg.edit_text(texto)
        else:
            await status_msg.edit_text("No hay cambios remotos en los repositorios configurados.")
    except Exception as e:
        logging.exception("Fallo en check de actualización")
        await status_msg.edit_text(f"Error inesperado al comprobar cambios: {e}")
    finally:
        await update.message.delete()


# ==========================================================
# BLOQUE 2b: COMANDOS ADMIN DE MANTENIMIENTO DE IMÁGENES
# ==========================================================

MAX_CODIGOS_REPROCESAR = 50
CONCURRENCIA_VERIFICACION = 8


async def responder_temporal(update: Update, texto: str, segundos: int = 10) -> None:
    """Responde con un mensaje que se borra solo y elimina el comando del usuario."""
    msg = await update.message.reply_text(recortar_texto(texto))
    asyncio.create_task(auto_delete_message(msg, segundos))
    try:
        await update.message.delete()
    except BadRequest as e:
        logging.warning("No se pudo borrar el comando: %s", e)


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


def recargar_cache_file_ids() -> None:
    global cache_file_ids
    with open(BASE_DIR / "data" / "IC_file_id_cache.json", encoding="utf-8") as f:
        cache_file_ids = json.load(f)


async def reprocesar(update: Update, context: CallbackContext) -> None:
    """/reprocesar <códigos>: vuelve a generar y subir la imagen de cartas concretas."""
    if not usuario_autorizado(update):
        await responder_temporal(update, "No tienes permisos para este comando.")
        return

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
        try:
            await update.message.delete()
        except BadRequest:
            pass


async def fallidas(update: Update, context: CallbackContext) -> None:
    """/fallidas: lista las cartas con problemas de imagen según el historial."""
    if not usuario_autorizado(update):
        await responder_temporal(update, "No tienes permisos para este comando.")
        return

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


async def verificar_imagenes(update: Update, context: CallbackContext) -> None:
    """/verificar_imagenes [códigos]: comprueba con Telegram que los file_id guardados siguen funcionando."""
    if not usuario_autorizado(update):
        await responder_temporal(update, "No tienes permisos para este comando.")
        return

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
        try:
            await update.message.delete()
        except BadRequest:
            pass


async def mi_id(update: Update, context: CallbackContext) -> None:
    """Devuelve el ID de Telegram del usuario que ejecuta el comando."""
    user = update.effective_user
    if not user:
        msg = await update.message.reply_text("No pude obtener tu ID.")
        asyncio.create_task(auto_delete_message(msg, 10))
        await update.message.delete()
        return

    msg = await update.message.reply_text(f"Tu Telegram ID es: {user.id}")
    asyncio.create_task(auto_delete_message(msg, 30))
    await update.message.delete()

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

def buscar_coincidencias_exactas(nombre_base, cartas_por_nombre_norm, seen):
    """Primero busca substring directo, luego fuzzy con token_set_ratio."""
    nombre_base_norm = normalize(nombre_base)
    coincidencias = []
    for clave_norm, lista in cartas_por_nombre_norm.items():
        if nombre_base_norm in clave_norm:
            for carta in lista:
                key = json.dumps(carta, sort_keys=True)
                if key not in seen:
                    seen.add(key); coincidencias.append(carta)
    if not coincidencias:
        mejores = process.extract(nombre_base_norm, list(cartas_por_nombre_norm.keys()), scorer=fuzz.token_set_ratio, limit=10)
        for match, score, _ in mejores:
            if score >= 90:
                for carta in cartas_por_nombre_norm[match]:
                    key = json.dumps(carta, sort_keys=True)
                    if key not in seen:
                        seen.add(key); coincidencias.append(carta)
    return coincidencias

def buscar_coincidencias_relajadas(nombre_base, cartas_por_nombre_norm, seen):
    """Similar a la anterior pero usando fuzzy parcial (partial_ratio)."""
    nombre_base_norm = normalize(nombre_base)
    coincidencias = []
    for clave_norm, lista in cartas_por_nombre_norm.items():
        if nombre_base_norm in clave_norm:
            for carta in lista:
                key = json.dumps(carta, sort_keys=True)
                if key not in seen:
                    seen.add(key); coincidencias.append(carta)
    mejores = process.extract(nombre_base_norm, list(cartas_por_nombre_norm.keys()), scorer=fuzz.partial_ratio, limit=10)
    for match, score, _ in mejores:
        if score >= 80:
            for carta in cartas_por_nombre_norm[match]:
                key = json.dumps(carta, sort_keys=True)
                if key not in seen:
                    seen.add(key); coincidencias.append(carta)
    return coincidencias

def filtrar_por_etapa(coincidencias, etapa):
    return [c for c in coincidencias if c.get("stage") == etapa] if etapa else coincidencias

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
    fases = {"1": "I", "2": "II", "3": "III", "4": "IV", "A": "A", "B": "B", "sin": ""}
    nombre = carta['name']
    stage = fases.get(str(carta.get('stage', 'sin')))
    if nombre == "Espiral":
        return f"{nombre} {stage} {carta['traits'].split('.')[0]}"
    elif nombre in ["El Coleccionista", "Barón Zemo"] and stage in ["A", "B"]:
        return f"{nombre} {stage} {carta['traits'].split('.')[1]}"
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

async def buscar_cartas_por_filtro(update: Update, context: CallbackContext) -> None:
    """Maneja el comando /buscar con filtros como tipo, aspecto, coste, etc."""
    parametros = update.message.text.strip().split(maxsplit=1)
    if len(parametros) < 2:
        msg = await update.message.reply_text("Debes proporcionar al menos un filtro de búsqueda.", parse_mode="Markdown", )
        asyncio.create_task(auto_delete_message(msg, 10))
        await update.message.delete()
        return

    filtros_texto = parametros[1]
    filtros = {}
    for parametro in filtros_texto.split(","):
        clave_valor = parametro.strip().split("=", 1)
        if len(clave_valor) == 2:
            filtros[clave_valor[0].strip().lower()] = clave_valor[1].strip().lower()

    if not filtros:
        msg = await update.message.reply_text("No se encontraron filtros válidos.", parse_mode="Markdown", )
        asyncio.create_task(auto_delete_message(msg, 10))
        await update.message.delete()
        return

    cartas_filtradas = [carta for carta in CARTAS if cumple_filtros(carta, filtros)]

    if not cartas_filtradas:
        msg = await update.message.reply_text("No se encontraron cartas con los filtros proporcionados.", parse_mode="Markdown", )
        asyncio.create_task(auto_delete_message(msg, 10))
        await update.message.delete()
        return

    filtros_html = html.escape(", ".join(f"{k}={v}" for k, v in filtros.items()), quote=False)
    mensaje = f"Cartas encontradas por la búsqueda '{filtros_html}':\n"
    for carta in cartas_filtradas[:10]:
        mensaje += f"- <b>{html.escape(carta.get('name', ''), quote=False)}</b> ({carta['code']})\n"
    if len(cartas_filtradas) > 10:
        mensaje += f"\nSe encontraron {len(cartas_filtradas)} cartas. Usa filtros más específicos."

    msg = await update.message.reply_text(mensaje, parse_mode=ParseMode.HTML)
    asyncio.create_task(auto_delete_message(msg, 40))
    await update.message.delete()


def cumple_filtros(carta, filtros):
    """Evalúa si una carta cumple con todos los filtros proporcionados."""
    for clave, valor in filtros.items():
        if clave == "tipo" and trad_tipos.get(carta.get("type_code", ''), '').lower() != valor:
            return False
        elif clave == "coste" and str(carta.get("cost", '')) != str(valor):
            return False
        elif clave == "atq" and str(carta.get("attack", '')) != str(valor):
            return False
        elif clave == "int" and str(carta.get("thwart", '')) != str(valor):
            return False
        elif clave == "def" and str(carta.get("defense", '')) != str(valor):
            return False
        elif clave == "vida" and str(carta.get("health", '')) != str(valor):
            return False
        elif clave == "aspecto" and trad_aspecto.get(carta.get("faction_code", ''), '').lower() != valor:
            return False
        elif clave == "set" and trad_sets.get(carta.get("set_code", ''), '').lower() != valor:
            return False
        elif clave == "pack" and trad_packs.get(carta.get("pack_code", ''), '').lower() != valor:
            return False
        elif clave == "rasgo":
            rasgos = [r.strip().lower().rstrip(".") for r in carta.get("traits", "").split(". ")]
            if valor not in rasgos:
                return False
    return True


# ===================================
# BLOQUE FINAL: PUNTO DE ENTRADA MAIN
# ===================================

def main():
    TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
    if not TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN no esta configurado (variable de entorno o .env).")
    application = Application.builder().token(TOKEN).build()
    application.add_handler(CommandHandler("ayuda", ayuda))
    application.add_handler(CommandHandler("mi_id", mi_id))
    application.add_handler(CommandHandler("buscar", buscar_cartas_por_filtro))
    application.add_handler(CommandHandler("actualizar", actualizar_servidor))
    application.add_handler(CommandHandler("check_update", check_actualizacion))
    application.add_handler(CommandHandler("estado_update", estado_actualizacion))
    application.add_handler(CommandHandler("reprocesar", reprocesar))
    application.add_handler(CommandHandler("fallidas", fallidas))
    application.add_handler(CommandHandler("verificar_imagenes", verificar_imagenes))
    application.add_handler(InlineQueryHandler(inline_query_handler))
    application.add_error_handler(error_handler)
    application.run_polling()


if __name__ == "__main__":
    main()
