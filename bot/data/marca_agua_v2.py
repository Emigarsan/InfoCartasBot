import json
import requests
from cachetools import TTLCache
from io import BytesIO
from PIL import Image
import os
import sys
import time
from datetime import datetime

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# Configuración de caché
cache_cartas = TTLCache(maxsize=100, ttl=1800)
marca_agua_path = "marca_agua.png"
IMAGE_URLS = [
    "https://cdn.jsdelivr.net/gh/alaintxu/mc-ocr@main/images/accepted/{codigo}.webp",
    # Respaldo: jsDelivr devuelve 403 de forma intermitente (rate limit)
    "https://raw.githubusercontent.com/alaintxu/mc-ocr/main/images/accepted/{codigo}.webp",
]
REQUEST_TIMEOUT = (10, 60)
PROGRESS_EVERY = 25
FAILED_CARDS_FILE = "failed_cards.json"

# Cargar identificadores ya presentes para evitar descargas duplicadas
def cargar_ids_existentes(path="IC_file_id_cache.json"):
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return set(json.load(f).keys())
    return set()

# Registro de fallos de la ultima ejecucion (informativo: no bloquea reintentos)
def guardar_tarjetas_fallidas(failed_dict, path=FAILED_CARDS_FILE):
    """Guarda el registro de tarjetas que han fallado en la ejecucion actual."""
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(failed_dict, f, ensure_ascii=False, indent=2)
    except IOError as e:
        print(f"⚠️ Error al guardar tarjetas fallidas: {e}", flush=True)

def registrar_fallo_tarjeta(codigo, error_msg, failed_dict):
    """Registra una tarjeta fallida con timestamp y mensaje de error."""
    failed_dict[codigo] = {
        "timestamp": datetime.now().isoformat(),
        "error": str(error_msg)
    }
    guardar_tarjetas_fallidas(failed_dict)

IDS_DESCARGADOS = cargar_ids_existentes()
TARJETAS_FALLIDAS = {}

# Cargar cartas y traducciones desde archivos JSON
def cargar_datos():
    archivos = ["marvelcdb_spanish.json", "types.json", "factions.json", "sets.json", "packs.json"]
    datos = {}
    for archivo in archivos:
        with open(archivo, "r", encoding="utf-8") as f:
            datos[archivo] = json.load(f)
    return datos

datos = cargar_datos()
CARTAS = datos["marvelcdb_spanish.json"]["cartas"]

# Índice de cartas por código
cartas_por_codigo = {carta['code']: carta for carta in CARTAS if 'code' in carta}

def obtener_info_carta(codigo):
    return cartas_por_codigo.get(codigo, None)

