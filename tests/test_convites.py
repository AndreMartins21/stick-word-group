"""M67 (ADR-0066): o link de convite de cada turma, lido uma vez por dia num horário sorteado, a
cobertura no `/groups` e os avisos quando "Convidar via link" está desligada. Tudo com o
`FakeChannel`, o `MemoryBanco` e um relógio controlado: nenhuma rede."""

from __future__ import annotations

import logging
import random
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app import messages
from app.channel.fake import FakeChannel
from app.domain.convites import (
    ESPALHAR_PRIMEIRA_LEITURA,
    INTERVALO_DE_LEITURA,
    VARIACAO_DA_LEITURA,
    Cobertura,
    Convite,
    StatusConvite,
    StatusReentrada,
    cobertura,
    deve_avisar_o_grupo,
    elegivel_para_reentrada,
    mesmo_bot,
    primeira_leitura,
    proxima_leitura,
)
from app.repo.memory import MemoryBanco
from app.services.convites import GuardiaoDeConvites, marcar_para_ler, semear
from app.services.lembretes import Agendador
from tests.helpers import Relogio, montar

T0 = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
GRUPO = "120363000000000001@g.us"
OUTRO = "120363000000000002@g.us"
TERCEIRO = "120363000000000003@g.us"
CODIGO = "AbCdEfGhIjKlMnOpQrStUv"
DONO = "5531900000000"
BOT = {"5531988887777", "111222333444555"}


def minimo(a: float, _b: float) -> float:
    return a


def maximo(_a: float, b: float) -> float:
    return b


def meio(a: float, b: float) -> float:
    return (a + b) / 2


# --- Regras puras ------------------------------------------------------------------------------


def test_proxima_leitura_fica_entre_20_e_28_horas() -> None:
    assert proxima_leitura(T0, minimo) == T0 + INTERVALO_DE_LEITURA - VARIACAO_DA_LEITURA
    assert proxima_leitura(T0, maximo) == T0 + INTERVALO_DE_LEITURA + VARIACAO_DA_LEITURA
    assert proxima_leitura(T0, meio) == T0 + timedelta(hours=24)


def test_proxima_leitura_com_sorteio_de_verdade_varia_e_respeita_a_faixa() -> None:
    sorteio = random.Random(42)  # noqa: S311 (semente fixa: teste reprodutível)
    horarios = {proxima_leitura(T0, sorteio.uniform) for _ in range(50)}
    assert len(horarios) == 50  # cada leitura sorteia de novo
    assert all(T0 + timedelta(hours=20) <= h <= T0 + timedelta(hours=28) for h in horarios)


def test_primeira_leitura_se_espalha_nas_proximas_6_horas() -> None:
    assert primeira_leitura(T0, minimo) == T0
    assert primeira_leitura(T0, maximo) == T0 + ESPALHAR_PRIMEIRA_LEITURA


def test_aviso_ao_grupo_na_primeira_recusa_e_depois_uma_vez_por_semana_ate_3() -> None:
    recusado = Convite(grupo_id=GRUPO, status=StatusConvite.SEM_PERMISSAO)
    assert deve_avisar_o_grupo(recusado, T0)
    avisado = Convite(
        grupo_id=GRUPO, status=StatusConvite.SEM_PERMISSAO, avisos_enviados=1, ultimo_aviso_em=T0
    )
    assert not deve_avisar_o_grupo(avisado, T0 + timedelta(days=6))
    assert deve_avisar_o_grupo(avisado, T0 + timedelta(days=7))
    tres = Convite(grupo_id=GRUPO, status=StatusConvite.SEM_PERMISSAO, avisos_enviados=3)
    assert not deve_avisar_o_grupo(tres, T0 + timedelta(days=30))
    assert not deve_avisar_o_grupo(Convite(grupo_id=GRUPO, status=StatusConvite.OK), T0)


