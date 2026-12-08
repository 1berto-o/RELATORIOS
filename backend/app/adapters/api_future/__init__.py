"""Adaptador futuro para API SGT — não implementado na Release 1.

A camada de domínio normalizado e de métricas deve permanecer independente
desta origem. Quando houver credencial autorizada, implementar leitura GET
somente, sem escrita.
"""


class SgtApiAdapterStub:
    def fetch(self) -> None:
        raise NotImplementedError(
            "Integração API SGT não implementada na Release 1. "
            "Aguarde credencial técnica autorizada."
        )
