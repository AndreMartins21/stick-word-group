"""Testes de app/channel/waha.py, com httpx.MockTransport — nunca toca a rede de verdade."""

from __future__ import annotations

import base64
import json

import httpx
import pytest
from pydantic import SecretStr

from app.channel.base import MidiaGrandeDemais, SemPermissaoDeConvite
from app.channel.waha import WahaChannel


def _canal(handler: httpx.MockTransport, **kwargs: object) -> WahaChannel:
    return WahaChannel(
        base_url="http://waha:3000",
        api_key=SecretStr("segredo-do-teste"),
        session="default",
        transport=handler,
        backoff_base=0.0,  # não esperar de verdade nos testes de retry
        **kwargs,  # type: ignore[arg-type]
    )


async def test_send_text_manda_o_corpo_certo() -> None:
    requisicoes: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requisicoes.append(request)
        return httpx.Response(200, json={"id": "abc"})

    canal = _canal(httpx.MockTransport(handler))
    await canal.send_text("5531999998888@c.us", "oi")
    await canal.aclose()

    assert len(requisicoes) == 1
    requisicao = requisicoes[0]
    assert requisicao.method == "POST"
    assert requisicao.url.path == "/api/sendText"
    assert requisicao.headers["X-Api-Key"] == "segredo-do-teste"
    assert json.loads(requisicao.content) == {
        "session": "default",
        "chatId": "5531999998888@c.us",
        "text": "oi",
    }


async def test_send_seen_manda_session_e_chat_id() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={})

    canal = _canal(httpx.MockTransport(handler))
    await canal.send_seen("5531999998888@c.us")
    await canal.aclose()


@pytest.mark.parametrize(
    ("ligado", "endpoint"), [(True, "/api/startTyping"), (False, "/api/stopTyping")]
)
async def test_typing_usa_o_endpoint_certo(ligado: bool, endpoint: str) -> None:
    chamado = {}

    def handler(request: httpx.Request) -> httpx.Response:
        chamado["path"] = request.url.path
        return httpx.Response(200, json={})

    canal = _canal(httpx.MockTransport(handler))
    await canal.typing("5531999998888@c.us", ligado)
    await canal.aclose()

    assert chamado["path"] == endpoint


async def test_session_status_le_o_campo_status() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/sessions/default"
        return httpx.Response(200, json={"name": "default", "status": "WORKING"})

    canal = _canal(httpx.MockTransport(handler))
    status = await canal.session_status()
    await canal.aclose()

    assert status == "WORKING"


async def test_resolve_lid_retorna_o_numero_quando_encontrado() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/default/lids/257161284317237"
        return httpx.Response(200, json={"lid": "257161284317237@lid", "pn": "5531999998888@c.us"})

    canal = _canal(httpx.MockTransport(handler))
    numero = await canal.resolve_lid("257161284317237@lid")
    await canal.aclose()

    assert numero == "5531999998888"


async def test_resolve_lid_retorna_none_quando_nao_encontrado() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"lid": "257161284317237@lid", "pn": None})

    canal = _canal(httpx.MockTransport(handler))
    numero = await canal.resolve_lid("257161284317237@lid")
    await canal.aclose()

    assert numero is None


async def test_tenta_de_novo_em_erro_5xx_e_depois_funciona() -> None:
    respostas = [httpx.Response(503), httpx.Response(200, json={"id": "abc"})]

    def handler(request: httpx.Request) -> httpx.Response:
        return respostas.pop(0)

    canal = _canal(httpx.MockTransport(handler))
    await canal.send_text("5531999998888@c.us", "oi")
    await canal.aclose()

    assert respostas == []


async def test_desiste_apos_esgotar_as_tentativas() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    canal = _canal(httpx.MockTransport(handler))
    with pytest.raises(httpx.HTTPStatusError):
        await canal.send_text("5531999998888@c.us", "oi")
    await canal.aclose()


async def test_erro_4xx_nao_tenta_de_novo() -> None:
    chamadas = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal chamadas
        chamadas += 1
        return httpx.Response(401)

    canal = _canal(httpx.MockTransport(handler))
    with pytest.raises(httpx.HTTPStatusError):
        await canal.send_text("5531999998888@c.us", "oi")
    await canal.aclose()

    assert chamadas == 1


async def test_send_file_manda_o_arquivo_em_base64() -> None:
    requisicoes: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requisicoes.append(request)
        return httpx.Response(200, json={"id": "abc"})

    canal = _canal(httpx.MockTransport(handler))
    await canal.send_file(
        "5531999998888@c.us", "stick-word-group.xlsx", b"conteudo", "application/x-teste", "legenda"
    )
    await canal.aclose()

    (requisicao,) = requisicoes
    assert requisicao.url.path == "/api/sendFile"
    assert json.loads(requisicao.content) == {
        "session": "default",
        "chatId": "5531999998888@c.us",
        "file": {
            "mimetype": "application/x-teste",
            "filename": "stick-word-group.xlsx",
            "data": base64.b64encode(b"conteudo").decode(),
        },
        "caption": "legenda",
    }


