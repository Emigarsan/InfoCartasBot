# Registro de decisiones: puntos 4, 5 y 6

Este archivo recoge los cambios hechos sin supervisión. En cada caso dudoso se eligió la opción más conservadora y aquí se explica por qué, para que puedas revisarlo o revertirlo.

**No se ha hecho ningún commit.** Los puntos 1 y 2 ya estaban en tu commit `93c1227`. Los cambios de los puntos 4, 5 y 6 están en la copia de trabajo, sin confirmar:
- modificados: `bot/main.py`, `pipeline/merge_json.py`, `README.md`, `README.es.md`, `ARCHITECTURE.md` y `.env.example`;
- nuevos: la carpeta `tests/` y este archivo.

Revisa con `git diff` y haz commit cuando te parezca. Este archivo no está pensado para quedarse en el repo: bórralo cuando lo hayas leído.

## Resumen rápido

| Punto | Estado | Verificación |
|---|---|---|
| 4.1–4.5 Calidad de código | Hecho | Foto antes/después idéntica (7900 búsquedas, 3903 fichas...) |
| 5.1 Tests | Hecho: 78 tests | `python -m unittest discover tests` → OK |
| 5.2 Documentación | Hecho | README (es/en), ARCHITECTURE y .env.example |
| 6.1 `/buscar` flexible y paginado | Hecho | Los 718 casos que antes daban resultados siguen dando lo mismo |
| 6.2 Aviso de cartas nuevas | Hecho (solo publica si configuras `TELEGRAM_NEWS_CHAT_ID`) | Tests con Telegram simulado |
| Extra: búsqueda por etapa rota | Arreglado | 147 búsquedas que no daban nada ahora funcionan |
| Extra: comandos al editar mensajes | Arreglado | Comprobado en el registro real de comandos |

**Nada se ha probado contra Telegram real.** Todo se probó con objetos simulados y con el arranque real de `main()` sin conexión. Cuando lo despliegues, **reinicia el bot** (los cambios están en `main.py`) y prueba a mano:
1. `/buscar tipo=aliado` y pulsa "Siguiente ▶".
2. `/buscar color=rojo`: debe explicar el error.
3. `@InfoCartas_bot Rino II`: antes no salía nada.
4. Un `/actualizar force`: el resumen debe incluir la línea "Cartas nuevas: ...".

---

## Punto 4: calidad del código de `bot/main.py`

**Cómo se verificó:** antes de tocar nada se guardó una "foto" del comportamiento del bot:
- todos los índices de búsqueda;
- 7900 búsquedas: todos los nombres, prefijos de 1 a 4 letras, 800 nombres con erratas, villanos con etapa I/II/III/A/B y casos raros;
- 1133 respuestas inline completas (ids y títulos);
- las fichas de las 3903 cartas con nombre;
- 15 combinaciones de filtros de `/buscar`.

Después de los cambios del punto 4, la foto es **idéntica** en los 11 apartados. El script es `fingerprint.py`, en el scratchpad de la sesión (no está en el repo).

### 4.1 Carga de datos unificada
- Nueva función `construir_indices(datos)`. Es pura: recibe los JSON y devuelve todas las estructuras. Se usa al arrancar y al recargar en caliente, así que ya no hay dos copias del mismo código.
- `recargar_datos_en_memoria()` construye todo en variables locales y asigna las globales al final. Si un JSON viene roto, el bot sigue con los datos anteriores en vez de quedarse a medias.
- **Decisión:** el orden de carga cambia ligeramente. Ahora se cargan primero los JSON de cartas y luego la caché de imágenes; antes era al revés. No tiene efecto visible. Se hizo para que un JSON roto no deje la caché de imágenes nueva junto a los datos viejos.

### 4.2 Deduplicar por código
- Las búsquedas usan el código de la carta (único en los datos: 4230 cartas y 4230 códigos) en vez de `json.dumps(carta)`.
- **Decisión:** si alguna carta no tuviera código, se usa su identidad en memoria. Con los datos actuales no pasa.
- **Decisión:** no se ha tocado `list(cartas_por_nombre_norm.keys())`. Medido, cuesta 0,02 ms; mencionarlo como problema fue un error mío.

