from __future__ import annotations

import os
from collections.abc import Mapping

from .types import GlpiConfig

_REQUIRED = ("GLPI_URL", "GLPI_APP_TOKEN", "GLPI_USER_TOKEN")


def load_glpi_config(env: Mapping[str, str] | None = None) -> GlpiConfig:
    """Lê a configuração do GLPI das variáveis de ambiente."""
    env = os.environ if env is None else env
    missing = [key for key in _REQUIRED if not env.get(key, "").strip()]
    if missing:
        raise ValueError(
            f"Variáveis de ambiente ausentes: {', '.join(missing)}. "
            "Copie .env.example para .env e preencha."
        )
    return GlpiConfig(
        base_url=env["GLPI_URL"].strip(),
        app_token=env["GLPI_APP_TOKEN"].strip(),
        user_token=env["GLPI_USER_TOKEN"].strip(),
        ca_bundle=env.get("GLPI_CA_BUNDLE", "").strip() or None,
        use_system_certs=_flag(env.get("GLPI_USE_SYSTEM_CERTS"), default=False),
        verify_tls=_flag(env.get("GLPI_VERIFY_TLS"), default=True),
    )


def _flag(value: str | None, *, default: bool) -> bool:
    if value is None or not value.strip():
        return default
    return value.strip().lower() in {"1", "true", "yes", "sim", "on"}
