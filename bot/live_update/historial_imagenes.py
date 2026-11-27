"""Historial persistente de cartas cuya imagen no se ha podido generar, subir o usar.

Lo comparten los scripts de imágenes (bot/data/marca_agua_v2.py y
bot/data/telegram_imagenes.py), el soft updater y los comandos de admin del bot.
El historial es informativo: las cartas se siguen reintentando en cada
actualización; solo sirve para distinguir las que fallan de forma repetida de
las que simplemente aún no tienen imagen publicada.

Formato de bot/data/failed_cards.json:
    {
      "60035": {
        "estado": "error",
        "intentos": 3,               # fallos consecutivos (se borra al acertar)
        "primer_fallo": "2026-11-20T10:00:00",
        "ultimo_fallo": "2026-11-27T10:00:00",
        "ultimo_error": "HTTP 403"
      }
    }
"""
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterable, List, Optional

HISTORIAL_FILE = Path(__file__).resolve().parent.parent / "data" / "failed_cards.json"

# Estados posibles
NO_PUBLICADA = "no_publicada"   # 404 en el origen: la imagen aún no existe
ERROR = "error"                 # fallo al descargar o al poner la marca de agua
ERROR_SUBIDA = "error_subida"   # la imagen se generó pero no se pudo subir a Telegram
IMAGEN_ROTA = "imagen_rota"     # el file_id guardado ya no funciona (/verificar_imagenes)

ESTADOS_DE_DESCARGA = {NO_PUBLICADA, ERROR}
DESCRIPCION_ESTADOS = {
    ERROR: "Error al descargar/procesar",
    ERROR_SUBIDA: "Error al subir a Telegram",
    IMAGEN_ROTA: "Imagen rota en Telegram",
    NO_PUBLICADA: "Imagen aún no publicada",
}
UMBRAL_REPETIDO = 3  # a partir de cuántos fallos seguidos se considera que "falla siempre"

Historial = Dict[str, Dict[str, object]]


def cargar(path: Path = HISTORIAL_FILE) -> Historial:
    """Carga el historial; acepta el formato antiguo ({codigo: {timestamp, error}})."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            datos = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}
    if not isinstance(datos, dict):
        return {}

    historial: Historial = {}
    for codigo, entrada in datos.items():
        if not isinstance(entrada, dict):
            continue
        if "estado" not in entrada:  # formato antiguo
            fecha = entrada.get("timestamp", "")
            entrada = {
                "estado": ERROR,
                "intentos": 1,
                "primer_fallo": fecha,
                "ultimo_fallo": fecha,
                "ultimo_error": entrada.get("error", ""),
            }
        historial[codigo] = entrada
    return historial


def guardar(historial: Historial, path: Path = HISTORIAL_FILE) -> None:
    """Guarda de forma atómica (no deja el archivo a medias si el proceso muere)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporal = path.with_suffix(".tmp")
    with open(temporal, "w", encoding="utf-8") as f:
        json.dump(historial, f, ensure_ascii=False, indent=2, sort_keys=True)
    os.replace(temporal, path)


def registrar_fallo(historial: Historial, codigo: str, estado: str, error: object) -> Dict[str, object]:
    """Añade un fallo. Si cambia de estado, el contador empieza de nuevo."""
    ahora = datetime.now().isoformat(timespec="seconds")
    anterior = historial.get(codigo)
    if anterior and anterior.get("estado") == estado:
        anterior["intentos"] = int(anterior.get("intentos", 0)) + 1
        anterior["ultimo_fallo"] = ahora
        anterior["ultimo_error"] = str(error)
        return anterior
    historial[codigo] = {
        "estado": estado,
        "intentos": 1,
        "primer_fallo": ahora,
        "ultimo_fallo": ahora,
        "ultimo_error": str(error),
    }
    return historial[codigo]


def registrar_exito(historial: Historial, codigo: str, solo_estados: Optional[Iterable[str]] = None) -> bool:
    """Quita una carta del historial. Con solo_estados, solo si está en uno de ellos."""
    entrada = historial.get(codigo)
    if not entrada:
        return False
    if solo_estados is not None and entrada.get("estado") not in set(solo_estados):
        return False
    del historial[codigo]
    return True


def limpiar(historial: Historial, codigos_validos: Iterable[str], codigos_con_imagen: Iterable[str]) -> List[str]:
    """Quita entradas de cartas que ya no existen o que ya tienen imagen funcionando."""
    validos = set(codigos_validos)
    con_imagen = set(codigos_con_imagen)
    quitar = [
        codigo for codigo, entrada in historial.items()
        if codigo not in validos
        or (codigo in con_imagen and entrada.get("estado") != IMAGEN_ROTA)
    ]
    for codigo in quitar:
        del historial[codigo]
    return quitar


def agrupar(historial: Historial) -> Dict[str, List[str]]:
    """Códigos por estado, ordenados de más a menos fallos seguidos."""
    grupos: Dict[str, List[str]] = {}
    for codigo, entrada in historial.items():
        grupos.setdefault(str(entrada.get("estado", ERROR)), []).append(codigo)
    for codigos in grupos.values():
        codigos.sort(key=lambda c: (-int(historial[c].get("intentos", 0)), c))
    return grupos


def repetidos(historial: Historial, umbral: int = UMBRAL_REPETIDO) -> List[str]:
    """Cartas con errores reales (no 'aún no publicada') que llevan umbral o más fallos seguidos."""
    return sorted(
        (c for c, e in historial.items() if e.get("estado") != NO_PUBLICADA and int(e.get("intentos", 0)) >= umbral),
        key=lambda c: (-int(historial[c].get("intentos", 0)), c),
    )


def resumen_corto(historial: Historial, umbral: int = UMBRAL_REPETIDO) -> str:
    """Resumen de pocas líneas para el final de /actualizar."""
    if not historial:
        return "Imágenes: ninguna carta pendiente ni con errores."
    grupos = agrupar(historial)
    lineas = ["Imágenes con problemas:"]
    for estado in (ERROR, ERROR_SUBIDA, IMAGEN_ROTA, NO_PUBLICADA):
        if grupos.get(estado):
            lineas.append(f"- {DESCRIPCION_ESTADOS[estado]}: {len(grupos[estado])}")
    fallan_siempre = repetidos(historial, umbral)
    if fallan_siempre:
        lista = ", ".join(fallan_siempre[:15]) + (" ..." if len(fallan_siempre) > 15 else "")
        lineas.append(f"- Fallan siempre (≥{umbral} seguidos): {lista}")
    lineas.append("Detalle con /fallidas")
    return "\n".join(lineas)
