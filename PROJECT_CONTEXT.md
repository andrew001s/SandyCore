# Sandy Studio · Contexto de SandyCore

Rama `feature/facial`. Referencias de código al preparar este resumen, SandyCore `316b585` y SandyFront `abdd7e6`. Consulta el [contexto del frontend](https://github.com/andrew001s/SandyFront/blob/feature/facial/PROJECT_CONTEXT.md) para ver la interfaz y el plan conjunto.

SandyCore es la API de Sandy Studio. El cliente permite usar PNGTuber, Live2D, LivLiv y VRM con cámara y micrófono sin configurar IA. El tracking se procesa localmente. El creador de widgets de chat queda fuera de esta rama.

## Estado de personalidad e IA

| Historia | Estado | Alcance |
| --- | --- | --- |
| 1–3 | Implementadas | Identidad, seis rasgos, ejemplos de conversación e instrucciones personalizadas. |
| 4 | Descartada | El motor de IA sigue siendo global. |
| 5–6 | Implementadas | Identidad del creador, moderadores, suscriptores y espectadores. Frecuencia, intervalo mínimo y deduplicación de chat. |
| 7 | Descartada | Se descartó la propuesta de historial temporal por cuenta. |
| 8–9 | Implementadas, pendientes de validación en entorno real | Memoria permanente opcional compartida entre personajes de la misma cuenta. Búsqueda, filtros, edición, desactivación y borrado. |
| 10 | Descartada | Se mantienen las reacciones instantáneas sin añadir un estado emocional persistente. |
| 11 | Por revisar | Replantear el alcance tras descartar la 10. No bloquea las siguientes. |
| 12–13 | Implementadas, pendientes de prueba en directo | Conversación autónoma y comentarios opcionales de acontecimientos. Respetar la prioridad de voz, chat y alertas. |
| 14 | Próxima por refinar | Gestión y portabilidad de perfiles de personaje. |
| 15 | Pendiente | Simular conversaciones, espectadores y eventos antes de emitir. |

## Dónde intervenir

- **Ajustes.** GET y PUT `/settings` pasan por `app/controllers/http/settings_router.py` y `app/services/client_settings.py`. Ver CharacterProfileModel, SmartChatModel y AutonomyOptions en `app/models/client_settings_model.py`.
- **Conversación.** Revisar `app/controllers/http/gemini_router.py`, `app/services/gemini.py`, `app/models/message_model.py`, `app/domain/prompts.py` y `app/domain/chat_identity.py`. Gemini y OpenRouter pasan por el servidor. WebGPU, Ollama y LM Studio se ejecutan en el equipo del usuario.
- **Autonomía.** `app/services/autonomy.py` interviene en `/gemini/stream` y `/ai/local/context`. Conservar el origen autónomo sin simular órdenes ni entradas de micrófono. Empieza desactivada. Con el VTuber activo, los valores iniciales son 90 segundos de silencio, 5 minutos entre intervenciones y una intervención sin respuesta. Los límites respectivos son 15–600 segundos, 1–30 minutos y 1–3 intervenciones.
- **Eventos.** `app/core/use_cases/eventsub_use_case.py` integra eventos de Twitch, Kick y YouTube. Conservar avatar_trigger y conversation_activity. Para comentarios autónomos, el cliente selecciona el último evento válido durante 10 minutos y aporta solo su categoría. Evitar duplicar agradecimientos de alertas existentes.
- **Memoria.** Revisar `app/domain/long_memory.py`, `app/services/long_memory.py` y `app/services/storage/memory_store.py`. Supabase almacena JSON por cuenta con control de revisión y RLS para acceso de servicio. Hay escrituras por lotes, límite de lectura de 450 ms y filtros de datos sensibles que pueden fallar. No se requieren embeddings.

| Plan | Recuerdos por cuenta | Por espectador | Recuperados por turno |
| --- | ---: | ---: | ---: |
| Free | 50 | 3 | 3 |
| Plus | 500 | 15 | 5 |

Los recuerdos desactivados siguen ocupando cuota. Borrarlos libera espacio. GET y DELETE `/ai/memory/permanent` permiten consultar el recuento y vaciar la memoria. GET `/ai/memory/permanent/entries` lista registros. PATCH y DELETE sobre `/ai/memory/permanent/entries/{entry_id}` modifican o eliminan uno.

## Pendientes de validación

1. Confirmar la aplicación de [la migración](supabase/migrations/20261217000000_account_memory.sql) antes de desplegar backend y luego frontend. Seguir la [guía de memoria](docs/memoria-permanente.md).
2. Probar aislamiento con dos cuentas y memoria compartida entre dos personajes de una cuenta. Comprobar cuotas, cambios de plan y borrado.
3. Validar en directo interrupciones por voz, eventos sin duplicados, latencia y consumo. La última selección pasó 154 pruebas de backend y 124 de frontend con proveedores simulados. Quedan fuera la suite completa y la validación de producción.

## Próxima sesión

Refinar la historia 14 antes de programar. Ya hay guardado, aplicación y eliminación de perfiles privados con personalidad y ajustes de voz. Se admiten hasta 50 perfiles, nombres de hasta 28 caracteres y reemplazo por nombre. El cliente ya importa personalidad en JSON.

Definir duplicación, importación y exportación, compatibilidad con perfiles anteriores y tratamiento de avatares, expresiones, escenas, voz y archivos locales. Mantener global el motor de IA. Excluir credenciales, recuerdos y rutas privadas. Acordar criterios y límites antes de ampliar el esquema.

## TT-01 · Prueba aislada de TikTok LIVE

En probes/tiktok, 9 pruebas pasan con eventos de TikTokLive 7.0.1 y cliente simulado. No se modifica la API ni la instalación principal. El diagnóstico imprime tipos y cantidades, no conversaciones. No agrega combos.
Desde la raíz con Python 3.12:

```sh
uv venv --python 3.12 .venv-tt01
uv pip install --python .venv-tt01/bin/python -r probes/tiktok/requirements.txt
.venv-tt01/bin/python -m unittest probes.tiktok.test_tiktok_probe
.venv-tt01/bin/python probes/tiktok/tiktok_probe.py @usuario
```

Pendiente: validar conexión y eventos con un directo autorizado, latencia, memoria, cierre y coexistencia con SandyCore. No desplegar como servicio.

## TT-02 · Vinculación de TikTok LIVE (beta)

Implementada en feature/facial. Aplicada a Supabase como 20261223185019 (RLS y permisos verificados): supabase/migrations/20261222000000_tiktok_channels.sql. Validada en PostgreSQL temporal con roles locales. Dependencias instaladas en .venv (TikTokLive 7.0.1), 207 pruebas aprobadas. GET, PUT y DELETE /tiktok usan el usuario de Clerk; el nombre del canal público no certifica propiedad. Sin OAuth, chat ni respuestas de IA.

En /service-status, platforms.tiktok.connected significa canal guardado y running indica socket conectado. status distingue unlinked, linked, connecting, connected, offline y error. Ejecución por proceso como los demás servicios; no escalar a varios workers sin coordinar sesiones. TikTokLive 7.0.1 usa limpieza global en connect y close: StudioClient usa start y cierre HTTP acotado al cliente. Revisar al actualizar el SDK.

17 pruebas backend y 8 de interfaz con proveedores simulados. Pendiente: verificación real con dos cuentas y prueba en directo desde /conexiones y el estudio. La prueba previa de TT-01 solo confirmó comentarios en la herramienta aislada.

## TT-03 · Respuestas habladas a comentarios TikTok LIVE

SandyCore: app/services/tiktok.py registra y cancela callbacks por sesión; tiktok_chat.py normaliza comentarios, descarta IDs duplicados y respeta flags de chat y voz, comandos, lotes y modo inteligente. Reutiliza la personalidad, Gemini, IA local, el evento chat_message y la voz del estudio. Sin escritura en TikTok ni memoria permanente de esta plataforma (TT-07). No requiere migración adicional.

Pruebas: tests/test_tiktok_chat.py (20), suite completa (227). Cliente LIVE, red, IA, navegador y salida WebSocket simulados. Comprobación adicional con lotes de dos y memoria permanente habilitada: sin consultar ni guardar recuerdos desde TikTok. Pendiente comprobar en directo voz, labios, expresiones, personalidad, latencia y ambos proveedores. Reiniciar servicios tras actualizar el backend.

## TT-04 · Regalos y combos de TikTok LIVE

Implementado sin migración. Cada sesión usa app/services/tiktok_gifts.py: ignora combos en curso, usa el total final y deduplica hasta 500 identificadores de combo o mensaje. Sin identificadores fiables no se puede garantizar la deduplicación. Requiere rewards y voice_replies. El prompt de TikTok usa la personalidad existente (corregido el nombre de build_persona_block). Tanto Gemini como la IA local devuelven texto al servidor para emitir una sola reacción con metadata.source=tiktok_gift e intensidad 30/50/75/90/100 % según los diamantes del conjunto. SandyFront sintetiza ese evento de reacción y ordena los segmentos de audio pendientes sin interrumpir el segmento en reproducción.

25 pruebas en tests/test_tiktok_gifts.py y dos adicionales en SandyFront para voz y prioridad. Suite backend 252/252; frontend 355/358, fallos previos en SupportPurchaseButton, Live2dRenderer.lifecycle y StudioDock. TikTok LIVE, IA, red y reproducción simulados; pendiente validar en directo un regalo individual y un combo con voz y expresiones. TT-04B queda aparte.

## TT-04B · Reacciones personalizadas por regalo

GET /rewards/tiktok requiere Clerk y un canal vinculado. Consulta el catálogo general de TikTokLive sin iniciar la escucha; no garantiza disponibilidad por sala. Combina por ID con custom_rewards de esa cuenta. Ante catálogo no disponible muestra reglas guardadas. SandyFront carga al abrir la pestaña, busca en todo el catálogo, presenta tandas de 24 y guarda solo modificaciones. La reacción automática sigue vigente sin regla habilitada o ante un fallo de lectura. Sin nueva migración ni cambios remotos.

Verificación: 20 pruebas backend y 6 frontend. Endpoint con autenticación y almacenamiento simulados, catálogo real: 873 entradas, 869 IDs únicos, Rose 5655, 1 diamante. Tres imágenes probadas respondieron HTTP 200. Suite SandyCore 272/272; SandyFront 361/364 con los tres fallos previos. TypeScript sin errores. Pendiente revisar visualmente, probar persistencia con cuenta real y escuchar un combo en directo.

## TT-04C · Prueba de reacciones a regalos

En Recompensas → TikTok LIVE, Probar reacción permite elegir espectador y combo para regalos con coste conocido. POST /rewards/tiktok/preview requiere Clerk y usa el borrador, la personalidad y el proveedor de IA activos, sin guardar ni emitir eventos al avatar. La voz es opcional y el audio se reutiliza dentro de la prueba. Sin migraciones.

Verificación con proveedores simulados: 16 pruebas de backend y 12 de frontend. SandyCore 288/288; SandyFront 373/376 con los tres fallos previos. TypeScript y Biome del área sin errores. Pendiente validar visualmente y escuchar con proveedores reales.

## TT-05 · Seguidores, likes y compartidos de TikTok LIVE

Cada escucha mantiene su propio contador de likes recibidos (no el total histórico de la sala) y deduplica por tipo e ID de mensaje. Esperas independientes: seguidores 10 s, compartidos 15 s, hitos cada 1000 likes 60 s. Los eventos dentro de la espera no se encolan para después. Requiere events y voice_replies. SandyFront ordena audio pendiente: regalo, seguimiento, compartir, comentario, likes. Sin migraciones.

Verificación: 23 pruebas nuevas de backend y 2 de interfaz. SDK sin red, IA, almacenamiento, transporte y reproducción simulados. SandyCore 311/311; SandyFront 375/378 con los mismos tres fallos previos. Pendiente: directo real para validar frecuencia, voz y sincronía del avatar.

## TT-05B · Personalización de eventos sociales

Recompensas → TikTok LIVE → Eventos sociales edita únicamente tiktok_social mediante GET/PUT /settings del usuario autenticado. Se almacena en user_settings.settings_json, sin migración. follow y share admiten {usuario}, like usa {likes} (último hito alcanzado) y {siguiente_meta}. Las instrucciones vacías conservan la reacción de TT-05. Frecuencia de 5–600 s (likes 10–600 s), hito de 100–100000, máximo 2000 caracteres. La siguiente recepción usa los ajustes actualizados sin reconectar; el contador pertenece al directo. Restablecer modifica el borrador hasta guardar.

Pruebas: 24 backend y 8 frontend nuevas. SandyCore 335/335; SandyFront 383/386, tres fallos previos. Recompensas 26/26 y TypeScript sin errores tras ajustes de etiquetas. Autenticación, almacenamiento, IA, transporte y API de interfaz simulados. Pendiente revisar animaciones y tamaños en navegador, guardar con cuenta real y verificar las reacciones en directo.

## TT-05C · Simulador de eventos sociales

Recompensas → TikTok LIVE → Eventos sociales → Probar reacción. POST /rewards/tiktok/social/preview requiere Clerk, acepta el borrador sin guardar y permite simular un evento desactivado sin iniciar una escucha. Los mensajes del directo y la prueba comparten la sustitución de variables. Likes: multiplicadores enteros 1, 2, 5 y 10. Generación de texto con la personalidad y el prompt de eventos sin registrar actividad, memoria o historial ni emitir reacciones al avatar. Voz manual reutilizable mientras se mantiene la respuesta. No hay migración.

Verificación: 21 pruebas de API y 9 de interfaz nuevas con IA, autenticación, voz y transporte simulados. SandyCore 356/356; SandyFront 392/395, mismos tres fallos previos. TypeScript y Biome del área sin errores. Pendiente comprobar animaciones y voz real en navegador; si OBS captura audio del sistema, la voz de prueba podría oírse en la transmisión.

## TT-05D · Suscripciones de TikTok LIVE

SubNotifyEvent con SUB_SUCCESS: primera suscripción (80 %), RESUB (85 %, sub_month solo si positivo) y regalo (90 %, nombre solo si coincide con gift_sub_sender_id). BarrageEvent SUBSCRIBE_GIFT permite celebrar lotes (100 %) solo con cantidad visible >1. TikTokLive 7.0.1 requiere resolver las referencias de WebcastBarrageMessage en su módulo de origen para decodificar el evento. Se excluyen avisos administrativos, cancelaciones, reembolsos y estados de gracia. Sin cooldown; deduplicación por los últimos 500 msg_id por escucha. SandyFront prioriza suscripciones (10) y lotes (11) sobre regalos (9) sin cortar la voz actual.

Verificación: 24 pruebas backend y 4 frontend nuevas. SandyCore 380/380, SandyFront 396/399 con los mismos tres fallos previos. IA, almacenamiento, transmisión y audio simulados. Se verificó el decodificador del SDK instalado con dos mensajes sintéticos serializados, no un LIVE real. Pendiente confirmar modalidades en directo, significado de sub_month y si los lotes generan avisos individuales con IDs diferentes (no se correlacionan). Sin migraciones ni dependencias nuevas.

## TT-06 · Agrupación de ráfagas y límites de reacciones

En el cliente del directo, antes de crear tareas por evento, se consolidan regalos finalizados (5+) y suscripciones individuales válidas (3+) en ventanas de cinco segundos. Por debajo del umbral se entregan individualmente al cerrar la ventana. Los lotes de suscripciones ya confirmados se procesan aparte. Los regalos de un mismo ID conservan su instrucción; un lote mixto usa el agradecimiento colectivo general. Seguidores y compartidos conservan el primer agradecimiento y resumen los adicionales al vencer su espera. Likes conserva el último hito pendiente. Los acumuladores y temporizadores viven por sesión y se cancelan al desconectar.

Una generación de reacción activa por escucha y hasta cinco pendientes por prioridad. SandyFront limita a cinco las reacciones TikTok pendientes, agrupando sus fragmentos por respuesta y liberando las URL descartadas. Esperas sociales de más de 30 segundos se descartan en las colas, sin aplicar ese límite a regalos, suscripciones, conversaciones ni otras plataformas.

Verificación TT-06: 30 pruebas backend y 6 frontend. Prueba 15 corregida con autorización: el tercer argumento de la generación de regalos contiene las instrucciones. Caso 36: 1.000 eventos sintéticos (200 de cada tipo) producen ocho reacciones, con un límite comprobado de ocho tareas adicionales al ingresar la ráfaga. SDK con transporte simulado, reloj controlado, IA, almacenamiento, voz y reproducción simulados. SandyCore 410/410; SandyFront 402/405, fallos previos en SupportPurchaseButton, StudioDock y Live2dRenderer.lifecycle. TypeScript, Biome y Ruff del área sin errores. Pendientes directo real, naturalidad, sincronía y consumo de CPU/RAM. Sin migraciones ni dependencias nuevas. Siguiente: TT-07 memoria, personalidad y moderación.

## TT-07 · Memoria, personalidad y moderación de TikTok LIVE

Chat aplica los filtros existentes con los ajustes ya cargados, después de deduplicar y antes del avatar, comandos, lotes, IA y memoria. No hay acciones remotas de moderación. Los roles de creador, moderador y suscriptor proceden de CommentEvent.user_identity. El rol de creador de un canal público no acredita la titularidad de Sandy Studio. La memoria permanente se vincula a la cuenta y a tiktok:<id>, con los límites Free/Plus existentes. Solo se recuperan recuerdos del espectador en turnos individuales identificados; en lotes identificados se aprende por autor sin recuperar recuerdos personales. Si falta un ID fiable, se omite la memoria permanente de ese turno o lote. Las entradas de TikTok no pueden desplazar recuerdos del propietario cuando se agota el cupo. El historial conversacional temporal no se modificó.

Verificación: nuevas 38/38, suite SandyCore 448/448. Mensajes sintéticos del SDK con los tres roles serializados y decodificados; almacenamiento, plan, IA, transporte y navegador simulados. Ruff sin errores nuevos (14 previos en los dos módulos de memoria). Sin cambios de frontend, dependencias ni migración. Pendiente validar en un LIVE real los roles, persistencia con cuenta real, proveedores, voz y expresiones. Siguiente: TT-08 reconexión y ciclo de vida del directo.

## TT-08 · Ciclo de vida y reconexión de TikTok LIVE

Un supervisor en memoria por usuario mientras los servicios están activos. Sin emisión consulta cada 60 s; un corte espera 5/10/20/40/60 s y luego 300 s por intento. Usuario no encontrado suspende los intentos automáticos. POST /tiktok/retry (Clerk) despierta al supervisor existente. /service-status añade service.tiktok_supervision sin modificar platforms.tiktok. Conexiones y estudio usan TikTokStatus.

Se recuperan likes, límites de frecuencia e identificadores recientes solo al volver al mismo room_id. No se reproducen reacciones en cola. LiveEndEvent distingue un fin de un corte. No requiere migraciones. Pruebas con reloj y cliente simulados: tests/test_tiktok_lifecycle.py (30) y SandyFront TikTokLifecycle.test.tsx (6). Pendiente verificar en un LIVE real inicio, pausa, pérdida de red, recuperación, fin y consumo de recursos.

TT-08 revisión CR-01 a CR-06: se distingue la cancelación del socket de la del supervisor, se vuelve a espera al confirmar offline tras fin y se prueba pausa/reanudación con el emisor del SDK sin red. GET /tiktok/supervision autenticado lee memoria cada 2 s desde el panel en directo sin consultar Supabase. La interfaz verifica accepted y explica los posibles motivos de canal inaccesible. SandyCore 480/480; paneles TikTok 16/16. Pendiente validación en directo real.

## TT-09 · Chat unificado y multistream

SandyFront muestra en la consola un panel separado de la bitácora con 200 comentarios en memoria por sesión, filtros visuales por origen y seguimiento del final mientras no se lea el historial. Reutiliza avatar_trigger/chat_message del SSE autenticado. Twitch, Kick y YouTube deduplican por cuenta, origen e ID (500 IDs por entrada, hasta 256 entradas en memoria del proceso). TikTok conserva su ventana por sala. Kick publica después de moderar. No hay nueva persistencia, dependencias ni migraciones.

36 pruebas nuevas (25 Core, 11 Front). Suite Core 505/505; Front 421/424, fallos previos SupportPurchaseButton, StudioDock y Live2dRenderer.lifecycle. TypeScript correcto. Pendiente multistream real, audio, consumo sostenido y revisión visual móvil/escritorio.

### Revisión TT-09 · CR-01 a CR-07

El Home real es /avatar; /home sigue redirigiendo. StudioDock controla el chat lateral para VRM y 2D, con indicador de actividad, filtros y filas memoizadas. Las pruebas montan el dock. Se marca la recepción UTC con microsegundos antes de moderar y el cliente ordena por esa marca sin bloquear las otras plataformas. La entrega por cuenta, plataforma e ID se serializa: un fallo antes de publicar permite reentrega; una publicación exitosa no se repite. Kick y YouTube agrupan por separado en modo batch y descartan lotes al detener servicios. Sin migraciones. Core 511/511, Front 426/428 (fallos previos SupportPurchaseButton y Live2dRenderer.lifecycle); TypeScript correcto. Pendiente validación visual y multistream real.