### 4.3 Código muerto
- Quitados `cache_cartas` y `cache_imagenes` de `main.py` (no se usaban) y el import `InlineQueryResultPhoto`.
- Quitado el import `requests` de `pipeline/merge_json.py` (no se usaba).
- Verificado con `pyflakes`: no queda nada más sin usar.

### 4.4 Decorador `@solo_admin`
- Los 6 comandos de admin (`/actualizar`, `/estado_update`, `/check_update`, `/reprocesar`, `/fallidas` y `/verificar_imagenes`) usan `@solo_admin` en vez de repetir el bloque de comprobación.
- Nuevas funciones auxiliares `responder_temporal()` (responde, autoborra la respuesta y borra el comando) y `borrar_comando()`. También las usan `/ayuda` y `/mi_id`.
- **Diferencia de comportamiento, a propósito:** si el bot no puede borrar el comando del usuario (por ejemplo, en un grupo sin permisos de admin), antes saltaba una excepción y ahora solo se registra un aviso en el log. Así no llegan avisos de error a los admins por algo normal.

### 4.5 Mensajes largos
- `/check_update` y el resto de mensajes de estado usan `editar_estado()`, que recorta a 4096 caracteres. Ya no queda ningún `edit_text` directo con texto variable.

### Extra: comandos al editar un mensaje (no estaba en el plan)
- En python-telegram-bot 20+, `CommandHandler` también se dispara cuando alguien **edita** un mensaje que contiene un comando (comprobado en el código de la librería: el filtro por defecto es `UpdateType.MESSAGES`). En ese caso `update.message` es `None` y el comando fallaba con `AttributeError`. Con el aviso a admins del punto 1, eso habría generado avisos de error.
- **Cambio:** los comandos se registran con `filters.UpdateType.MESSAGE`, así que solo responden a mensajes nuevos y las ediciones se ignoran. Antes no hacían nada útil (fallaban), así que no se pierde ninguna función.

### Extra: búsqueda por etapa rota (encontrado al preparar los tests del 5.1)
- **Fallo:** buscar con etapa ("Rino I", "Klaw II", "Ultrón III") **no devolvía nada**. Los datos guardan ahora la etapa como texto romano (`"II"`) y el código la comparaba con un número (`2`). Por lo mismo:
  - los títulos de los villanos en la búsqueda inline salían sin etapa ("Rino" en vez de "Rino II");
  - las 6 cartas de Espiral salían como **"Espiral None Fugada"**.
  - Las etapas A y B sí funcionaban.
- **Arreglo:** nueva función `forma_etapa()`, que acepta tanto el número como el romano (2, "2" y "II" equivalen). Así no se rompe si los datos vuelven a cambiar de formato.
- **Verificado con la foto:** cambian 147 búsquedas, todas terminadas en etapa y todas antes vacías; ahora devuelven la carta correcta. Cambian los títulos de las cartas con etapa I–IV/A/B (por ejemplo, "Calavera (04058)" pasa a "Calavera I (04058)"). Nada más cambia.
- **Decisión (conservadora):** las etapas compuestas (`1A`/`1B` de los planes principales y `A1`/`A2`/`B1`/`B2` del Coleccionista y de Zemo) **siguen sin mostrarse** en el título, igual que antes. Mostrarlas cambiaría el título de más de 300 cartas; quizá te interese, pero es una decisión de estilo y la dejo para ti.

---

## Punto 5: tests y documentación

