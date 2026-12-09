"""Os dois passos do agendador ligados ao link de convite (M67/M68, ADR-0066).

- `GuardiaoDeConvites`: lê e guarda o link de cada turma uma vez por dia, num horário sorteado de
  novo a cada leitura (24 h ± 4 h). Grupo sem permissão ("Convidar via link" desligada e bot
  membro comum) recebe um pedido no próprio grupo, e o dono, a lista consolidada.
- `Reentrada`: depois do `/rejoin`, entra num grupo da fila a cada 4 a 8 min (sorteado), confere
  se entrou mesmo e avisa a turma; pausa sozinha depois de 3 falhas seguidas.

Os dois rodam no laço do `Agendador` (um minuto por tick), no próprio processo do bot: sem
Airflow, cron nem serviço novo na VM (ADR-0066). O código do convite nunca vai a log.
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import datetime, timedelta

from app import messages
from app.channel.base import ChannelDeConvites, SemPermissaoDeConvite
from app.domain.convites import (
    MAX_FALHAS_SEGUIDAS_NA_REENTRADA,
    Convite,
    EstadoReentrada,
    Sorteio,
    StatusConvite,
    StatusReentrada,
    deve_avisar_o_grupo,
    mesmo_bot,
    nova_tentativa,
    primeira_leitura,
    proxima_entrada,
    proxima_leitura,
)
from app.flows import reentrada
from app.flows.base import bloq
from app.logging_config import id_curto, registrar_evento
from app.repo.base import Banco

logger = logging.getLogger(__name__)

LEITURAS_POR_TICK = 2  # no máximo 2 grupos por minuto: nenhuma rajada de leituras
INTERVALO_DO_AVISO_AO_DONO = timedelta(hours=1)
FALHAS_ATE_MARCAR_ERRO = 3


def semear(banco: Banco, grupos: list[str], agora: datetime, sortear: Sorteio) -> int:
    """Turma sem documento em `convites/` (as que já existiam antes do M67) ganha a primeira
    leitura sorteada entre agora e 6 h. Devolve quantas foram semeadas."""
    conhecidos = {c.grupo_id for c in banco.listar_convites()}
    novos = [g for g in dict.fromkeys(grupos) if g not in conhecidos]
    for grupo_id in novos:
        banco.salvar_convite(
            Convite(grupo_id=grupo_id, proxima_leitura=primeira_leitura(agora, sortear))
        )
    return len(novos)


def marcar_para_ler(banco: Banco, grupo_id: str, agora: datetime) -> None:
    """Leitura no próximo tick: no `!activate` e quando o bot volta a um grupo ativo."""
    convite = banco.obter_convite(grupo_id) or Convite(grupo_id=grupo_id)
    banco.salvar_convite(replace(convite, proxima_leitura=agora))


class GuardiaoDeConvites:
    def __init__(
        self,
        *,
        banco: Banco,
        canal: ChannelDeConvites,
        agora: Callable[[], datetime],
        sortear: Sorteio,
        grupos_a_cobrir: Callable[[], list[str]],
        grupo_autorizado: Callable[[str], bool],
        avisar_dono: Callable[[str], Awaitable[None]] | None = None,
        por_tick: int = LEITURAS_POR_TICK,
    ) -> None:
        self._banco = banco
        self._canal = canal
        self._agora = agora
        self._sortear = sortear
        self._grupos_a_cobrir = grupos_a_cobrir
        self._grupo_autorizado = grupo_autorizado
        self._avisar_dono = avisar_dono
        self._por_tick = por_tick
        self._semeado = False
        self._novos_sem_permissao: list[str] = []
        self._ultimo_aviso_ao_dono: datetime | None = None

    async def tick(self) -> None:
        agora = self._agora()
        if not self._semeado:  # uma vez por processo: as turmas que ainda não têm convite
            grupos = await bloq(self._grupos_a_cobrir)
            if n := await bloq(semear, self._banco, grupos, agora, self._sortear):
                registrar_evento(logger, "convites_semeados", n=n)
            self._semeado = True
        vencidos = await bloq(self._banco.listar_convites_vencidos, agora, self._por_tick)
        for convite in vencidos:
            try:
                await self._ler(convite, agora)
            except Exception:  # um grupo com problema não pode calar os outros
                logger.exception("falha ao ler o convite de um grupo; os demais seguem")
        if len(vencidos) < self._por_tick:  # alcançou a fila: hora de contar ao dono
            await self._avisar_o_dono(agora)

    async def _ler(self, convite: Convite, agora: datetime) -> None:
        grupo_id = convite.grupo_id
        if not await bloq(self._grupo_autorizado, grupo_id):
            # desativado: para de ler; o `!activate` marca para ler de novo
            await bloq(self._banco.salvar_convite, replace(convite, proxima_leitura=None))
            return
        ids = await self._canal.bot_ids()
        try:
            codigo: str | None = await self._canal.group_invite_code(grupo_id)
            falha: StatusConvite | None = None
        except SemPermissaoDeConvite:
            codigo, falha = None, StatusConvite.SEM_PERMISSAO
        except Exception:
            logger.warning("não consegui ler o convite de um grupo")  # sem detalhe: nada sensível
            codigo, falha = None, StatusConvite.ERRO

        if codigo is not None:
            novo = await self._lido(convite, codigo, ids, agora)
        else:
            novo = await self._recusado(convite, falha or StatusConvite.ERRO, ids, agora)
        await bloq(self._banco.salvar_convite, novo)
        registrar_evento(
            logger, "convite_lido", espaco=id_curto(grupo_id), motivo=novo.status.value
        )

    async def _lido(self, convite: Convite, codigo: str, ids: set[str], agora: datetime) -> Convite:
        aprovacao = await self._canal.group_join_approval_required(convite.grupo_id)
        voltou = convite.reentrada is StatusReentrada.AGUARDANDO_APROVACAO
        return replace(
            convite,
            codigo=codigo,
            status=StatusConvite.OK,
            lido_em=agora,
            proxima_leitura=proxima_leitura(agora, self._sortear),
            ultima_presenca=agora,
            ids_do_bot=tuple(sorted(ids)) or convite.ids_do_bot,
            falhas_seguidas=0,
            aprovacao_exigida=convite.aprovacao_exigida if aprovacao is None else aprovacao,
            avisos_enviados=0,  # se a opção for desligada de novo, o grupo é avisado de novo
            ultimo_aviso_em=None,
            reentrada=StatusReentrada.FEITO if voltou else convite.reentrada,
            reentrada_em=agora if voltou else convite.reentrada_em,
        )

    async def _recusado(
        self, convite: Convite, falha: StatusConvite, ids: set[str], agora: datetime
    ) -> Convite:
        grupo_id = convite.grupo_id
        dentro = await self._canal.bot_in_group(grupo_id)
        if dentro is False:
            if mesmo_bot(convite, ids):  # o mesmo número que estava lá foi removido
                return replace(
                    convite, status=StatusConvite.FORA_DO_GRUPO, lido_em=agora, proxima_leitura=None
                )
            # número novo (depois de um ban) que ainda não voltou: nada muda até o `/rejoin`
            return replace(convite, proxima_leitura=proxima_leitura(agora, self._sortear))

        falhas = convite.falhas_seguidas + 1
        if falha is StatusConvite.ERRO:
            mantem = convite.status is not StatusConvite.NAO_LIDO
            return replace(
                convite,
                status=convite.status if mantem and falhas < FALHAS_ATE_MARCAR_ERRO else falha,
                falhas_seguidas=falhas,
                proxima_leitura=nova_tentativa(agora, self._sortear),
            )

        aprovacao = await self._canal.group_join_approval_required(grupo_id)
        novo = replace(
            convite,
            status=StatusConvite.SEM_PERMISSAO,  # mantém o último código: ele pode valer ainda
            lido_em=agora,
            proxima_leitura=proxima_leitura(agora, self._sortear),
            ultima_presenca=agora if dentro else convite.ultima_presenca,
            ids_do_bot=(tuple(sorted(ids)) or convite.ids_do_bot) if dentro else convite.ids_do_bot,
            falhas_seguidas=falhas,
            aprovacao_exigida=convite.aprovacao_exigida if aprovacao is None else aprovacao,
        )
        if dentro and deve_avisar_o_grupo(novo, agora):
            await self._canal.send_text(grupo_id, messages.CONVITE_DESLIGADO)
            if novo.avisos_enviados == 0:
                self._novos_sem_permissao.append(grupo_id)
            novo = replace(novo, avisos_enviados=novo.avisos_enviados + 1, ultimo_aviso_em=agora)
        return novo

    async def _avisar_o_dono(self, agora: datetime) -> None:
        """A lista de turmas recém-recusadas, no máximo uma mensagem por hora (a primeira passada
        pode recusar muitas)."""
        if not self._novos_sem_permissao or self._avisar_dono is None:
            return
        ultimo = self._ultimo_aviso_ao_dono
        if ultimo is not None and agora - ultimo < INTERVALO_DO_AVISO_AO_DONO:
            return
        nomes = await bloq(reentrada.nomes_dos_grupos, self._banco)
        lista = [nomes.get(g) for g in self._novos_sem_permissao]
        self._novos_sem_permissao = []
        self._ultimo_aviso_ao_dono = agora
        with contextlib.suppress(Exception):
            await self._avisar_dono(messages.convites_desligados_para_o_dono(lista))


class Reentrada:
    def __init__(
        self,
        *,
        banco: Banco,
        canal: ChannelDeConvites,
        agora: Callable[[], datetime],
        sortear: Sorteio,
        avisar_dono: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        self._banco = banco
        self._canal = canal
        self._agora = agora
        self._sortear = sortear
        self._avisar_dono = avisar_dono

    async def tick(self) -> None:
        """Um documento lido por tick (`meta/reentrada`); um grupo por vez, quando o horário
        sorteado chega."""
        agora = self._agora()
        estado = await bloq(self._banco.obter_estado_reentrada)
        if not estado.ativa or estado.pausada:
            return
        if estado.proxima_entrada_em is not None and agora < estado.proxima_entrada_em:
            return
        if not estado.fila:
            await self._terminar(replace(estado, ativa=False))
            return

        grupo_id, resto = estado.fila[0], estado.fila[1:]
        resultado = await self._entrar(grupo_id, agora)
        falhas = estado.falhas_seguidas + 1 if resultado is StatusReentrada.FALHOU else 0
        novo = replace(
            estado,
            fila=resto,
            falhas_seguidas=falhas,
            proxima_entrada_em=proxima_entrada(agora, self._sortear),
        )
        registrar_evento(
            logger, "reentrada_grupo", espaco=id_curto(grupo_id), motivo=resultado.value
        )
        if not resto:
            await self._terminar(replace(novo, ativa=False))
            return
        if falhas >= MAX_FALHAS_SEGUIDAS_NA_REENTRADA:
            novo = replace(novo, pausada=True)
            await self._avisar(messages.rejoin_pausado_por_falhas(falhas))
        await bloq(self._banco.salvar_estado_reentrada, novo)

    async def _entrar(self, grupo_id: str, agora: datetime) -> StatusReentrada:
        convite = await bloq(self._banco.obter_convite, grupo_id)
        if convite is None or convite.codigo is None:
            return StatusReentrada.FALHOU
        erro = False
        try:
            await self._canal.join_group(convite.codigo)
        except Exception:
            logger.warning("não consegui entrar num grupo pelo link")  # sem detalhe: nada sensível
            erro = True
        dentro = await self._canal.bot_in_group(grupo_id)
        if dentro:
            resultado = StatusReentrada.FEITO
            with contextlib.suppress(Exception):
                await self._canal.send_text(grupo_id, messages.VOLTEI_AO_GRUPO)
            ids = await self._canal.bot_ids()
            convite = replace(
                convite,
                ultima_presenca=agora,
                ids_do_bot=tuple(sorted(ids)) or convite.ids_do_bot,
                proxima_leitura=agora,  # lê o link de novo já com o número novo
            )
        elif not erro or convite.aprovacao_exigida:
            resultado = StatusReentrada.AGUARDANDO_APROVACAO
        else:
            resultado = StatusReentrada.FALHOU
        await bloq(
            self._banco.salvar_convite, replace(convite, reentrada=resultado, reentrada_em=agora)
        )
        return resultado

    async def _terminar(self, estado_final: EstadoReentrada) -> None:
        await bloq(self._banco.salvar_estado_reentrada, estado_final)
        texto = await bloq(
            reentrada.resumo, self._banco, estado_final, await bloq(self._banco.listar_convites)
        )
        await self._avisar(texto)

    async def _avisar(self, texto: str) -> None:
        if self._avisar_dono is not None:
            with contextlib.suppress(Exception):
                await self._avisar_dono(texto)
