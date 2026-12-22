# Memoria permanente por cuenta

## Despliegue

1. Aplica `supabase/migrations/20261217000000_account_memory.sql` en la base del entorno. Verifica que solo el servicio tenga acceso directo a la tabla.
2. Despliega SandyCore con la configuración de facturación del entorno. Comprueba con una sesión autenticada que `GET /ai/memory/permanent` devuelve el uso de la cuenta.
3. Despliega SandyFront. Comprueba la comparación de planes en Configuración y en Apoyar Sandy.

## Límites por cuenta

| Plan | Recuerdos totales | Por espectador | Por respuesta |
| --- | ---: | ---: | ---: |
| Free | 50 | 3 | 3 |
| Plus | 500 | 15 | 5 |

Para reducir estos máximos, ajusta `MEMORY_FREE_TOTAL`, `MEMORY_FREE_VIEWER`, `MEMORY_FREE_RECALL` o sus equivalentes con `PLUS` y reinicia las instancias de SandyCore. El mínimo es 1. El frontend recibe las cuotas del servidor.

## Comprobación en una cuenta de prueba

1. Activa la memoria en Configuración y guarda. Con IA local, SandyCore también procesa la transcripción para recuperar y aprender recuerdos.
2. Di «Sandy, recuerda que mi juego favorito es Zelda». Espera a que se guarde, cambia de personaje y pregunta por tu juego favorito. Comprueba el contador y repite desde otra cuenta para verificar el aislamiento.
3. Desactiva la memoria y comprueba que el contador se conserva. Para vaciar la cuenta de prueba, confirma el borrado en Configuración. Esta acción usa `DELETE /ai/memory/permanent` y afecta a todos sus personajes.

El aprendizaje usa patrones en español. Puede omitir datos o clasificarlos mal. Las escrituras se agrupan en segundo plano y pueden perderse si el proceso termina antes de guardarlas. Si la lectura supera 450 ms, la respuesta puede continuar sin recuerdos.