async def test_send_file_nao_tenta_de_novo_para_nao_duplicar_o_arquivo() -> None:
    chamadas = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal chamadas
        chamadas += 1
        return httpx.Response(500)

    canal = _canal(httpx.MockTransport(handler))
    with pytest.raises(httpx.HTTPStatusError):
        await canal.send_file("5531999998888@c.us", "a.xlsx", b"x", "application/x-teste")
    await canal.aclose()

    assert chamadas == 1


async def test_send_voice_manda_ogg_opus_em_base64() -> None:
    requisicoes: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requisicoes.append(request)
        return httpx.Response(200, json={"id": "abc"})

    canal = _canal(httpx.MockTransport(handler))
    await canal.send_voice("5531999998888@c.us", b"ogg-bytes")
    await canal.aclose()

    (requisicao,) = requisicoes
    assert requisicao.url.path == "/api/sendVoice"
    assert json.loads(requisicao.content) == {
        "session": "default",
        "chatId": "5531999998888@c.us",
        "file": {
            "mimetype": "audio/ogg; codecs=opus",
            "data": base64.b64encode(b"ogg-bytes").decode(),
        },
        "convert": False,
    }


async def test_send_voice_nao_tenta_de_novo_para_nao_duplicar_o_audio() -> None:
    chamadas = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal chamadas
        chamadas += 1
        return httpx.Response(500)

    canal = _canal(httpx.MockTransport(handler))
    with pytest.raises(httpx.HTTPStatusError):
        await canal.send_voice("5531999998888@c.us", b"x")
    await canal.aclose()

    assert chamadas == 1


async def test_leave_group_usa_o_endpoint_de_sair_do_grupo() -> None:
    vistos: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        vistos.append((request.method, request.url.path))
        return httpx.Response(200, json={})

    canal = _canal(httpx.MockTransport(handler))
    await canal.leave_group("120363000000000000@g.us")
    await canal.aclose()

    assert vistos == [("POST", "/api/default/groups/120363000000000000@g.us/leave")]


async def test_group_name_le_o_assunto_do_grupo() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/api/default/groups/120363000000000000@g.us"
        return httpx.Response(200, json={"id": "120363000000000000@g.us", "subject": "Turma A"})

    canal = _canal(httpx.MockTransport(handler))
    nome = await canal.group_name("120363000000000000@g.us")
    await canal.aclose()

    assert nome == "Turma A"


@pytest.mark.parametrize("campo", ["subject", "Subject", "Name", "name"])
async def test_group_name_aceita_o_nome_em_qualquer_formato_de_engine(campo: str) -> None:
    canal = _canal(httpx.MockTransport(lambda _: httpx.Response(200, json={campo: "Turma A"})))

    assert await canal.group_name("1@g.us") == "Turma A"
    await canal.aclose()


async def test_group_name_devolve_none_quando_falha_ou_nao_ha_assunto() -> None:
    respostas = iter([httpx.Response(404, json={}), httpx.Response(200, json={"id": "x@g.us"})])

    canal = _canal(httpx.MockTransport(lambda _: next(respostas)))

    assert await canal.group_name("1@g.us") is None  # o nome é só um enfeite: nunca levanta
    assert await canal.group_name("2@g.us") is None
    await canal.aclose()


# --- M17: menções e participantes de grupo ----------------------------------------------------


async def test_send_text_com_mencoes_manda_os_ids_e_o_texto_leva_o_arroba() -> None:
    corpos: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        corpos.append(json.loads(request.content))
        return httpx.Response(200, json={"id": "abc"})

    canal = _canal(httpx.MockTransport(handler))
    await canal.send_text(
        "120363000000000001@g.us", "@5531999998888 your turn", mentions=["5531999998888"]
    )
    await canal.aclose()

    assert corpos == [
        {
            "session": "default",
            "chatId": "120363000000000001@g.us",
            "text": "@5531999998888 your turn",
            "mentions": ["5531999998888@c.us"],  # o formato que a doc do WAHA mostra
        }
    ]


async def test_send_text_sem_mencoes_nao_manda_o_campo() -> None:
    corpos: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        corpos.append(json.loads(request.content))
        return httpx.Response(200, json={})

    canal = _canal(httpx.MockTransport(handler))
    await canal.send_text("5531999998888@c.us", "oi", mentions=[])
    await canal.aclose()

    assert "mentions" not in corpos[0]


