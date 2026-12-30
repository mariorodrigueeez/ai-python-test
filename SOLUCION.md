# Análisis y solución

## 1. Qué pide el reto

Un servicio FastAPI que recibe texto libre, usa una IA para extraer `{to, message, type}` y envía la notificación. La dificultad no es el camino feliz: es que la IA es lenta y poco fiable, y que el proveedor limita los envíos.

| Requisito | Dónde se resuelve |
|---|---|
| `POST /v1/requests` → `201 {id}` | `app/main.py` |
| `POST /v1/requests/{id}/process` → `202` | `app/main.py`, `app/pipeline.py` |
| `GET /v1/requests/{id}` → `200 {id, status}` | `app/main.py` |
| System prompt | `app/prompts.py` |
| Guardrails | `app/guardrails.py` |
| Proveedor, errores y límite de envíos | `app/provider.py`, `app/errors.py` |

### Lo que se descubre leyendo el código del proveedor y las pruebas

| Hecho | Consecuencia |
|---|---|
| La IA tarda entre 1,5 y 3 s, y el panel exige menos de 400 ms de media en `/process` | Se responde `202` y se procesa en segundo plano |
| `/notify` admite 50 envíos cada 10 s, y k6 genera miles de solicitudes | Los envíos van en una cola con ritmo propio |
| El panel mide las llamadas a la IA por solicitud (verde por debajo de 1,5) | Primero se repara en local; solo se reintenta si no hay arreglo |
| La mitad de las respuestas trae ruido, y un 10 % son rechazos | Guardrails y hasta 3 intentos |
| El mock lee el **último** mensaje `user` tal cual | La corrección de un reintento va en el `system`, y el texto del usuario se envía sin envoltorios |

## 2. Arquitectura

```mermaid
flowchart LR
    U[Cliente] -->|202 inmediato| Q1[(Cola de extracción)]
    Q1 --> E[100 workers<br/>IA + guardrails]
    E -->|respuesta inválida: reintento| E
    E --> Q2[(Cola de envío)]
    Q2 --> N[10 workers<br/>4,5 envíos/s]
    N --> P[Proveedor]
```

Las dos etapas están separadas porque sus límites son distintos: la IA es lenta pero admite paralelismo, y el envío es rápido pero está limitado. Además, si falla un envío se reintenta solo el envío, sin volver a pagar la extracción.

Estados: `queued` → `processing` → `sent` o `failed`.

## 3. Decisiones

- **Reparar la forma, nunca el contenido.** Se corrigen Markdown, comillas, nombres de clave y campos sobrantes. Un mensaje cortado a la mitad o un destinatario ausente se rechazan.
- **El destinatario debe constar en el texto del usuario.** Evita destinatarios inventados o copiados a medias. Con `ana+test@x.com`, el mock extrae `test@x.com`, que es otra persona: la solicitud termina en `failed`.
- **El tipo se deduce del destinatario.** Si la IA lo omite, no hace falta otra llamada; si lo contradice, se rechaza.
- **Prevenir los 429 en lugar de sufrirlos.** Los envíos se espacian a 4,5 por segundo, algo por debajo del límite de 5.
- **Evitar duplicados.** Repetir `/process` no reenvía una solicitud en curso o enviada; una fallida sí puede relanzarse. Si `/notify` agota el tiempo de espera no se reintenta, porque pudo haberse entregado.
- **Cola acotada.** Con 10.000 solicitudes pendientes de extracción se responde `503` con `Retry-After`, en lugar de agotar la memoria.

## 4. Requisitos y ejecución

Solo hace falta Docker con Compose, y los puertos 3000, 3001 y 5000 libres. En macOS, el receptor AirPlay puede ocupar el 5000.

```bash
docker compose up -d provider influxdb grafana
docker compose up -d --build app
docker compose run --rm load-test
```

Tests, linter y tipos, con Python 3.12:

```bash
pip install -r requirements-dev.txt
pytest
ruff check app tests
mypy
```

## 5. Resultados

Carga oficial de k6 (40 s, hasta 200 usuarios virtuales, 2.749 solicitudes):

| Métrica | Resultado | Objetivo del panel |
|---|---|---|
| Comprobaciones de k6 | 19.243 de 19.243 | — |
| Disponibilidad | 100 % | ≥ 99 % |
| Latencia media de `/process` | 0,5 ms (p99: 2,1 ms) | ≤ 400 ms |
| Llamadas a la IA por solicitud | 1,15 | < 1,5 |
| Solicitudes fallidas tras 3 intentos con la IA | 8 (0,3 %) | — |

El ratio de 1,15 se midió con todas las extracciones terminadas. Justo al acabar k6, el panel muestra un valor menor porque aún queda cola.

Con el límite del proveedor, una carga así tarda unos 10 minutos en enviarse por completo. Mientras tanto, las solicitudes pendientes figuran en `processing`.

## 6. Limitaciones

- **Estado en memoria.** Se pierde al reiniciar y exige un único proceso. En producción usaría una base de datos y una cola persistente (por ejemplo, PostgreSQL y Redis), con el límite de envíos compartido entre réplicas.
- **El prompt no se ha evaluado con un modelo real.** El mock lo ignora, así que superar k6 no demuestra su calidad.
- **Los registros no caducan**, así que la memoria crece con el número de solicitudes.
- **El contrato no permite devolver el motivo de un fallo.** Solo queda en los logs.
- **Barras invertidas sin escapar.** Si la IA copia `C:\nuevo` sin escapar la barra, `\n` se interpreta como un salto de línea.
- **Mensajes ambiguos.** Si el mensaje imita la estructura del JSON y la IA no lo escapa, la solicitud termina en `failed` en lugar de enviarse cortada.
- **El mock pasa el mensaje a minúsculas y a veces lo recorta a 50 caracteres.** El servicio no puede detectarlo ni corregirlo con seguridad.
