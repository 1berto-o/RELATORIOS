"""Verificação de segurança executada antes do servidor (Start Command do Render).

`python -m app.security_check && uvicorn app.main:app ...`: versões sem este módulo
(anteriores ao piso de segurança) ou com rota administrativa desprotegida não iniciam, e o
Render mantém o deploy anterior no ar. O Start Command configurado no painel do Render não
é alterado por reversões no Git.
"""

from __future__ import annotations

import sys

from fastapi import FastAPI

SECURITY_FLOOR = "2.6.1"


def main(target: FastAPI | None = None) -> int:
    from app.core.admin_auth import unprotected_admin_routes

    if target is None:
        try:
            from app.main import app as target
        except RuntimeError as exc:
            print(f"Verificação de segurança falhou: {exc}", file=sys.stderr)
            return 1
    found = unprotected_admin_routes(target)
    if found:
        print("Verificação de segurança falhou: rotas sem proteção: " + "; ".join(found), file=sys.stderr)
        return 1
    print(f"Verificação de segurança OK (piso {SECURITY_FLOOR}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
