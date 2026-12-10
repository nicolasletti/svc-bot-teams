from __future__ import annotations

import asyncio
import html
import logging
import re
import ssl
from dataclasses import replace
from typing import Any

import httpx

from .text import html_to_text
from .types import (
    FIRST_CLOSED_STATUS,
    GROUP_ID,
    GROUP_NAME,
    TICKET_ID,
    TICKET_OPENED_AT,
    TICKET_REQUESTER,
    TICKET_STATUS,
    TICKET_STATUS_LABEL,
    TICKET_TECHNICIAN,
    TICKET_TITLE,
    TICKET_UPDATED_AT,
    USER_EMAIL,
    USER_ID,
    USER_LOGIN,
    AssignedTickets,
    GlpiConfig,
    GlpiUser,
    TicketFilter,
    TicketList,
    TicketSummary,
)

logger = logging.getLogger(__name__)

Row = dict[str, Any]

#: Erros de sessão que se resolvem abrindo uma nova sessão.
_SESSION_ERROR_CODES = {"ERROR_SESSION_TOKEN_INVALID", "ERROR_SESSION_TOKEN_MISSING"}

_MAX_TICKETS = 50
_TICKET_COLUMNS = [
    TICKET_ID,
    TICKET_TITLE,
    TICKET_STATUS,
    TICKET_OPENED_AT,
    TICKET_UPDATED_AT,
    TICKET_REQUESTER,
]
_API_SUFFIX = re.compile(r"/apirest\.php$", re.IGNORECASE)


class GlpiError(Exception):
    """Erro devolvido pelo GLPI (ou falha ao falar com ele)."""

    def __init__(self, message: str, code: str | None = None, status: int | None = None):
        super().__init__(message)
        self.code = code
        self.status = status


def normalize_base_url(url: str) -> str:
    """Garante que a URL termina em ``/apirest.php``, sem barras sobrando."""
    trimmed = url.strip().rstrip("/")
    return trimmed if _API_SUFFIX.search(trimmed) else f"{trimmed}/apirest.php"


def build_tls_verify(config: GlpiConfig) -> ssl.SSLContext | bool:
    """Decide como validar o certificado HTTPS do GLPI.

    Ordem: sem validação (só teste) > CA própria > certificados do sistema >
    pacote padrão do Python. Vale só para o GLPI; não muda o resto do processo.
    """
    if not config.verify_tls:
        logger.warning("Validação do certificado HTTPS do GLPI DESLIGADA. Use só em testes.")
        return False
    if config.ca_bundle:
        return ssl.create_default_context(cafile=config.ca_bundle)
    if config.use_system_certs:
        import truststore

        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    return True


