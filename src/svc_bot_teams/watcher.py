"""Detecta chamados recém-atribuídos a técnicos da TI.

Fluxo (a cada ciclo):
  1. ``AssignmentWatcher.poll`` consulta no GLPI os chamados abertos de cada técnico.
  2. Os que ainda não foram avisados viram ``Notification``.
  3. Quem entrega o aviso (Teams, ou a tela com --console) chama ``confirm`` só quando
     a entrega deu certo; se falhar, o aviso volta no próximo ciclo.

Na primeira vez que um técnico é visto, os chamados que ele já tem são apenas
registrados (sem aviso) para não disparar uma enxurrada de mensagens.
"""

from __future__ import annotations

import logging
import os
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .glpi import GlpiError, GlpiUser, TicketSummary
from .glpi.types import AssignedTickets

logger = logging.getLogger(__name__)

MIN_INTERVAL_SECONDS = 15


@dataclass(frozen=True)
class WatchSettings:
    #: ID do grupo do GLPI cujos membros recebem os avisos (recomendado).
    tech_group_id: int | None
    #: Alternativa ao ID: nome completo do grupo (campo Nome, não o Código).
    tech_group: str
    #: Arquivo SQLite com os chamados já avisados.
    db_path: str
    #: Segundos entre as consultas ao GLPI.
    interval_seconds: int


def load_watch_settings(env: Mapping[str, str] | None = None) -> WatchSettings:
    env = os.environ if env is None else env
    raw_interval = env.get("POLL_INTERVAL_SECONDS", "").strip()
    try:
        interval = int(raw_interval) if raw_interval else 60
    except ValueError as error:
        raise ValueError("POLL_INTERVAL_SECONDS deve ser um número inteiro.") from error
    raw_group_id = env.get("GLPI_TECH_GROUP_ID", "").strip()
    try:
        group_id = int(raw_group_id) if raw_group_id else None
    except ValueError as error:
        raise ValueError(
            "GLPI_TECH_GROUP_ID deve ser o número do grupo "
            "(aparece no título da tela do grupo no GLPI, ex.: ID 1)."
        ) from error
    group_name = env.get("GLPI_TECH_GROUP", "").strip()
    if group_id is None and not group_name:
        raise ValueError(
            "Defina GLPI_TECH_GROUP_ID (recomendado) ou GLPI_TECH_GROUP no .env "
            "para dizer qual grupo do GLPI recebe os avisos."
        )
    db_path = env.get("NOTIFY_DB_PATH", "").strip() or "data/notifications.db"
    if any(ord(char) < 32 for char in db_path):
        # No .env, "data\teste.db" entre aspas duplas vira "data<TAB>este.db".
        raise ValueError(
            "NOTIFY_DB_PATH tem um caractere inválido. No .env, escreva o caminho com "
            "barra normal e sem aspas: NOTIFY_DB_PATH=data/teste.db"
        )
    return WatchSettings(
        tech_group_id=group_id,
        tech_group=group_name,
        db_path=db_path,
        interval_seconds=max(interval, MIN_INTERVAL_SECONDS),
    )


class NotifiedStore:
    """Memória (SQLite) de quais chamados já foram avisados a cada técnico."""

    def __init__(self, path: str | Path):
        path = str(path)
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path)
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS baseline (user_id INTEGER PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS notified (
                user_id   INTEGER NOT NULL,
                ticket_id INTEGER NOT NULL,
                PRIMARY KEY (user_id, ticket_id)
            );
            """
        )

    def has_baseline(self, user_id: int) -> bool:
        row = self._db.execute("SELECT 1 FROM baseline WHERE user_id = ?", (user_id,)).fetchone()
        return row is not None

    def set_baseline(self, user_id: int, ticket_ids: Iterable[int]) -> None:
        with self._db:
            self._db.execute("INSERT OR IGNORE INTO baseline (user_id) VALUES (?)", (user_id,))
            self._db.executemany(
                "INSERT OR IGNORE INTO notified (user_id, ticket_id) VALUES (?, ?)",
                [(user_id, ticket_id) for ticket_id in ticket_ids],
            )

    def notified_ids(self, user_id: int) -> set[int]:
        rows = self._db.execute(
            "SELECT ticket_id FROM notified WHERE user_id = ?", (user_id,)
        ).fetchall()
        return {ticket_id for (ticket_id,) in rows}

    def mark(self, user_id: int, ticket_id: int) -> None:
        with self._db:
            self._db.execute(
                "INSERT OR IGNORE INTO notified (user_id, ticket_id) VALUES (?, ?)",
                (user_id, ticket_id),
            )

    def retain_only(self, user_id: int, ticket_ids: Iterable[int]) -> None:
        """Esquece os chamados que saíram da lista do técnico (fechados/reatribuídos).

        Assim, se o chamado voltar a ser atribuído a ele, ele é avisado de novo.
        """
        keep = set(ticket_ids)
        stale = self.notified_ids(user_id) - keep
        with self._db:
            self._db.executemany(
                "DELETE FROM notified WHERE user_id = ? AND ticket_id = ?",
                [(user_id, ticket_id) for ticket_id in stale],
            )

    def close(self) -> None:
        self._db.close()


class _AssignedTicketsSource(Protocol):
    async def list_assigned_tickets(self, user_id: int) -> AssignedTickets: ...


@dataclass(frozen=True)
class Notification:
    technician: GlpiUser
    ticket: TicketSummary


class AssignmentWatcher:
    def __init__(self, glpi: _AssignedTicketsSource, store: NotifiedStore):
        self._glpi = glpi
        self._store = store

    async def poll(self, technicians: Iterable[GlpiUser]) -> list[Notification]:
        """Avisos pendentes: chamados abertos atribuídos a um técnico e ainda não avisados."""
        pending: list[Notification] = []
        for tech in technicians:
            try:
                assigned = await self._glpi.list_assigned_tickets(tech.id)
            except GlpiError as error:
                # Uma falha com um técnico não deve impedir os avisos dos outros.
                logger.warning("Falha ao consultar chamados de %s: %s", tech.login, error)
                continue

            current_ids = {ticket.id for ticket in assigned.tickets}
            if not self._store.has_baseline(tech.id):
                self._store.set_baseline(tech.id, current_ids)
                continue

            known = self._store.notified_ids(tech.id)
            pending.extend(
                Notification(tech, ticket)
                for ticket in assigned.tickets
                if ticket.id not in known
            )
            # Só esquece chamados quando a lista veio inteira; senão confundiria
            # "fora da página" com "não é mais dele".
            if assigned.complete:
                self._store.retain_only(tech.id, current_ids)
        return pending

    def confirm(self, notification: Notification) -> None:
        """Registra que o aviso foi entregue (para não repetir)."""
        self._store.mark(notification.technician.id, notification.ticket.id)
