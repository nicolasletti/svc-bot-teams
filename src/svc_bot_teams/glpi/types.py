from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal


@dataclass(frozen=True)
class GlpiConfig:
    #: URL base do GLPI, com ou sem ``/apirest.php`` no final.
    base_url: str
    #: App-Token do cliente da API (Configurar > Geral > API).
    app_token: str
    #: User-Token do usuário de serviço.
    user_token: str
    #: Caminho de um .pem/.crt com a CA que assina o certificado do GLPI
    #: (use quando o GLPI tem certificado de uma CA interna).
    ca_bundle: str | None = None
    #: Usa o repositório de certificados do sistema operacional (no Windows, o
    #: mesmo que o navegador usa) em vez do pacote embutido do Python.
    use_system_certs: bool = False
    #: ``False`` desliga a validação do certificado. Só para testes.
    verify_tls: bool = True


# IDs dos campos de busca do Ticket (``GET /listSearchOptions/Ticket``).
# Valide contra a sua instância: plugins e versões podem alterar os IDs.
TICKET_TITLE = 1
TICKET_ID = 2
TICKET_REQUESTER = 4
TICKET_TECHNICIAN = 5
TICKET_STATUS = 12
TICKET_OPENED_AT = 15
TICKET_UPDATED_AT = 19

# IDs dos campos de busca do User (``GET /listSearchOptions/User``).
USER_LOGIN = 1
USER_ID = 2
USER_EMAIL = 5

# IDs dos campos de busca do Group (``GET /listSearchOptions/Group``).
GROUP_NAME = 1
GROUP_ID = 2

TICKET_STATUS_LABEL: dict[int, str] = {
    1: "Novo",
    2: "Em atendimento",
    3: "Em atendimento (planejado)",
    4: "Pendente",
    5: "Solucionado",
    6: "Fechado",
}

#: Status >= 5 são chamados encerrados (solucionado/fechado).
FIRST_CLOSED_STATUS = 5

TicketFilter = Literal["open", "all"]


@dataclass(frozen=True)
class GlpiUser:
    id: int
    login: str
    emails: list[str] = field(default_factory=list)
    display_name: str = ""


@dataclass(frozen=True)
class TicketSummary:
    id: int
    title: str
    #: Código numérico do status (1 a 6); 0 se não reconhecido.
    status: int
    status_label: str
    opened_at: str | None
    updated_at: str | None
    #: Link para abrir o chamado na interface web do GLPI.
    url: str
    #: Nome do(s) requerente(s), quando o GLPI informa.
    requester: str | None = None
    #: Categoria completa (ex.: "TI > Impressoras") e descrição em texto simples.
    #: A busca não traz estes campos; ``GlpiClient.with_details`` os preenche.
    category: str | None = None
    description: str | None = None


@dataclass(frozen=True)
class AssignedTickets:
    #: ``True`` quando a lista traz TODOS os chamados abertos do técnico (nada
    #: ficou de fora por limite de paginação).
    complete: bool
    tickets: list[TicketSummary]


@dataclass(frozen=True)
class TicketList:
    #: Total que atende ao filtro (pode ser maior que ``len(tickets)``).
    total: int
    tickets: list[TicketSummary]
