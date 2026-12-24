# SandyCore · Guía de trabajo

Lee [PROJECT_CONTEXT.md](PROJECT_CONTEXT.md) y comprueba la rama y el estado de Git. Si hay cambios posteriores, verifica los contratos en el código actual.

- Trabaja en español y conserva los cambios del usuario. Mantén el alcance de la historia aprobada y termina al cumplir sus criterios. Completa de una vez los lotes de pruebas aprobados.
- El flujo de refinamiento y desarrollo usa las guías story y pair de SandyFront cuando estén disponibles. En la nube ambos repositorios pueden estar separados.
- Actualiza el contexto al cerrar una historia. Indica las pruebas ejecutadas, los servicios simulados y las verificaciones pendientes.
- El servidor dispone de 1 GB de RAM. Mantén la inferencia local y el seguimiento de cámara en el dispositivo. Evita consultas periódicas al modelo y llamadas extra de clasificación.
- Verifica la identidad con Clerk, el plan en el servidor y el aislamiento entre cuentas. Mantén las credenciales de servicio exclusivamente en el backend. Evita registrar conversaciones, recuerdos y claves.
- Antes de modificar ajustes o respuestas de streaming, revisa la compatibilidad con clientes y perfiles antiguos. Coordina los cambios de contrato con SandyFront.

## Desarrollo en Linux con Python 3.12

Desde la raíz, crea el entorno y configura las variables necesarias según el README. Usa credenciales de desarrollo.

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --reload
```

Para repetir las pruebas seleccionadas en otro terminal con el entorno activado, ejecuta

```sh
python -m unittest discover -s tests -p "test_autonomy*.py"
python -m unittest discover -s tests -p "test_*memory*.py"
python -m unittest discover -s tests -p "test_*chat*.py"
python -m unittest discover -s tests -p "test_gemini_stream.py"
python -m unittest discover -s tests -p "test_*support*.py"
git diff --check
```
