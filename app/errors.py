class PipelineError(Exception):
    """Un fallo que ya teníamos previsto. `retryable` dice si vale la pena volver a intentarlo."""

    def __init__(self, reason: str, *, retryable: bool) -> None:
        super().__init__(reason)
        self.retryable = retryable


class ProviderError(PipelineError):
    """El proveedor no contestó, o contestó con un error."""


class ExtractionError(PipelineError):
    """La IA contestó, pero su respuesta no sirve para enviar un mensaje con seguridad."""


def is_retryable(exc: BaseException) -> bool:
    return isinstance(exc, PipelineError) and exc.retryable
