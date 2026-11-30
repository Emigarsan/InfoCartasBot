# Historial de imágenes con problemas

## Qué es

`bot/data/failed_cards.json` guarda las cartas cuya imagen no se ha podido generar, subir o usar. Lo gestiona `bot/live_update/historial_imagenes.py`, que comparten:

- `bot/data/marca_agua_v2.py`: descarga y marca de agua.
- `bot/data/telegram_imagenes.py`: subida a Telegram.
- El bot: los comandos `/fallidas`, `/reprocesar` y `/verificar_imagenes`, y el resumen al final de `/actualizar`.

**El historial es informativo.** Todas las cartas sin imagen se siguen reintentando en cada `/actualizar`. Sirve para distinguir las que fallan una y otra vez de las que simplemente aún no tienen imagen publicada.

## Estados

| Estado | Cuándo se registra | Qué suele significar |
|--------|--------------------|----------------------|
| `no_publicada` | El origen devuelve 404 | La imagen aún no existe. Es normal en cartas recién añadidas |
| `error` | Fallo de red, HTTP distinto de 404/200, o error al poner la marca de agua | Problema temporal del CDN o imagen corrupta en el origen |
| `error_subida` | La imagen se generó, pero Telegram rechazó la subida o no respondió | Flood control, red o token |
| `imagen_rota` | `/verificar_imagenes` comprobó que el `file_id` guardado ya no funciona | Hay que volver a subirla con `/reprocesar` |

Una carta sale del historial en cuanto se resuelve: al generarse bien (`no_publicada` y `error`) o al subirse bien (todos los estados). También salen las cartas que ya no existen en la base de datos.

## Formato

```json
{
  "60035": {
    "estado": "error",
    "intentos": 3,
    "primer_fallo": "2026-11-20T10:00:00",
    "ultimo_fallo": "2026-11-27T10:00:00",
    "ultimo_error": "HTTP 403"
  }
}
```

`intentos` cuenta los fallos seguidos en el mismo estado. Si el estado cambia (por ejemplo, de `error` a `error_subida`), el contador vuelve a 1. Las cartas con 3 o más fallos seguidos, salvo las `no_publicada`, aparecen como **"fallan siempre"** en el resumen de `/actualizar`.

El archivo del formato antiguo (`{"código": {"timestamp", "error"}}`) se convierte solo la primera vez que se lee.

## Comandos de admin

- **`/fallidas`**: lista las cartas del historial agrupadas por estado, con el último error, y da un `/reprocesar ...` listo para copiar.
- **`/reprocesar <códigos>`**: vuelve a generar y subir la imagen solo de esas cartas, sin tocar los repositorios ni los JSON. Hace antes un backup. El `file_id` antiguo se mantiene hasta que la nueva subida sale bien, así que si falla la carta no queda peor que antes. Si pides una reimpresión (`duplicate_of`), se reprocesa la carta original. Máximo 50 cartas por comando.
- **`/verificar_imagenes [códigos]`**: pregunta a Telegram (`getFile`) si cada `file_id` guardado sigue siendo válido. Sin códigos, comprueba toda la caché (unas 4000 imágenes, alrededor de un minuto). Las rotas se apuntan como `imagen_rota` y se da el `/reprocesar` para arreglarlas.

`/actualizar`, `/reprocesar` y `/verificar_imagenes` no pueden ejecutarse a la vez.

## Uso manual (sin el bot)

Desde `bot/data`:

```bash
python marca_agua_v2.py              # todas las cartas sin imagen
python marca_agua_v2.py 50039 60035  # solo esas (aunque ya tengan imagen)
python telegram_imagenes.py          # sube todas las pendientes
python telegram_imagenes.py 50039    # sube esa y sustituye su file_id
```

`telegram_imagenes.py` necesita las variables `TELEGRAM_BOT_TOKEN` y `TELEGRAM_UPLOAD_CHAT_ID`.

## Imágenes temporales

`marca_agua_v2.py` deja los PNG en `bot/data/imagenes_con_marca/` solo hasta que se suben. El bot no usa esos archivos: envía las cartas con el `file_id`, que vive en los servidores de Telegram.

- `telegram_imagenes.py` borra cada PNG en cuanto su `file_id` queda guardado en `IC_file_id_cache.json`.
- Al terminar `/actualizar` o `/reprocesar`, haya ido bien o mal, se borran los PNG que queden (los que no se pudieron subir) y la carpeta. Esas cartas no tienen `file_id` y se vuelven a generar en la próxima actualización.

Mientras dura la actualización, la carpeta llega a ocupar unos 1,1 MB por cada carta pendiente.
