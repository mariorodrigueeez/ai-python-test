"""Revisa la respuesta de la IA antes de enviar nada.

Si solo está mal escrita (comillas raras, texto alrededor, nombres de campo distintos),
se arregla. Si falta el destinatario o el mensaje está cortado, se rechaza: nunca se
inventa ni se adivina un dato.
"""

import json
import re
from typing import Any

from pydantic import ValidationError

from errors import ExtractionError
from schemas import Channel, Notification

KEY_ALIASES = {
    "to": "to",
    "recipient": "to",
    "destination": "to",
    "message": "message",
    "body": "message",
    "text": "message",
    "type": "type",
    "channel": "type",
    "method": "type",
}

# Busca parejas como `to: "ana@test.com"` aunque el JSON esté mal escrito.
# Un texto se da por terminado solo si después de la comilla viene otro campo o el final.
# Así, un mensaje como `di "hola" a todos` se lee entero, y uno cortado a la mitad se descarta.
_LOOSE_PAIR = re.compile(
    r"""(?<=[{,])\s*["']?(?P<key>\w+)["']?\s*:\s*
        (?P<quote>["'])(?P<value>.*?)(?P=quote)
        \s*(?=,\s*["']?\w+["']?\s*:|\}\s*(?:```|$)|\.{3}\s*$|$)""",
    re.DOTALL | re.VERBOSE,
)
_LOOSE_KEY = re.compile(r"""(?:\{|["']\s*,)\s*["']?(\w+)["']?\s*:""")
_EMAIL = re.compile(r"[\w.!#$%&'*+/=?^`{|}~-]+@[\w-]+(?:\.[\w-]+)+")
_JSON = json.JSONDecoder(strict=False)


def parse_notification(raw: str, user_input: str) -> Notification:
    fields = _strict_fields(raw) or _loose_fields(raw)
    if not fields:
        raise ExtractionError("no JSON object found", retryable=True)

    for name in ("to", "message"):
        if name not in fields:
            raise ExtractionError(f"missing field '{name}'", retryable=True)
        # En el prompt pedimos a la IA que ponga null si el usuario no dio el dato.
        # Preguntar otra vez no serviría de nada.
        if fields[name] is None:
            raise ExtractionError(f"the user did not provide '{name}'", retryable=False)

    recipient, channel = _ground_recipient(str(fields["to"]), user_input)
    declared = fields.get("type")
    if declared is not None and str(declared).strip().lower() != channel:
        raise ExtractionError("'type' does not match the recipient", retryable=True)

    try:
        return Notification(to=recipient, message=fields["message"], type=channel)
    except ValidationError as exc:
        raise ExtractionError("invalid field values", retryable=True) from exc


def _normalize(pairs: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    for key, value in pairs:
        name = KEY_ALIASES.get(key.lower())
        if name:
            fields.setdefault(name, value)
    return fields


def _strict_fields(raw: str) -> dict[str, Any]:
    """Busca un JSON bien escrito, aunque tenga otro texto delante o detrás."""
    for brace in re.finditer(r"\{", raw):
        try:
            candidate, _ = _JSON.raw_decode(raw, brace.start())
        except json.JSONDecodeError:
            continue
        if fields := _normalize(candidate.items()):
            return fields
    return {}


def _loose_fields(raw: str) -> dict[str, Any]:
    # Un campo desconocido o repetido puede ser en realidad parte del mensaje. Como no
    # sabemos dónde termina el mensaje, es mejor rechazarlo que enviarlo cortado.
    keys = [KEY_ALIASES.get(key.lower()) for key in _LOOSE_KEY.findall(raw)]
    if None in keys or len(keys) != len(set(keys)):
        return {}
    return _normalize((m["key"], _unescape(m["value"])) for m in _LOOSE_PAIR.finditer(raw))


def _unescape(value: str) -> str:
    try:
        return str(json.loads(f'"{value}"', strict=False))
    except json.JSONDecodeError:
        return value


def _ground_recipient(extracted: str, user_input: str) -> tuple[str, Channel]:
    """Comprueba que el destinatario aparece en el texto del usuario, para no escribir a otra persona."""
    extracted = extracted.strip()
    if "@" in extracted:
        for found in _EMAIL.finditer(user_input):
            email = found.group().lstrip("'`*")
            if email.lower() == extracted.lower():
                return email, "email"
    else:
        digits = re.sub(r"\D", "", extracted)
        if 7 <= len(digits) <= 15:
            # Si el usuario escribió el prefijo del país (+34), se mantiene aunque la IA lo quite.
            number = r"[\s().-]*".join(digits)
            pattern = rf"(?<![\d+])(?:\+(?:\d{{1,3}}[\s().-]*)?)?{number}(?!\d)"
            if match := re.search(pattern, user_input):
                return re.sub(r"[^\d+]", "", match.group()), "sms"
    raise ExtractionError("recipient does not appear in the user's text", retryable=True)