async def test_group_participants_devolve_os_numeros_e_resolve_lids() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/default/groups/120363000000000001@g.us/participants/v2":
            return httpx.Response(
                200,
                json=[
                    {"id": "5531999998888@c.us", "role": "admin"},
                    {"id": "257161284317237@lid", "role": "participant"},
                    {"id": "999@lid", "role": "participant"},  # sem telefone conhecido
                ],
            )
        if request.url.path == "/api/default/lids/257161284317237":
            return httpx.Response(200, json={"pn": "5511988887777@c.us"})
        return httpx.Response(200, json={"pn": None})

    canal = _canal(httpx.MockTransport(handler))
    numeros = await canal.group_participants("120363000000000001@g.us")
    await canal.aclose()

    assert numeros == ["5531999998888", "5511988887777"]  # o LID sem número é descartado


async def test_group_participants_levanta_quando_o_waha_falha_para_o_chamador_usar_o_cache() -> (
    None
):
    canal = _canal(httpx.MockTransport(lambda _: httpx.Response(404, json={})))

    with pytest.raises(httpx.HTTPStatusError):
        await canal.group_participants("120363000000000001@g.us")
    await canal.aclose()


async def test_bot_ids_le_o_numero_e_o_lid_do_me_e_guarda_o_resultado() -> None:
    chamadas: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        chamadas.append(request.url.path)
        me = {
            "id": "553199051491@c.us",
            "lid": "119302179033090@lid",
            "pushName": "Stick Word Group",
        }
        return httpx.Response(200, json={"name": "default", "status": "WORKING", "me": me})

    canal = _canal(httpx.MockTransport(handler))
    ids = await canal.bot_ids()
    de_novo = await canal.bot_ids()
    await canal.aclose()

    assert ids == de_novo == {"553199051491", "119302179033090"}
    assert chamadas == ["/api/sessions/default"]  # uma ida só


async def test_bot_ids_falha_do_waha_vira_vazio_sem_levantar() -> None:
    canal = _canal(httpx.MockTransport(lambda _: httpx.Response(404)), max_tentativas=1)

    assert await canal.bot_ids() == set()
    await canal.aclose()


async def test_download_media_usa_o_host_e_a_api_key_do_bot_nao_o_da_url() -> None:
    requisicoes: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requisicoes.append(request)
        return httpx.Response(200, content=b"ogg-bytes")

    canal = _canal(httpx.MockTransport(handler))
    conteudo = await canal.download_media("http://localhost:3000/api/files/voz.oga?x=1")
    await canal.aclose()

    assert conteudo == b"ogg-bytes"
    (requisicao,) = requisicoes
    assert str(requisicao.url) == "http://waha:3000/api/files/voz.oga?x=1"
    assert requisicao.headers["X-Api-Key"] == "segredo-do-teste"


class _CorpoEmPedacos(httpx.AsyncByteStream):
    def __init__(self, pedacos: list[bytes]) -> None:
        self.pedacos = pedacos
        self.lidos = 0

    async def __aiter__(self):
        for pedaco in self.pedacos:
            self.lidos += 1
            yield pedaco


async def test_download_media_aborta_ao_passar_do_max_bytes_sem_ler_o_resto() -> None:
    corpo = _CorpoEmPedacos([b"x" * 400] * 100)

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=corpo)

    canal = _canal(httpx.MockTransport(handler))
    with pytest.raises(MidiaGrandeDemais):
        await canal.download_media("http://localhost:3000/api/files/a.oga", max_bytes=1000)
    await canal.aclose()

    assert corpo.lidos == 3  # parou no terceiro pedaço (1.200 bytes), sem ler os 97 restantes


async def test_download_media_recusa_pelo_content_length_sem_ler_o_corpo() -> None:
    corpo = _CorpoEmPedacos([b"x"])

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-length": "5000"}, stream=corpo)

    canal = _canal(httpx.MockTransport(handler))
    with pytest.raises(MidiaGrandeDemais):
        await canal.download_media("http://localhost:3000/api/files/a.oga", max_bytes=1000)
    await canal.aclose()

    assert corpo.lidos == 0


async def test_download_media_tenta_de_novo_em_5xx() -> None:
    respostas = iter([httpx.Response(503), httpx.Response(200, content=b"ogg")])

    canal = _canal(httpx.MockTransport(lambda _: next(respostas)))
    conteudo = await canal.download_media("http://localhost:3000/api/files/a.oga", max_bytes=10)
    await canal.aclose()

    assert conteudo == b"ogg"


# --- Link de convite e volta aos grupos (M67/M68, ADR-0066) -------------------------------------
# As respostas imitam o que o GOWS devolveu num teste real (2026-12-09): o código em texto puro e
# a recusa por permissão como 500.

