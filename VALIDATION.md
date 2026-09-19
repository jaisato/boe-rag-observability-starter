# Validación de correcciones

Impide que los spans auxiliares exporten automáticamente mensajes y trazas de excepción confidenciales.

3 pruebas con exportador OpenTelemetry en memoria; integración de ejemplo pendiente de servicio real.

Comando desde la raíz del proyecto (con pytest y las dependencias de desarrollo instaladas):

```bash
PYTHONPATH=src python -m pytest -q tests
```

Dependencias aisladas: `python -m pip install -r requirements-test.txt`. La corrección afecta a los spans auxiliares propios; las instrumentaciones de terceros deben revisarse por separado.