class GlpiClient:
    """Cliente assíncrono da API REST (legada) do GLPI.

    Abre a sessão sob demanda, reaproveita o ``session_token`` e renova a sessão
    uma vez se ela tiver expirado. Use como ``async with`` ou chame ``aclose()``.
    """

    def __init__(self, config: GlpiConfig, http: httpx.AsyncClient | None = None):
        self._config = config
        self._api_url = normalize_base_url(config.base_url)
        self._web_url = _API_SUFFIX.sub("", self._api_url)
        self._http = http or httpx.AsyncClient(timeout=15.0, verify=build_tls_verify(config))
        self._owns_http = http is None
        self._session_token: str | None = None
        self._session_lock = asyncio.Lock()
        self._user_names: dict[int, str] = {}

    async def __aenter__(self) -> GlpiClient:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    # ------------------------------------------------------------------ API

    async def get_full_session(self) -> Row:
        """Perfil, entidades e usuário da sessão atual. Útil para diagnóstico."""
        return await self._request("getFullSession")

    async def find_user_by_email(self, email: str) -> GlpiUser | None:
        """Procura um usuário pelo e-mail.

        Só devolve se o e-mail bater exatamente (sem diferenciar maiúsculas),
        para nunca associar a pessoa errada.
        """
        wanted = email.strip().lower()
        if not wanted:
            return None

        params = {
            **_criterion(0, USER_EMAIL, "contains", wanted),
            **_force_display([USER_ID, USER_LOGIN, USER_EMAIL]),
        }
        _, rows = await self._search("User", params)

        for row in rows:
            emails = _to_string_list(row.get(str(USER_EMAIL)))
            user_id = _to_int(row.get(str(USER_ID)))
            if user_id is not None and wanted in (e.lower() for e in emails):
                return GlpiUser(
                    id=user_id,
                    login=str(row.get(str(USER_LOGIN)) or ""),
                    emails=emails,
                )
        return None

    async def list_tickets(
        self,
        user_id: int,
        *,
        status: TicketFilter = "open",
        limit: int = 10,
    ) -> TicketList:
        """Chamados em que o usuário é o requerente, do mais recente ao mais antigo."""
        limit = min(max(int(limit), 1), _MAX_TICKETS)

        params = {
            **_criterion(0, TICKET_REQUESTER, "equals", str(user_id)),
            **_force_display(_TICKET_COLUMNS),
            "sort": str(TICKET_UPDATED_AT),
            "order": "DESC",
            "range": f"0-{limit - 1}",
        }
        if status == "open":
            params.update(_criterion(1, TICKET_STATUS, "equals", "notold", link="AND"))

        total, rows = await self._search("Ticket", params)
        tickets = [t for row in rows if (t := self._to_ticket_summary(row)) is not None]
        # Defesa extra: não depende do valor especial ``notold`` ser entendido pelo GLPI.
        if status == "open":
            tickets = [t for t in tickets if t.status < FIRST_CLOSED_STATUS]
        return TicketList(total=total, tickets=await self._with_requester_names(tickets))

    async def get_ticket(self, ticket_id: int) -> Row:
        return await self._request(f"Ticket/{ticket_id}", {"expand_dropdowns": "true"})

    async def with_details(self, ticket: TicketSummary) -> TicketSummary:
        """Acrescenta categoria e descrição, lidas do próprio chamado.

        Se não der para ler, devolve o chamado como veio: é melhor avisar sem esses
        campos do que não avisar.
        """
        try:
            row = await self.get_ticket(ticket.id)
        except GlpiError as error:
            logger.warning("Sem categoria/descrição no #%s: %s", ticket.id, error)
            return ticket
        # Sem categoria o GLPI devolve o número 0, e não um nome.
        category = row.get("itilcategories_id")
        content = row.get("content")
        return replace(
            ticket,
            category=html.unescape(category).strip() or None if isinstance(category, str) else None,
            description=html_to_text(content) or None if isinstance(content, str) else None,
        )

    async def list_assigned_tickets(
        self, user_id: int, *, page_size: int = 50, max_tickets: int = 500
    ) -> AssignedTickets:
        """Todos os chamados abertos em que o usuário é o técnico responsável.

        Percorre as páginas até esgotar (ou até ``max_tickets``). ``complete`` diz se
        a lista está inteira, o que importa para decidir o que pode ser esquecido.
        """
        tickets: list[TicketSummary] = []
        fetched = 0
        total = 0
        while fetched < max_tickets:
            params = {
                **_criterion(0, TICKET_TECHNICIAN, "equals", str(user_id)),
                **_criterion(1, TICKET_STATUS, "equals", "notold", link="AND"),
                **_force_display(_TICKET_COLUMNS),
                "sort": str(TICKET_UPDATED_AT),
                "order": "DESC",
                "range": f"{fetched}-{fetched + page_size - 1}",
            }
            total, rows = await self._search("Ticket", params)
            if not rows:
                break
            fetched += len(rows)
            tickets.extend(t for row in rows if (t := self._to_ticket_summary(row)) is not None)
            if fetched >= total:
                break
        open_tickets = [t for t in tickets if t.status < FIRST_CLOSED_STATUS]
        return AssignedTickets(
            complete=fetched >= total,
            tickets=await self._with_requester_names(open_tickets),
        )

    async def list_group_members(self, group: int | str) -> list[GlpiUser]:
        """Usuários ativos de um grupo do GLPI (ex.: o grupo da TI), com e-mails.

        ``group`` pode ser o ID do grupo (recomendado: não muda) ou o nome completo.
        """
        group_ids = [group] if isinstance(group, int) else await self._find_group_ids(group)

        user_ids: dict[int, None] = {}  # preserva a ordem e remove duplicados
        for group_id in group_ids:
            links = await self._request(f"Group/{group_id}/Group_User")
            for link in links or []:
                user_id = _to_int(link.get("users_id"))
                if user_id is not None:
                    user_ids.setdefault(user_id)

        members: list[GlpiUser] = []
        for user_id in user_ids:
            user = await self._request(f"User/{user_id}")
            if not _is_active(user):
                continue
            emails = await self._request(f"User/{user_id}/UserEmail")
            full_name = f"{user.get('firstname') or ''} {user.get('realname') or ''}".strip()
            members.append(
                GlpiUser(
                    id=user_id,
                    login=str(user.get("name") or ""),
                    emails=[str(e["email"]) for e in emails or [] if e.get("email")],
                    display_name=html.unescape(full_name or str(user.get("name") or "")),
                )
            )
        return members

    async def _with_requester_names(self, tickets: list[TicketSummary]) -> list[TicketSummary]:
        """A busca devolve o requerente como ID (ex.: "15"); troca pelo nome da pessoa."""
        resolved: list[TicketSummary] = []
        for ticket in tickets:
            parts = [p.strip() for p in (ticket.requester or "").split(",")]
            if parts and all(p.isdigit() for p in parts):
                names = [await self._display_name(int(p)) for p in parts]
                ticket = replace(ticket, requester=", ".join(names))
            resolved.append(ticket)
        return resolved

    async def _display_name(self, user_id: int) -> str:
        """Nome completo do usuário (com cache). Se não der para ler, devolve o ID."""
        if user_id in self._user_names:
            return self._user_names[user_id]
        try:
            user = await self._request(f"User/{user_id}")
        except GlpiError:
            return str(user_id)  # sem cache: tenta de novo no próximo ciclo
        full_name = f"{user.get('firstname') or ''} {user.get('realname') or ''}".strip()
        name = html.unescape(full_name or str(user.get("name") or user_id))
        self._user_names[user_id] = name
        return name

    async def _find_group_ids(self, group_name: str) -> list[int]:
        """IDs dos grupos cujo **nome** (campo Nome, não o Código) é exatamente este."""
        wanted = group_name.strip().casefold()
        _, groups = await self._search(
            "Group",
            {
                **_criterion(0, GROUP_NAME, "equals", group_name.strip()),
                **_force_display([GROUP_ID, GROUP_NAME]),
            },
        )
        group_ids = [
            gid
            for row in groups
            if str(row.get(str(GROUP_NAME)) or "").strip().casefold() == wanted
            and (gid := _to_int(row.get(str(GROUP_ID)))) is not None
        ]
        if not group_ids:
            raise GlpiError(
                f'Grupo "{group_name}" não encontrado no GLPI. A busca usa o campo Nome '
                "(não o Código); ou informe o ID do grupo (GLPI_TECH_GROUP_ID)."
            )
        return group_ids

    async def close_session(self) -> None:
        """Encerra a sessão no GLPI. Seguro chamar mesmo sem sessão aberta."""
        token, self._session_token = self._session_token, None
        if token is None:
            return
        try:
            await self._send("killSession", headers={"Session-Token": token})
        except GlpiError:
            # A sessão expira sozinha; falhar ao encerrar não deve derrubar o chamador.
            pass

    async def aclose(self) -> None:
        await self.close_session()
        if self._owns_http:
            await self._http.aclose()

    # ------------------------------------------------------------ internals

    async def _search(self, itemtype: str, params: dict[str, str]) -> tuple[int, list[Row]]:
        result = await self._request(f"search/{itemtype}", params)
        # Sem resultados o GLPI omite ``data``.
        return int(result.get("totalcount") or 0), list(result.get("data") or [])

    def _to_ticket_summary(self, row: Row) -> TicketSummary | None:
        ticket_id = _to_int(row.get(str(TICKET_ID)))
        if ticket_id is None:
            return None
        status = _parse_status(row.get(str(TICKET_STATUS)))
        return TicketSummary(
            id=ticket_id,
            title=html.unescape(str(row.get(str(TICKET_TITLE)) or "")),
            status=status,
            status_label=TICKET_STATUS_LABEL.get(status, "Desconhecido"),
            opened_at=_to_optional_str(row.get(str(TICKET_OPENED_AT))),
            updated_at=_to_optional_str(row.get(str(TICKET_UPDATED_AT))),
            url=f"{self._web_url}/front/ticket.form.php?id={ticket_id}",
            requester=html.unescape(", ".join(_to_string_list(row.get(str(TICKET_REQUESTER))))) or None,
        )

    async def _ensure_session(self) -> str:
        # O lock faz chamadas simultâneas compartilharem a mesma abertura de sessão.
        async with self._session_lock:
            if self._session_token is None:
                self._session_token = await self._init_session()
            return self._session_token

    async def _init_session(self) -> str:
        body = await self._send(
            "initSession",
            headers={"Authorization": f"user_token {self._config.user_token}"},
        )
        token = body.get("session_token") if isinstance(body, dict) else None
        if not token:
            raise GlpiError("initSession não retornou session_token.")
        return str(token)

    async def _request(self, path: str, query: dict[str, str] | None = None) -> Any:
        """Chamada autenticada; renova a sessão uma vez se ela tiver expirado."""
        for attempt in (0, 1):
            token = await self._ensure_session()
            try:
                return await self._send(path, query, {"Session-Token": token})
            except GlpiError as error:
                if attempt == 0 and error.code in _SESSION_ERROR_CODES:
                    self._session_token = None
                    continue
                raise

    async def _send(
        self,
        path: str,
        query: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        try:
            response = await self._http.get(
                f"{self._api_url}/{path}",
                params=query,
                headers={
                    "Accept": "application/json",
                    "App-Token": self._config.app_token,
                    **(headers or {}),
                },
            )
        except httpx.TransportError as error:
            detail = str(error) or type(error).__name__
            # O texto muda conforme o motor: OpenSSL (inglês) ou Windows (traduzido).
            lowered = detail.lower()
            is_certificate_problem = "certifica" in lowered or "ssl" in lowered
            hint = (
                "O certificado do GLPI não é confiável para este computador. Defina "
                "GLPI_CA_BUNDLE=<caminho do .pem da CA/certificado do GLPI> ou "
                "GLPI_USE_SYSTEM_CERTS=true (usa os certificados do Windows, que "
                "precisam incluir a CA) no .env. Só para teste: GLPI_VERIFY_TLS=false."
                if is_certificate_problem
                else "Confira a URL e a conexão/VPN."
            )
            raise GlpiError(
                f"Falha de rede ao chamar o GLPI em {path}: {detail}. {hint}"
            ) from error

        try:
            body: Any = response.json() if response.content else None
        except ValueError:
            body = None

        if not response.is_success:
            # Erros do GLPI vêm como ["ERROR_CODE", "mensagem"].
            if isinstance(body, list) and body and isinstance(body[0], str):
                message = str(body[1]) if len(body) > 1 else body[0]
                raise GlpiError(message, code=body[0], status=response.status_code)
            hint = (
                " Confira a URL base (deve apontar para /apirest.php)."
                if response.status_code == 404
                else ""
            )
            raise GlpiError(
                f"GLPI respondeu HTTP {response.status_code} em {path}.{hint}",
                status=response.status_code,
            )
        if body is None:
            raise GlpiError(
                f"Resposta não-JSON em {path}. Confira a URL base e se a API REST está ativa.",
                status=response.status_code,
            )
        return body


# ---------------------------------------------------------------- helpers


def _criterion(
    index: int, field: int, searchtype: str, value: str, link: str | None = None
) -> dict[str, str]:
    params = {
        f"criteria[{index}][field]": str(field),
        f"criteria[{index}][searchtype]": searchtype,
        f"criteria[{index}][value]": value,
    }
    if link:
        params[f"criteria[{index}][link]"] = link
    return params


def _force_display(fields: list[int]) -> dict[str, str]:
    return {f"forcedisplay[{i}]": str(field) for i, field in enumerate(fields)}


def _to_string_list(value: Any) -> list[str]:
    """Campos com vários valores (ex.: e-mails) podem vir como texto, lista ou dict."""
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, list):
        return [s for item in value for s in _to_string_list(item)]
    if isinstance(value, dict):
        return [s for item in value.values() for s in _to_string_list(item)]
    return []


def _to_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _is_active(user: Row) -> bool:
    """Usuário ativo e não excluído (campos ausentes contam como ativo)."""
    truthy = (1, "1", True)
    inactive = "is_active" in user and user["is_active"] not in truthy
    return not inactive and user.get("is_deleted") not in truthy


def _to_optional_str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _parse_status(value: Any) -> int:
    """O status pode vir como número (1-6) ou como o rótulo traduzido."""
    as_int = _to_int(value)
    if as_int in TICKET_STATUS_LABEL:
        return as_int
    if isinstance(value, str):
        wanted = value.strip().lower()
        for code, label in TICKET_STATUS_LABEL.items():
            if label.lower() == wanted:
                return code
    return 0
