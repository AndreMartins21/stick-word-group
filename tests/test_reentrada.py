"""M68 (ADR-0066): depois de um ban, o dono manda `/rejoin` pelo número novo e o bot volta a cada
turma pelo link guardado, um grupo a cada 4 a 8 min (sorteado), as mais ativas primeiro. Também o
`/groups` com a cobertura e o `!activate` marcando a leitura do link (M67)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from app import messages
from app.channel.fake import FakeChannel
from app.config import Settings
from app.domain.convites import (
    INTERVALO_DA_REENTRADA,
    Convite,
    EstadoReentrada,
    StatusConvite,
    StatusReentrada,
)
from app.domain.models import Resposta
from app.flows.admin import Acesso, ativar_grupo, comando_privado
from app.repo.memory import MemoryBanco
from app.services.convites import Reentrada
from tests.helpers import Relogio

T0 = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
DONO = "5531900000000"
ADMIN = "5531911111111"
GRUPOS = [f"12036300000000000{i}@g.us" for i in range(1, 6)]
NOVO_BOT = {"5531977776666", "999888777666555"}


def menor(a: float, _b: float) -> float:
    return a


class Cenario:
    """O bot antigo esteve em todas as turmas até ontem; o número novo, pareado, não está em
    nenhuma. Cada turma tem um link guardado."""

    def __init__(self, n: int = 3) -> None:
        self.relogio = Relogio()
        self.relogio.agora_ = T0
        self.banco = MemoryBanco()
        self.banco.adicionar_admin(ADMIN, por=DONO, agora=T0)
        self.canal = FakeChannel(ids_do_bot=set(NOVO_BOT))
        self.donos: list[str] = []
        self.grupos = GRUPOS[:n]
        for i, grupo in enumerate(self.grupos):
            self.banco.ativar_grupo(grupo, nome=f"Turma {i + 1}", por=DONO, agora=T0)
            codigo = f"codigo-secreto-{i}"
            self.canal.convites_de_grupos[grupo] = codigo
            self.banco.salvar_convite(
                Convite(
                    grupo_id=grupo,
                    codigo=codigo,
                    status=StatusConvite.OK,
                    ultima_presenca=T0 - timedelta(days=1),
                    ids_do_bot=("5531988887777",),
                    proxima_leitura=T0 + timedelta(hours=20),
                )
            )
        settings = Settings(
            _env_file=None,
            ALLOWED_NUMBER=DONO,
            BOT_NUMBER="5531977776666",
            WAHA_API_KEY="x",
            GCP_PROJECT_ID="p",
        )
        self.acesso = Acesso(
            banco=self.banco,
            canal=self.canal,
            eh_dono=settings.eh_dono,
            grupos_fixos=(),
            max_grupos=10,
            agora=self.relogio.agora,
        )

        async def avisar_dono(texto: str) -> None:
            self.donos.append(texto)

        self.reentrada = Reentrada(
            banco=self.banco,
            canal=self.canal,
            agora=self.relogio.agora,
            sortear=menor,
            avisar_dono=avisar_dono,
        )

    async def rejoin(self, texto: str = "/rejoin", numero: str = DONO) -> str | None:
        resposta = await comando_privado(self.acesso, texto, numero)
        assert resposta is None or isinstance(resposta, str)
        return resposta

    async def passo(self) -> None:
        """Um tick no horário da próxima entrada."""
        estado = self.banco.obter_estado_reentrada()
        if estado.proxima_entrada_em is not None:
            self.relogio.agora_ = max(self.relogio.agora_, estado.proxima_entrada_em)
        await self.reentrada.tick()

    def convite(self, grupo: str) -> Convite:
        convite = self.banco.obter_convite(grupo)
        assert convite is not None
        return convite

    def reentrada_de(self, grupo: str) -> StatusReentrada | None:
        convite = self.banco.obter_convite(grupo)
        assert convite is not None
        return convite.reentrada


def _respostas(banco: MemoryBanco, grupo: str, n: int) -> None:
    for _ in range(n):
        banco.do_espaco(grupo).registrar_resposta(
            Resposta(
                entry="stall",
                autor_id="5531999998888",
                marcado=False,
                qualidade="bom",
                criado_em=T0 - timedelta(days=2),
            )
        )


async def test_so_o_dono_usa_o_rejoin() -> None:
    c = Cenario()

    assert await c.rejoin(numero=ADMIN) is None
    assert await c.rejoin(numero="5531922222222") is None
    assert c.banco.obter_estado_reentrada() == EstadoReentrada()


async def test_rejoin_monta_a_fila_com_as_turmas_mais_ativas_primeiro() -> None:
    c = Cenario()
    _respostas(c.banco, c.grupos[2], 5)
    _respostas(c.banco, c.grupos[1], 2)

    resposta = await c.rejoin()

    assert resposta is not None and resposta.startswith("🔁 Rejoining 3 classes")
    estado = c.banco.obter_estado_reentrada()
    assert estado.ativa and not estado.pausada
    assert estado.fila == (c.grupos[2], c.grupos[1], c.grupos[0])
    assert all(c.reentrada_de(g) is StatusReentrada.NA_FILA for g in c.grupos)


async def test_fora_da_fila_removido_sem_codigo_presenca_antiga_e_desativado() -> None:
    c = Cenario(n=5)
    g = c.grupos
    c.banco.salvar_convite(replace(c.convite(g[1]), status=StatusConvite.FORA_DO_GRUPO))
    c.banco.salvar_convite(replace(c.convite(g[2]), codigo=None))
    c.banco.salvar_convite(replace(c.convite(g[3]), ultima_presenca=T0 - timedelta(days=15)))
    c.banco.desativar_grupo(g[4])

    resposta = await c.rejoin()

    assert c.banco.obter_estado_reentrada().fila == (g[0],)
    assert resposta is not None
    assert "Turma 2" in resposta and "Turma 3" in resposta and "Turma 4" in resposta
    assert "Turma 5" not in resposta  # desativada: não é mais uma turma do bot


async def test_sem_nenhuma_turma_elegivel_avisa_e_nao_comeca() -> None:
    c = Cenario(n=1)
    c.banco.salvar_convite(replace(c.convite(c.grupos[0]), codigo=None))

    assert await c.rejoin() == messages.REJOIN_SEM_GRUPOS
    assert not c.banco.obter_estado_reentrada().ativa


async def test_entra_num_grupo_por_vez_no_horario_sorteado_e_avisa_a_turma() -> None:
    c = Cenario()
    await c.rejoin()
    primeiro = c.banco.obter_estado_reentrada().fila[0]

    await c.reentrada.tick()

    assert c.canal.entradas == [c.canal.convites_de_grupos[primeiro]]
    assert c.reentrada_de(primeiro) is StatusReentrada.FEITO
    assert (primeiro, messages.VOLTEI_AO_GRUPO) in c.canal.textos_enviados
    convite = c.banco.obter_convite(primeiro)
    assert convite is not None
    assert convite.ultima_presenca == T0 and set(convite.ids_do_bot) == NOVO_BOT
    assert convite.proxima_leitura == T0  # lê o link de novo, já com o número novo
    estado = c.banco.obter_estado_reentrada()
    assert estado.proxima_entrada_em == T0 + INTERVALO_DA_REENTRADA[0]

    c.relogio.avancar(INTERVALO_DA_REENTRADA[0] - timedelta(seconds=1))
    await c.reentrada.tick()
    assert len(c.canal.entradas) == 1  # ainda não chegou a hora


async def test_termina_sozinha_e_manda_o_resumo_ao_dono() -> None:
    c = Cenario()
    await c.rejoin()

    for _ in range(3):
        await c.passo()

    assert len(c.canal.entradas) == 3
    estado = c.banco.obter_estado_reentrada()
    assert not estado.ativa and estado.fila == ()
    assert len(c.donos) == 1 and c.donos[0].startswith("✅ *Rejoin finished*")
    assert "Back in: 3" in c.donos[0]


async def test_grupo_que_exige_aprovacao_fica_aguardando() -> None:
    c = Cenario(n=1)
    grupo = c.grupos[0]
    c.canal.grupos_com_aprovacao.add(grupo)
    await c.rejoin()

    await c.passo()

    assert c.reentrada_de(grupo) is StatusReentrada.AGUARDANDO_APROVACAO
    assert (grupo, messages.VOLTEI_AO_GRUPO) not in c.canal.textos_enviados
    assert "Turma 1" in c.donos[0]  # no resumo, entre as que esperam aprovação


async def test_tres_falhas_seguidas_pausam_e_avisam_o_dono() -> None:
    c = Cenario(n=5)
    c.canal.falha_ao_entrar = True
    await c.rejoin()

    for _ in range(4):
        await c.passo()

    assert len(c.canal.entradas) == 3
    estado = c.banco.obter_estado_reentrada()
    assert estado.ativa and estado.pausada and len(estado.fila) == 2
    assert c.donos == [messages.rejoin_pausado_por_falhas(3)]


async def test_stop_pausa_e_rejoin_retoma_de_onde_parou() -> None:
    c = Cenario()
    await c.rejoin()
    await c.passo()

    assert await c.rejoin("/rejoin stop") == messages.REJOIN_PAUSADO
    await c.passo()
    assert len(c.canal.entradas) == 1

    assert await c.rejoin() == messages.REJOIN_RETOMADO
    await c.passo()
    assert len(c.canal.entradas) == 2
    assert await c.rejoin() == messages.REJOIN_JA_RODANDO


async def test_um_restart_continua_a_fila_sem_entrar_duas_vezes() -> None:
    c = Cenario()
    await c.rejoin()
    await c.passo()
    c.reentrada = Reentrada(  # o container reiniciou: um objeto novo, o mesmo banco
        banco=c.banco, canal=c.canal, agora=c.relogio.agora, sortear=menor
    )

    await c.passo()
    await c.passo()

    assert len(c.canal.entradas) == 3 and len(set(c.canal.entradas)) == 3


async def test_status_mostra_feitos_fila_e_os_que_precisam_de_ajuda() -> None:
    c = Cenario()
    c.canal.grupos_com_aprovacao.add(c.grupos[0])
    await c.rejoin()
    await c.passo()

    resposta = await c.rejoin("/rejoin status")

    assert resposta is not None
    assert "🔁 *Rejoining the groups*" in resposta
    assert "Back in: 0 · Waiting in line: 2" in resposta
    assert "Turma 1" in resposta


async def test_opcao_desconhecida_mostra_o_uso() -> None:
    c = Cenario()
    assert await c.rejoin("/rejoin agora") == messages.REJOIN_USO


# --- M67 no admin: !activate e /groups -----------------------------------------------------------


async def test_activate_marca_o_link_para_ler_no_proximo_tick() -> None:
    c = Cenario(n=0)
    grupo = GRUPOS[0]

    ativar_grupo(c.acesso, grupo, ADMIN, "Turma A")

    convite = c.banco.obter_convite(grupo)
    assert convite is not None and convite.proxima_leitura == T0


async def test_groups_mostra_a_cobertura_de_cada_turma_e_o_total() -> None:
    c = Cenario(n=3)
    c.banco.salvar_convite(replace(c.convite(c.grupos[1]), status=StatusConvite.SEM_PERMISSAO))
    c.banco.salvar_convite(replace(c.convite(c.grupos[2]), aprovacao_exigida=True))

    resposta = await c.rejoin("/groups", numero=ADMIN)

    assert resposta is not None
    assert "🔗 1. Turma 1" in resposta
    assert "⚠️ 2. Turma 2" in resposta
    assert "⏳ 3. Turma 3" in resposta
    assert "*Recoverable if my number changes:* 2/3" in resposta
    assert messages.LEGENDA_DA_COBERTURA in resposta