def test_elegivel_para_reentrada_precisa_de_codigo_presenca_recente_e_nao_ter_sido_removido() -> (
    None
):
    base = Convite(grupo_id=GRUPO, codigo=CODIGO, status=StatusConvite.OK, ultima_presenca=T0)
    assert elegivel_para_reentrada(base, T0 + timedelta(days=14))
    assert not elegivel_para_reentrada(base, T0 + timedelta(days=15))
    sem_codigo = Convite(grupo_id=GRUPO, status=StatusConvite.OK, ultima_presenca=T0)
    assert not elegivel_para_reentrada(sem_codigo, T0)
    removido = Convite(
        grupo_id=GRUPO, codigo=CODIGO, status=StatusConvite.FORA_DO_GRUPO, ultima_presenca=T0
    )
    assert not elegivel_para_reentrada(removido, T0)
    sem_permissao_com_codigo_antigo = Convite(
        grupo_id=GRUPO, codigo=CODIGO, status=StatusConvite.SEM_PERMISSAO, ultima_presenca=T0
    )
    assert elegivel_para_reentrada(sem_permissao_com_codigo_antigo, T0)  # o código pode valer


def test_mesmo_bot_compara_numero_ou_lid() -> None:
    convite = Convite(grupo_id=GRUPO, ids_do_bot=("5531988887777", "111222333444555"))
    assert mesmo_bot(convite, {"111222333444555"})
    assert not mesmo_bot(convite, {"5531977776666", "999"})
    assert mesmo_bot(Convite(grupo_id=GRUPO), {"5531977776666"})  # sem registro: assume o mesmo


@pytest.mark.parametrize(
    ("convite", "esperada"),
    [
        (None, Cobertura.DESCONHECIDA),
        (Convite(grupo_id=GRUPO), Cobertura.DESCONHECIDA),
        (Convite(grupo_id=GRUPO, status=StatusConvite.OK), Cobertura.RECUPERAVEL),
        (
            Convite(grupo_id=GRUPO, status=StatusConvite.OK, aprovacao_exigida=True),
            Cobertura.PRECISA_APROVACAO,
        ),
        (Convite(grupo_id=GRUPO, status=StatusConvite.SEM_PERMISSAO), Cobertura.SEM_PERMISSAO),
        (Convite(grupo_id=GRUPO, status=StatusConvite.FORA_DO_GRUPO), Cobertura.FORA_DO_GRUPO),
        (Convite(grupo_id=GRUPO, status=StatusConvite.ERRO), Cobertura.DESCONHECIDA),
    ],
)
def test_cobertura_de_cada_situacao(convite: Convite | None, esperada: Cobertura) -> None:
    assert cobertura(convite) is esperada


# --- O job diário (GuardiaoDeConvites) --------------------------------------------------------


class Cenario:
    def __init__(self, *, ativos: tuple[str, ...] = (GRUPO,), sortear=meio) -> None:  # type: ignore[no-untyped-def]
        self.relogio = Relogio()
        self.relogio.agora_ = T0
        self.banco = MemoryBanco()
        self.canal = FakeChannel(ids_do_bot=set(BOT))
        self.donos: list[str] = []
        self.desativados: set[str] = set()
        for i, grupo in enumerate(ativos):
            self.banco.ativar_grupo(grupo, nome=f"Turma {i + 1}", por=DONO, agora=T0)
            self.canal.grupos_do_bot.add(grupo)
            self.canal.convites_de_grupos[grupo] = f"{CODIGO[:-1]}{i}"

        async def avisar_dono(texto: str) -> None:
            self.donos.append(texto)

        self.guardiao = GuardiaoDeConvites(
            banco=self.banco,
            canal=self.canal,
            agora=self.relogio.agora,
            sortear=sortear,
            grupos_a_cobrir=lambda: [g.id for g in self.banco.listar_grupos_ativos()],
            grupo_autorizado=lambda g: g not in self.desativados,
            avisar_dono=avisar_dono,
        )

    def convite(self, grupo: str = GRUPO) -> Convite:
        convite = self.banco.obter_convite(grupo)
        assert convite is not None
        return convite

    async def ler_agora(self, grupo: str = GRUPO) -> Convite:
        marcar_para_ler(self.banco, grupo, self.relogio.agora())
        await self.guardiao.tick()
        return self.convite(grupo)

    def textos_no_grupo(self, grupo: str = GRUPO) -> list[str]:
        return [t for c, t in self.canal.textos_enviados if c == grupo]


