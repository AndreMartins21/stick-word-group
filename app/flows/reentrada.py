"""`/rejoin` no privado (M68, ADR-0066): o dono, já com o número novo pareado, manda o bot voltar
aos grupos pelo link guardado. Aqui só se monta e se consulta a fila (síncrono, no banco); quem
entra de fato, um grupo a cada poucos minutos, é a `Reentrada` do agendador
(`services/convites.py`)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime

from app import messages
from app.domain.convites import (
    INTERVALO_DA_REENTRADA,
    JANELA_DE_ATIVIDADE,
    Convite,
    EstadoReentrada,
    StatusReentrada,
    elegivel_para_reentrada,
)
from app.logging_config import registrar_evento
from app.repo.base import Banco

logger = logging.getLogger(__name__)


def nomes_dos_grupos(banco: Banco) -> dict[str, str | None]:
    """O nome salvo no `!activate` de cada grupo ativo (o número novo pode nem estar no grupo
    ainda, então o assunto do WhatsApp não serve aqui)."""
    return {g.id: g.nome for g in banco.listar_grupos_ativos()}


def _atividade(banco: Banco, grupo_id: str, agora: datetime) -> int:
    return len(banco.do_espaco(grupo_id).listar_respostas(desde=agora - JANELA_DE_ATIVIDADE))


def iniciar(banco: Banco, agora: datetime, grupo_autorizado: Callable[[str], bool]) -> str:
    """Começa a reentrada (ou retoma uma pausada) e devolve a resposta ao dono. A fila: turmas
    ativas com código, de onde o bot não foi removido e em que ele esteve nos últimos 14 dias,
    as mais ativas (respostas nos últimos 30 dias) primeiro."""
    estado = banco.obter_estado_reentrada()
    if estado.ativa and not estado.pausada:
        return messages.REJOIN_JA_RODANDO
    if estado.ativa:
        banco.salvar_estado_reentrada(
            replace(estado, pausada=False, falhas_seguidas=0, proxima_entrada_em=agora)
        )
        return messages.REJOIN_RETOMADO

    nomes = nomes_dos_grupos(banco)
    ativos = [c for c in banco.listar_convites() if grupo_autorizado(c.grupo_id)]
    elegiveis = [c for c in ativos if elegivel_para_reentrada(c, agora)]
    atividade = {c.grupo_id: _atividade(banco, c.grupo_id, agora) for c in elegiveis}
    fila = sorted(elegiveis, key=lambda c: (-atividade[c.grupo_id], c.grupo_id))
    ids_da_fila = {c.grupo_id for c in fila}
    for convite in banco.listar_convites():
        marca = StatusReentrada.NA_FILA if convite.grupo_id in ids_da_fila else None
        if convite.reentrada is not marca:
            banco.salvar_convite(replace(convite, reentrada=marca, reentrada_em=None))
    manuais = [nomes.get(c.grupo_id) for c in ativos if c.grupo_id not in ids_da_fila]
    sem_convite = [g for g in nomes if g not in {c.grupo_id for c in ativos}]
    manuais += [nomes[g] for g in sem_convite]
    if not fila:
        return messages.REJOIN_SEM_GRUPOS

    banco.salvar_estado_reentrada(
        EstadoReentrada(
            ativa=True,
            iniciada_em=agora,
            proxima_entrada_em=agora,
            fila=tuple(c.grupo_id for c in fila),
        )
    )
    registrar_evento(logger, "reentrada_iniciada", n=len(fila))
    media_minutos = sum(i.total_seconds() for i in INTERVALO_DA_REENTRADA) / 2 / 60
    return messages.rejoin_iniciado(len(fila), len(fila) * media_minutos / 60, manuais)


def parar(banco: Banco) -> str:
    estado = banco.obter_estado_reentrada()
    if not estado.ativa or estado.pausada:
        return messages.REJOIN_NADA_RODANDO
    banco.salvar_estado_reentrada(replace(estado, pausada=True))
    return messages.REJOIN_PAUSADO


def situacao(banco: Banco) -> str:
    estado = banco.obter_estado_reentrada()
    return resumo(banco, estado, banco.listar_convites())


def resumo(banco: Banco, estado: EstadoReentrada, convites: list[Convite]) -> str:
    nomes = nomes_dos_grupos(banco)

    def com(status: StatusReentrada) -> list[Convite]:
        return [c for c in convites if c.reentrada is status]

    return messages.rejoin_status(
        ativa=estado.ativa,
        pausada=estado.pausada,
        feitos=len(com(StatusReentrada.FEITO)),
        na_fila=len(estado.fila) if estado.ativa else 0,
        aguardando=[nomes.get(c.grupo_id) for c in com(StatusReentrada.AGUARDANDO_APROVACAO)],
        falharam=[nomes.get(c.grupo_id) for c in com(StatusReentrada.FALHOU)],
    )