def obtener_posicion_optima(imagen, marca_agua, tipo_carta):
    ancho_imagen, alto_imagen = imagen.width, imagen.height
    ancho_marca, alto_marca = marca_agua.width, marca_agua.height

    if alto_imagen > ancho_imagen:  # Imagen vertical
        x = (ancho_imagen // 2) - (ancho_marca // 2)
        if tipo_carta == "Mejora":
            y = alto_imagen * 3 // 10 - (alto_marca // 2)
        elif tipo_carta in ["Aliado", "Esbirro"]:
            y = alto_imagen * 7 // 20 - (alto_marca // 2)
        elif tipo_carta == "Accesorio":
            y = alto_imagen * 5 // 20 - (alto_marca // 2)
            x = (ancho_imagen * 9 // 16) - (ancho_marca // 2)
        elif tipo_carta in ["Héroe", "Alter ego", None]:
            y = alto_imagen * 7 // 20 - (alto_marca // 2)
        else:
            y = alto_imagen * 7 // 20 - (alto_marca // 2)
    else:  # Imagen horizontal
        y = (alto_imagen // 2) - (alto_marca // 2)
        if tipo_carta == "Plan principal":
            x = (ancho_imagen * 3 // 4) - (ancho_marca // 2)
        else:
            x = (ancho_imagen * 1 // 4) - (ancho_marca // 2)
    return (x, y)

_MARCA_AGUA_BASE = None


def cargar_marca_agua_base(path):
    """Carga la marca de agua (con transparencia aplicada) una sola vez."""
    global _MARCA_AGUA_BASE
    if _MARCA_AGUA_BASE is None:
        with Image.open(path) as original:
            marca_agua = original.convert("RGBA")
        alpha = 125
        r, g, b, a = marca_agua.split()
        a = a.point(lambda i: i * (alpha / 255))
        _MARCA_AGUA_BASE = Image.merge("RGBA", (r, g, b, a))
    return _MARCA_AGUA_BASE


def agregar_marca_agua(image_data, marca_agua_path, tipo_carta):
    imagen = None
    marca_agua = None
    try:
        with Image.open(BytesIO(image_data)) as original:
            imagen = original.convert("RGBA")
        marca_agua = cargar_marca_agua_base(marca_agua_path).copy()

        if imagen.height > imagen.width:
            factor = 1 / 2
        else:
            factor = 2 / 3

        max_width = int(imagen.width * factor)
        max_height = int(imagen.height * factor)
        marca_agua.thumbnail((max_width, max_height))

        posicion = obtener_posicion_optima(imagen, marca_agua, tipo_carta)
        imagen.paste(marca_agua, posicion, marca_agua)

        imagen_io = BytesIO()
        imagen.save(imagen_io, format="PNG")
        return imagen_io.getvalue()
    except Exception as e:
        print(f"Error al agregar marca de agua: {e}", flush=True)
        return image_data
    finally:
        # Liberar memoria de PIL en cada carta para no acumularla durante la ejecucion
        if imagen is not None:
            imagen.close()
        if marca_agua is not None:
            marca_agua.close()


def descargar_imagen(codigo_carta):
    """Devuelve (bytes, None) si se descarga, (None, 404) si no existe, o lanza Exception."""
    ultimo_error = None
    for plantilla in IMAGE_URLS:
        url = plantilla.format(codigo=codigo_carta)
        try:
            response = requests.get(url, timeout=REQUEST_TIMEOUT)
        except requests.RequestException as e:
            ultimo_error = e
            continue
        if response.status_code == 200:
            return response.content, None
        if response.status_code == 404:
            return None, 404
        ultimo_error = Exception(f"Error al obtener imagen: {response.status_code}")
    raise ultimo_error


def obtener_imagen(codigo_carta, tipo):
    try:
        imagen_data, estado = descargar_imagen(codigo_carta)
        if estado == 404:
            print(f"Imagen aun no publicada para {codigo_carta}, se reintentara en la proxima actualizacion", flush=True)
            return None
        return agregar_marca_agua(imagen_data, marca_agua_path, tipo)
    except requests.RequestException as e:
        error_msg = f"Red: {str(e)}"
        registrar_fallo_tarjeta(codigo_carta, error_msg, TARJETAS_FALLIDAS)
        print(f"Error de red al obtener imagen de {codigo_carta}: {e}", flush=True)
        return None
    except Exception as e:
        error_msg = f"Procesamiento: {str(e)}"
        registrar_fallo_tarjeta(codigo_carta, error_msg, TARJETAS_FALLIDAS)
        print(f"Error al obtener imagen de {codigo_carta}: {e}", flush=True)
        return None

def procesar_carta(codigo, tipo):
    info = obtener_info_carta(codigo)
    if not info:
        error_msg = "Carta no encontrada en base de datos"
        registrar_fallo_tarjeta(codigo, error_msg, TARJETAS_FALLIDAS)
        print(f"No se encontró información para la carta {codigo}", flush=True)
        return

    inicio = time.perf_counter()
    print(f"Procesando {codigo}...", flush=True)
    imagen_con_marca = obtener_imagen(codigo, tipo)
    if imagen_con_marca:
        try:
            os.makedirs("imagenes_con_marca", exist_ok=True)
            with open(f"imagenes_con_marca/{codigo}.png", "wb") as f:
                f.write(imagen_con_marca)
            elapsed = time.perf_counter() - inicio
            print(f"Imagen guardada: {codigo}.png en {elapsed:.1f}s", flush=True)
        except Exception as e:
            error_msg = f"Guardar: {str(e)}"
            registrar_fallo_tarjeta(codigo, error_msg, TARJETAS_FALLIDAS)
            print(f"Error al guardar la imagen de {codigo}: {e}", flush=True)
    else:
        elapsed = time.perf_counter() - inicio
        print(f"No se pudo obtener la imagen para {codigo} tras {elapsed:.1f}s", flush=True)

def descargar_cartas_con_marca():
    total = len(cartas_por_codigo)
    pendientes_procesables = [
        codigo for codigo in sorted(cartas_por_codigo.keys())
        if codigo not in IDS_DESCARGADOS and "duplicate_of" not in cartas_por_codigo[codigo]
    ]

    print(f"Iniciando generacion de imagenes: {total} cartas totales", flush=True)
    print(f"Cartas ya cacheadas: {len(IDS_DESCARGADOS)}", flush=True)
    print(f"Cartas a intentar procesar: {len(pendientes_procesables)}", flush=True)

    if not pendientes_procesables:
        print("No hay cartas nuevas para procesar.", flush=True)
        guardar_tarjetas_fallidas(TARJETAS_FALLIDAS)
        return

    started = time.perf_counter()
    processed = 0

    for index, codigo in enumerate(pendientes_procesables, start=1):
        carta = cartas_por_codigo[codigo]
        tipo = carta.get("type_code")
        procesar_carta(codigo, tipo)
        processed += 1

        if index == 1 or index % PROGRESS_EVERY == 0:
            elapsed = time.perf_counter() - started
            print(f"Progreso: {index}/{len(pendientes_procesables)} cartas pendientes, {processed} procesadas, {elapsed:.1f}s", flush=True)

    elapsed = time.perf_counter() - started
    print(f"Finalizado: {processed} procesadas, {elapsed:.1f}s en total", flush=True)
    guardar_tarjetas_fallidas(TARJETAS_FALLIDAS)
    if TARJETAS_FALLIDAS:
        print(f"⚠️  Hay {len(TARJETAS_FALLIDAS)} tarjetas con error en esta ejecucion (ver failed_cards.json). Se reintentaran en la proxima.", flush=True)

if __name__ == "__main__":
    descargar_cartas_con_marca()