def test_semear_cria_a_primeira_leitura_so_para_quem_nao_tem_convite() -> None:
    banco = MemoryBanco()
    banco.salvar_convite(Convite(grupo_id=GRUPO, codigo=CODIGO, status=StatusConvite.OK))

    assert semear(banco, [GRUPO, OUTRO, OUTRO], T0, maximo) == 1

    assert banco.obter_convite(GRUPO) == Convite(
        grupo_id=GRUPO, codigo=CODIGO, status=StatusConvite.OK
    )
    novo = banco.obter_convite(OUTRO)
    assert novo is not None and novo.proxima_leitura == T0 + ESPALHAR_PRIMEIRA_LEITURA


async def test_primeiro_tick_semeia_as_turmas_e_nao_le_antes_da_hora_sorteada() -> None:
    c = Cenario(ativos=(GRUPO, OUTRO), sortear=maximo)

    await c.guardiao.tick()

    assert all(x.status is StatusConvite.NAO_LIDO for x in c.banco.listar_convites())
    c.relogio.avancar(ESPALHAR_PRIMEIRA_LEITURA)
    await c.guardiao.tick()
    assert all(x.status is StatusConvite.OK for x in c.banco.listar_convites())


async def test_leitura_guarda_o_codigo_a_presenca_e_sorteia_a_proxima() -> None:
    c = Cenario(sortear=maximo)
    c.canal.grupos_com_aprovacao.add(GRUPO)

    convite = await c.ler_agora()

    assert convite.codigo == c.canal.convites_de_grupos[GRUPO]
    assert convite.status is StatusConvite.OK
    assert convite.lido_em == T0 and convite.ultima_presenca == T0
    assert convite.proxima_leitura == T0 + timedelta(hours=28)
    assert set(convite.ids_do_bot) == BOT
    assert convite.aprovacao_exigida is True
    assert c.canal.textos_enviados == []  # ler o link é silencioso


async def test_le_no_maximo_dois_grupos_por_tick() -> None:
    c = Cenario(ativos=(GRUPO, OUTRO, TERCEIRO))
    for grupo in (GRUPO, OUTRO, TERCEIRO):
        marcar_para_ler(c.banco, grupo, T0)

    await c.guardiao.tick()

    lidos = [x for x in c.banco.listar_convites() if x.status is StatusConvite.OK]
    assert len(lidos) == 2


async def test_sem_permissao_mantem_o_codigo_antigo_avisa_o_grupo_e_o_dono() -> None:
    c = Cenario()
    await c.ler_agora()
    c.canal.grupos_sem_permissao.add(GRUPO)

    convite = await c.ler_agora()

    assert convite.status is StatusConvite.SEM_PERMISSAO
    assert convite.codigo == c.canal.convites_de_grupos[GRUPO]
    assert convite.avisos_enviados == 1 and convite.ultimo_aviso_em == T0
    assert c.textos_no_grupo() == [messages.CONVITE_DESLIGADO]
    assert len(c.donos) == 1 and "Turma 1" in c.donos[0]


async def test_o_aviso_ao_grupo_se_repete_por_semana_ate_3_vezes() -> None:
    c = Cenario()
    c.canal.grupos_sem_permissao.add(GRUPO)

    for _ in range(6):
        await c.ler_agora()
        c.relogio.avancar(timedelta(days=4))

    assert c.textos_no_grupo() == [messages.CONVITE_DESLIGADO] * 3
    assert len(c.donos) == 1  # o dono só ouve da primeira vez


async def test_o_dono_recebe_uma_lista_por_hora_e_nao_uma_mensagem_por_grupo() -> None:
    c = Cenario(ativos=(GRUPO, OUTRO, TERCEIRO))
    c.canal.grupos_sem_permissao.update({GRUPO, OUTRO, TERCEIRO})

    await c.ler_agora(GRUPO)
    c.relogio.avancar(timedelta(minutes=10))
    await c.ler_agora(OUTRO)
    c.relogio.avancar(timedelta(minutes=10))
    await c.ler_agora(TERCEIRO)
    assert len(c.donos) == 1  # a primeira lista saiu; as outras esperam a hora
    c.relogio.avancar(timedelta(hours=1))
    await c.guardiao.tick()

    assert len(c.donos) == 2
    assert "Turma 2" in c.donos[1] and "Turma 3" in c.donos[1]


