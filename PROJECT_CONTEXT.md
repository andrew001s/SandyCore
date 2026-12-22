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
