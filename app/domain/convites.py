"""Link de convite de cada turma e reentrada quando o número do bot muda (M67/M68, ADR-0066).

Regras puras, sem rede nem banco: quando ler de novo (com o fator aleatório), quem pode voltar pelo
link e quando avisar o grupo de que a opção "Convidar via link" está desligada. O código do convite
é **dado sensível**: quem o tem entra no grupo e vê o telefone dos alunos. Nada aqui o loga.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum

# Sorteio de um número em [a, b] (`random.Random().uniform`); os testes injetam um fixo.
Sorteio = Callable[[float, float], float]

INTERVALO_DE_LEITURA = timedelta(hours=24)
VARIACAO_DA_LEITURA = timedelta(hours=4)  # a próxima leitura sai entre 20 h e 28 h depois
ESPALHAR_PRIMEIRA_LEITURA = timedelta(hours=6)  # turmas antigas, na primeira passada
NOVA_TENTATIVA_APOS_ERRO = (timedelta(minutes=30), timedelta(minutes=90))
PRESENCA_RECENTE = timedelta(days=14)  # só volta a grupo em que o bot esteve até 14 dias antes
MAX_AVISOS_SEM_PERMISSAO = 3
INTERVALO_ENTRE_AVISOS = timedelta(days=7)
INTERVALO_DA_REENTRADA = (timedelta(minutes=4), timedelta(minutes=8))  # ~10 grupos por hora
MAX_FALHAS_SEGUIDAS_NA_REENTRADA = 3
JANELA_DE_ATIVIDADE = timedelta(days=30)  # ordem da reentrada: as turmas mais ativas primeiro


class StatusConvite(StrEnum):
    NAO_LIDO = "nao_lido"
    OK = "ok"
    SEM_PERMISSAO = "sem_permissao"  # bot membro comum com "Convidar via link" desligada
    FORA_DO_GRUPO = "fora_do_grupo"  # o mesmo número que estava lá não está mais (removido)
    ERRO = "erro"


class StatusReentrada(StrEnum):
    NA_FILA = "na_fila"
    FEITO = "feito"
    AGUARDANDO_APROVACAO = "aguardando_aprovacao"
    FALHOU = "falhou"


@dataclass(frozen=True)
class Convite:
    """`convites/{grupo}` (seção 7.1). `ids_do_bot`: os dígitos do número e do LID do bot que viu
    o grupo pela última vez; um número novo (depois de um ban) não confunde "não sou membro ainda"
    com "fui removido"."""

    grupo_id: str
    codigo: str | None = None
    status: StatusConvite = StatusConvite.NAO_LIDO
    lido_em: datetime | None = None
    proxima_leitura: datetime | None = None
    ultima_presenca: datetime | None = None
    ids_do_bot: tuple[str, ...] = ()
    falhas_seguidas: int = 0
    aprovacao_exigida: bool | None = None
    avisos_enviados: int = 0
    ultimo_aviso_em: datetime | None = None
    reentrada: StatusReentrada | None = None
    reentrada_em: datetime | None = None


@dataclass(frozen=True)
class EstadoReentrada:
    """`meta/reentrada`: a fila (ids, na ordem) fica aqui, para cada passo ler um documento só."""

    ativa: bool = False
    pausada: bool = False
    iniciada_em: datetime | None = None
    proxima_entrada_em: datetime | None = None
    falhas_seguidas: int = 0
    fila: tuple[str, ...] = field(default_factory=tuple)


def _sorteado(intervalo: tuple[timedelta, timedelta], sortear: Sorteio) -> timedelta:
    inicio, fim = intervalo
    return timedelta(seconds=sortear(inicio.total_seconds(), fim.total_seconds()))


def proxima_leitura(agora: datetime, sortear: Sorteio) -> datetime:
    """24 h ± 4 h, sorteado a cada leitura (não fixo por grupo): os horários se espalham pelo dia e
    mudam de um dia para o outro."""
    return (
        agora
        + INTERVALO_DE_LEITURA
        + _sorteado((-VARIACAO_DA_LEITURA, VARIACAO_DA_LEITURA), sortear)
    )


def primeira_leitura(agora: datetime, sortear: Sorteio) -> datetime:
    """Turma que ainda não tem convite (as que já existiam antes do M67): entre agora e 6 h."""
    return agora + _sorteado((timedelta(0), ESPALHAR_PRIMEIRA_LEITURA), sortear)


def nova_tentativa(agora: datetime, sortear: Sorteio) -> datetime:
    return agora + _sorteado(NOVA_TENTATIVA_APOS_ERRO, sortear)


def proxima_entrada(agora: datetime, sortear: Sorteio) -> datetime:
    return agora + _sorteado(INTERVALO_DA_REENTRADA, sortear)


def mesmo_bot(convite: Convite, ids_atuais: set[str]) -> bool:
    """Sem registro de quem viu (ou sem saber quem é o bot agora), assume que é o mesmo."""
    return not convite.ids_do_bot or not ids_atuais or bool(set(convite.ids_do_bot) & ids_atuais)


def deve_avisar_o_grupo(convite: Convite, agora: datetime) -> bool:
    """Grupo sem permissão: na primeira recusa e depois uma vez por semana, no máximo 3 vezes."""
    if convite.status is not StatusConvite.SEM_PERMISSAO:
        return False
    if convite.avisos_enviados >= MAX_AVISOS_SEM_PERMISSAO:
        return False
    return (
        convite.ultimo_aviso_em is None or agora - convite.ultimo_aviso_em >= INTERVALO_ENTRE_AVISOS
    )


def elegivel_para_reentrada(convite: Convite, agora: datetime) -> bool:
    """Tem código, o bot não foi removido de propósito e esteve lá nos últimos 14 dias."""
    return (
        convite.codigo is not None
        and convite.status is not StatusConvite.FORA_DO_GRUPO
        and convite.ultima_presenca is not None
        and agora - convite.ultima_presenca <= PRESENCA_RECENTE
    )


class Cobertura(StrEnum):
    """O marcador de cada turma no `/groups`."""

    RECUPERAVEL = "recuperavel"
    PRECISA_APROVACAO = "precisa_aprovacao"
    SEM_PERMISSAO = "sem_permissao"
    FORA_DO_GRUPO = "fora_do_grupo"
    DESCONHECIDA = "desconhecida"


def cobertura(convite: Convite | None) -> Cobertura:
    if convite is None or convite.status in {StatusConvite.NAO_LIDO, StatusConvite.ERRO}:
        return Cobertura.DESCONHECIDA
    if convite.status is StatusConvite.SEM_PERMISSAO:
        return Cobertura.SEM_PERMISSAO
    if convite.status is StatusConvite.FORA_DO_GRUPO:
        return Cobertura.FORA_DO_GRUPO
    if convite.aprovacao_exigida:
        return Cobertura.PRECISA_APROVACAO
    return Cobertura.RECUPERAVEL