async def test_religar_a_opcao_volta_a_ok_e_zera_os_avisos() -> None:
    c = Cenario()
    c.canal.grupos_sem_permissao.add(GRUPO)
    await c.ler_agora()
    c.canal.grupos_sem_permissao.clear()

    convite = await c.ler_agora()

    assert convite.status is StatusConvite.OK
    assert convite.avisos_enviados == 0 and convite.ultimo_aviso_em is None


async def test_bot_removido_pelo_mesmo_numero_vira_fora_do_grupo_e_para_de_ler() -> None:
    c = Cenario()
    await c.ler_agora()
    c.canal.grupos_do_bot.discard(GRUPO)

    convite = await c.ler_agora()

    assert convite.status is StatusConvite.FORA_DO_GRUPO
    assert convite.proxima_leitura is None
    assert c.textos_no_grupo() == []


async def test_numero_novo_ainda_fora_do_grupo_nao_estraga_o_convite() -> None:
    """Depois de um ban, antes do `/rejoin`: o número novo não está nos grupos, e isso não pode
    marcar a turma como "removido" (ela sairia da fila da reentrada)."""
    c = Cenario()
    antes = await c.ler_agora()
    c.canal.grupos_do_bot.discard(GRUPO)
    c.canal.ids_do_bot = {"5531977776666", "999888777666555"}
    c.relogio.avancar(timedelta(days=1))

    convite = await c.ler_agora()

    assert convite.status is StatusConvite.OK
    assert convite.codigo == antes.codigo and convite.ultima_presenca == antes.ultima_presenca
    assert convite.ids_do_bot == antes.ids_do_bot
    assert convite.proxima_leitura is not None


async def test_erro_passageiro_mantem_a_cobertura_e_tenta_de_novo_em_30_a_90_min() -> None:
    c = Cenario(sortear=minimo)
    await c.ler_agora()
    c.canal.falha_ao_ler_convite = True

    convite = await c.ler_agora()

    assert convite.status is StatusConvite.OK
    assert convite.falhas_seguidas == 1
    assert convite.proxima_leitura == T0 + timedelta(minutes=30)
    for _ in range(2):
        convite = await c.ler_agora()
    assert convite.status is StatusConvite.ERRO  # 3 falhas seguidas


async def test_grupo_desativado_para_de_ser_lido() -> None:
    c = Cenario()
    c.desativados.add(GRUPO)

    convite = await c.ler_agora()

    assert convite.status is StatusConvite.NAO_LIDO
    assert convite.proxima_leitura is None


async def test_aprovado_depois_do_rejoin_a_leitura_marca_a_volta_como_feita() -> None:
    c = Cenario()
    c.banco.salvar_convite(
        Convite(
            grupo_id=GRUPO,
            codigo=CODIGO,
            status=StatusConvite.OK,
            reentrada=StatusReentrada.AGUARDANDO_APROVACAO,
        )
    )

    convite = await c.ler_agora()

    assert convite.reentrada is StatusReentrada.FEITO


async def test_o_codigo_nunca_aparece_no_log(caplog: pytest.LogCaptureFixture) -> None:
    c = Cenario()
    with caplog.at_level(logging.DEBUG):
        await c.ler_agora()
        c.canal.grupos_sem_permissao.add(GRUPO)
        await c.ler_agora()
        c.canal.falha_ao_ler_convite = True
        await c.ler_agora()

    codigo = c.canal.convites_de_grupos[GRUPO]
    assert caplog.records
    assert all(codigo not in r.getMessage() for r in caplog.records)
    assert all(codigo not in str(r.__dict__) for r in caplog.records)


async def test_agendador_roda_o_guardiao_e_uma_falha_nele_nao_cala_o_tick() -> None:
    m = montar()
    chamadas: list[str] = []

    class Quebrado:
        async def tick(self) -> None:
            chamadas.append("convites")
            raise RuntimeError("Firestore fora do ar")

    async def dormir(_: float) -> None:
        return None

    agendador = Agendador(
        router=m.router,
        banco=m.banco,
        agora=m.relogio.agora,
        fuso=ZoneInfo("UTC"),
        dormir=dormir,
        convites=Quebrado(),  # type: ignore[arg-type]
    )

    await agendador._tick()

    assert chamadas == ["convites"]