### 5.1 Tests (`tests/`, 78 tests, unos 4 segundos)
- **Decisión:** se usa `unittest`, de la librería estándar, en vez de `pytest`, para no añadir dependencias. Los tests también funcionan con `pytest` si algún día lo instalas.
- Se ejecutan desde la raíz: `python -m unittest discover tests`. No se conectan a Telegram: `tests/contexto.py` tiene objetos falsos de mensaje, bot y consulta inline.
- **Decisión:** los tests usan los **datos reales** de `bot/data/` (códigos estables de MarvelCDB, como 01094 = Rino I). Así también sirven para detectar datos rotos tras un `/actualizar`. La pega: si cambia mucho el origen, alguno de búsqueda podría necesitar ajuste.
- Qué cubren:
  - `test_formato.py`: conversión a HTML, incluidos los casos reales de datos rotos.
  - `test_busqueda.py`: tildes, mayúsculas, cartas de dos caras, etapas I/II/III/A/B, reimpresiones y códigos inexistentes.
  - `test_buscar.py`: filtros, errores, rangos, coste X, paginación y botones.
  - `test_datos.py`: códigos únicos, reimpresiones válidas, traducciones, HTML válido en las 3903 fichas y longitud del pie de foto.
  - `test_historial.py`: el historial de imágenes.
  - `test_novedades.py`: aviso de cartas nuevas, con todos sus casos límite.
  - `test_bot.py`: permisos de admin en los 6 comandos, búsqueda inline con respaldo sin imágenes y avisos de error.
- **Decisión:** `test_datos.py` admite como "conocidos" dos `set_code` que **ya** venían sin traducción en `sets.json`: `aoa_basic_campaign` (7 cartas) y `s.h.i.e.l.d.` (3 cartas). En la búsqueda inline, esas cartas salen con "Set: " vacío y `/buscar set=...` no las encuentra. Es un problema de los datos de origen, no del código. Si aparece uno nuevo, el test falla y avisa.
- **No cubierto:** `soft_updater.py` y los scripts de imágenes no tienen tests unitarios. Se probaron a mano en el punto 2, ejecutándolos sobre una copia, y el historial que comparten sí está cubierto.

### 5.2 Documentación
- README en español y en inglés: comandos nuevos (`/fallidas`, `/reprocesar`, `/verificar_imagenes`), `/buscar` nuevo, avisos a admins, `TELEGRAM_NEWS_CHAT_ID`, estructura con `tests/` y `historial_imagenes.py`, y una sección "Tests".
- `ARCHITECTURE.md`: `construir_indices()` y el aviso de cartas nuevas.
- `.env.example`: `TELEGRAM_NEWS_CHAT_ID`, comentada (opcional).
- `docs/failed-cards-tracking.md` ya se había actualizado en el punto 2.

---

## Punto 6: funcionalidad

### 6.1 `/buscar` más flexible
**Compatibilidad verificada:** se copió la función antigua `cumple_filtros` y se comparó con la nueva en 718 búsquedas que antes daban resultados: todos los tipos, aspectos, sets, packs y rasgos, y los valores numéricos de -1 a 29 de las cinco estadísticas. Las **718 dan exactamente los mismos resultados**.

Qué cambia:
- **Tildes y mayúsculas:** `aspecto=proteccion` encuentra "Protección". También se ignoran los signos: `rasgo=shield` encuentra "S.H.I.E.L.D".
- **Coincidencia parcial:** si no hay un nombre exacto, vale una parte del nombre. Por ejemplo, `tipo=plan` encuentra "Plan principal", "Plan secundario" y "Plan secundario de jugador".
  - **Decisión:** la coincidencia parcial solo se usa si no hay ninguna exacta. Así `set=sp//dr` sigue encontrando solo "SP//dr" y no también "Archienemigo de SP//dr" (mismo resultado que antes).
- **Rangos en los filtros numéricos:** `coste<=2`, `atq>=3`, `vida>10`, `coste!=0`. Los de texto admiten `=` y `!=`.
- **Coste X:** en los datos, X se guarda como `-1` (comprobado con 3 cartas, como la 14006, "aturde a X enemigos").
  - **Decisión:** las cartas con valor X no entran en comparaciones como `coste<=2`, porque X no es un número fijo. Se buscan con `coste=x`. `coste=-1` sigue funcionando como antes.
