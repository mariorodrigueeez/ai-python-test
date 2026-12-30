import pytest

from errors import ExtractionError
from guardrails import parse_notification

INPUT = "Manda un correo a Marta@app.com: hola, ven a las 10:00"
OK = '{"to": "marta@app.com", "message": "hola, ven a las 10:00", "type": "email"}'


@pytest.mark.parametrize(
    "raw",
    [
        OK,
        OK.replace('"to"', '"Recipient"').replace('"message"', '"body"').replace('"type"', '"channel"'),
        OK.replace('"to"', '"To"').replace('"message"', '"Message"').replace('"type"', '"Type"'),
        OK.replace('"to"', '"destination"').replace('"message"', '"text"').replace('"type"', '"method"'),
        OK[:-1] + ', "confidence": 0.99, "latency_ms": 120}',
        '{"to": "marta@app.com", "message": "hola, ven a las 10:00"}',
        f"He extraído la información correctamente:\n```json\n{OK}\n```",
        f"Output:\n```\n{OK}\n```",
        f"El destino es {{marta}} y enviaré esto. En formato JSON: {OK}",
        OK[:-1] + " ...",
        OK.replace('"', "'"),
        '{to: "marta@app.com", message: "hola, ven a las 10:00", type: "email"}',
    ],
)
def test_repairs_every_noisy_format(raw):
    result = parse_notification(raw, INPUT)
    assert result.model_dump() == {
        "to": "Marta@app.com",
        "message": "hola, ven a las 10:00",
        "type": "email",
    }


@pytest.mark.parametrize("message", ['di "hola" y ya', "l'hora d'ara", "línea 1\nlínea 2"])
def test_keeps_unescaped_characters_in_message(message):
    quote = "'" if "'" in message else '"'
    raw = "{'to': 'a@b.com', 'message': 'X', 'type': 'email'}".replace("'", quote).replace("X", message)
    assert parse_notification(raw, "a@b.com").message == message


@pytest.mark.parametrize("message", ['dice "hola"... y se va', 'usa "x"} y ya'])
def test_does_not_cut_message_at_inner_quotes(message):
    raw = f'{{"to": "a@b.com", "message": "{message}", "type": "email"}}'
    assert parse_notification(raw, "a@b.com").message == message


@pytest.mark.parametrize("message", ['pon "a", b: "c" fin', 'pon "a", b: 5 fin', 'pon "a", to: "c" fin'])
def test_rejects_message_with_ambiguous_end(message):
    raw = f'{{"to": "a@b.com", "message": "{message}", "type": "email"}}'
    with pytest.raises(ExtractionError):
        parse_notification(raw, "a@b.com")


@pytest.mark.parametrize(
    "raw",
    [
        "Lo siento, como IA no tengo permitido procesar datos de contacto personales.",
        "",
        '{"message": "hola", "type": "email"}',
        '{"to": "marta@app.com", "message": "hola, ven a l',
        '{"to": "marta@app.com", "message": "  ", "type": "email"}',
        '{"to": "otra@app.com", "message": "hola", "type": "email"}',
        '{"to": "marta@app.com", "message": "hola", "type": "sms"}',
        '{"to": "marta@app.com", "message": {"a": 1}, "type": "email"}',
    ],
)
def test_rejects_unsafe_output_and_asks_for_retry(raw):
    with pytest.raises(ExtractionError) as error:
        parse_notification(raw, INPUT)
    assert error.value.retryable


def test_explicit_null_is_final():
    with pytest.raises(ExtractionError) as error:
        parse_notification('{"to": null, "message": "hola", "type": null}', "di hola")
    assert not error.value.retryable


@pytest.mark.parametrize(
    ("extracted", "user_input", "expected"),
    [
        ("600-111-222", "SMS al 600-111-222 que sí", "600111222"),
        ("600111222", "SMS al 600 111 222: ok", "600111222"),
        ("600111222", "SMS al +34-600111222: ok", "+34600111222"),
        ("+34600111222", "SMS al +34 600 111 222: ok", "+34600111222"),
    ],
)
def test_phone_is_taken_from_user_input(extracted, user_input, expected):
    raw = f'{{"to": "{extracted}", "message": "ok", "type": "sms"}}'
    assert parse_notification(raw, user_input).to == expected


@pytest.mark.parametrize(
    ("extracted", "user_input"),
    [
        ("test@x.com", "Email a ana+test@x.com: hola"),
        ("brien@x.com", "Email a o'brien@x.com: hola"),
        ("a@b.com", "Email a a@b.com.es: hola"),
        ("600111222", "SMS al 9600111222: hola"),
    ],
)
def test_rejects_partially_copied_recipient(extracted, user_input):
    with pytest.raises(ExtractionError):
        parse_notification(f'{{"to": "{extracted}", "message": "hola"}}', user_input)