GRUPO = "120363000000000001@g.us"
CODIGO = "AbCdEfGhIjKlMnOpQrStUv"


@pytest.mark.parametrize(
    "resposta",
    [
        httpx.Response(200, text=CODIGO),
        httpx.Response(200, json=CODIGO),
        httpx.Response(200, json=f"https://chat.whatsapp.com/{CODIGO}"),
        httpx.Response(200, json={"inviteCode": CODIGO}),
    ],
)
async def test_group_invite_code_aceita_texto_json_e_link(resposta: httpx.Response) -> None:
    caminhos: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        caminhos.append(request.url.path)
        return resposta

    canal = _canal(httpx.MockTransport(handler))
    assert await canal.group_invite_code(GRUPO) == CODIGO
    await canal.aclose()

    assert caminhos == [f"/api/default/groups/{GRUPO}/invite-code"]


async def test_recusa_por_permissao_vira_sem_permissao_sem_retentativa() -> None:
    chamadas: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        chamadas.append(request.url.path)
        return httpx.Response(
            500,
            json={
                "statusCode": 500,
                "exception": {
                    "message": "2 UNKNOWN: you don't have the permission to get the group's "
                    "invite link"
                },
            },
        )

    canal = _canal(httpx.MockTransport(handler))
    with pytest.raises(SemPermissaoDeConvite):
        await canal.group_invite_code(GRUPO)
    await canal.aclose()

    assert len(chamadas) == 1


async def test_outra_falha_ao_ler_o_convite_levanta_sem_o_corpo_na_mensagem() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="gateway caiu")

    canal = _canal(httpx.MockTransport(handler))
    with pytest.raises(httpx.HTTPStatusError) as erro:
        await canal.group_invite_code(GRUPO)
    await canal.aclose()

    assert "gateway" not in str(erro.value)


async def test_join_group_manda_o_codigo_no_corpo_uma_vez_e_devolve_o_id() -> None:
    requisicoes: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requisicoes.append(request)
        return httpx.Response(200, json={"id": GRUPO})

    canal = _canal(httpx.MockTransport(handler))
    assert await canal.join_group(CODIGO) == GRUPO
    await canal.aclose()

    assert len(requisicoes) == 1
    assert requisicoes[0].method == "POST"
    assert requisicoes[0].url.path == "/api/default/groups/join"
    assert CODIGO not in str(requisicoes[0].url)
    assert json.loads(requisicoes[0].content) == {"code": CODIGO}


async def test_join_group_nao_tenta_de_novo_num_5xx() -> None:
    chamadas: list[int] = []

    def handler(_: httpx.Request) -> httpx.Response:
        chamadas.append(1)
        return httpx.Response(500, json={})

    canal = _canal(httpx.MockTransport(handler))
    with pytest.raises(httpx.HTTPStatusError):
        await canal.join_group(CODIGO)
    await canal.aclose()

    assert len(chamadas) == 1


def _sessao_e_participantes(participantes: list[dict[str, str]]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/sessions/default":
            return httpx.Response(
                200,
                json={"status": "WORKING", "me": {"id": "5531988887777@c.us", "lid": "111@lid"}},
            )
        if request.url.path.endswith("/participants/v2"):
            return httpx.Response(200, json=participantes)
        return httpx.Response(404)

    return httpx.MockTransport(handler)


@pytest.mark.parametrize(
    ("participantes", "esperado"),
    [
        ([{"id": "111@lid", "role": "participant"}], True),  # o GOWS lista pelo LID
        ([{"id": "5531988887777@c.us", "role": "admin"}], True),
        ([{"id": "222@lid", "role": "participant"}], False),
    ],
)
async def test_bot_in_group_compara_com_o_numero_e_o_lid_do_bot(
    participantes: list[dict[str, str]], esperado: bool
) -> None:
    canal = _canal(_sessao_e_participantes(participantes))
    assert await canal.bot_in_group(GRUPO) is esperado
    await canal.aclose()


async def test_bot_in_group_sem_saber_quem_e_o_bot_devolve_none() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    canal = _canal(httpx.MockTransport(handler))
    assert await canal.bot_in_group(GRUPO) is None
    await canal.aclose()


@pytest.mark.parametrize(
    ("corpo", "esperado"),
    [
        ({"IsJoinApprovalRequired": True, "MemberAddMode": "all_member_add"}, True),
        ({"IsJoinApprovalRequired": False}, False),
        ({"subject": "Turma"}, None),  # outro engine: não dá para saber
    ],
)
async def test_group_join_approval_required_le_o_campo_do_gows(
    corpo: dict[str, object], esperado: bool | None
) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=corpo)

    canal = _canal(httpx.MockTransport(handler))
    assert await canal.group_join_approval_required(GRUPO) is esperado
    await canal.aclose()