- **Errores explicados:** antes, un filtro desconocido como `color=rojo` se ignoraba en silencio y devolvía todas las cartas. Ahora se avisa con la lista de filtros válidos. Un valor que no existe (`tipo=xyz`) da error con sugerencias parecidas, y `/buscar` sin nada muestra la ayuda completa.
  - **Cambio menor:** `coste=none` antes encontraba, por casualidad, las cartas sin coste. Ahora da error, porque el valor debe ser un número o X.
- **Paginación:** de 10 en 10, con botones "◀ Anterior / Siguiente ▶". Antes solo se mostraban 10 y se pedía afinar la búsqueda.
  - **Decisión:** las búsquedas se guardan en memoria 30 minutos (500 como máximo). Al reiniciar el bot, o pasado ese tiempo, el botón avisa de que la búsqueda ha caducado.
  - **Decisión:** el mensaje se autoborra a los 40 s si cabe en una página (como antes) y a los 180 s si tiene varias páginas, para dar tiempo a navegar.
- **Reimpresiones:** las cartas con `duplicate_of` no tienen nombre propio en los datos. La versión antigua daba `KeyError` al listar, por ejemplo, `pack=...`. Ahora muestran el nombre de su carta original.
  - **Decisión:** los filtros se siguen evaluando sobre los datos de cada entrada tal cual, como antes. Una reimpresión solo aparece al filtrar por pack o por los pocos campos que tiene; no se le "heredan" los campos del original. Hacerlo duplicaría muchas cartas en los resultados.
- **Alias** de nombres de filtro: `rasgos`, `ataque`, `defensa` e `intervencion`. Los nombres de siempre siguen funcionando.

### 6.2 Aviso de cartas nuevas
- Tras un `/actualizar` que recarga datos, se comparan los códigos de antes y de después.
- El resumen de `/actualizar` siempre incluye una línea "Cartas nuevas: N (+M reimpresiones)".
- **Decisión (conservadora):** solo se publica en un canal o grupo si configuras la nueva variable `TELEGRAM_NEWS_CHAT_ID` (un id numérico o `@canal`). Sin ella, el bot no escribe en ningún sitio nuevo. El bot tiene que ser admin del canal para poder publicar.
- **Decisión:** si aparecen más de 400 cartas "nuevas" de golpe, **no** se publican. Seguramente es un cambio de formato de los datos y no un pack real, y se avisa en el resumen de admins. Si solo hay reimpresiones nuevas, tampoco se publica nada.
- El mensaje agrupa por pack. Si la lista no cabe en un mensaje, muestra solo cuántas cartas hay por pack.
- Si la publicación falla, la actualización sigue adelante y el fallo aparece en el resumen.

---

## Lo que NO he hecho (a propósito) y queda a tu criterio

- **Punto 3 (despliegue y datos en git):** no lo pediste.
  - Siguen pendientes: sacar `IC_file_id_cache.json` de git, ignorar `bot/data/imagenes_con_marca/` y documentar el arranque en el servidor (systemd o Docker).
  - Ojo con el primero: si haces `git pull` del código en el servidor, puede chocar con la caché que el servidor modifica.
- **Etapas compuestas en el título** (`1A`, `A1`...): se dejan como estaban (ver la sección de etapas).
- **Sets sin traducción** (`aoa_basic_campaign`, `s.h.i.e.l.d.`): habría que añadirlos a `sets.json` en el origen (repo de traducciones). No he tocado los datos.
- **Detalle cosmético en `telegram_imagenes.py`:** cuando una subida falla, el contador del log no avanza ("Subiendo... (1/2)" sale dos veces). Solo afecta al log; no lo he tocado.
- **Un comportamiento que quizá quieras cambiar:** en `/buscar`, una carta reimpresa aparece dos veces si el filtro coincide con ambas entradas (original y reimpresión, cada una con su código). Ya pasaba antes y no lo he cambiado.
