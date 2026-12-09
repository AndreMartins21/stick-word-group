# Plano: recuperar os grupos pelo link de convite quando o número cair

> **Status:** implementado na branch `feature/recuperacao-por-link` (2026-12-09), ainda sem
> deploy: M66 (WAHA atualizado), M67 (link diário e cobertura) e M68 (`/rejoin`). A decisão
> está no [ADR-0066](../adr/0066-recuperacao-dos-grupos-pelo-link-de-convite.md) e o contrato, na
> spec (seções 5.2, 7.1, 8.3, 10.6b e marcos). Onde a implementação mudou um número deste plano,
> vale o código e a spec: presença recente de **14 dias** (não 7), intervalo da volta de **4 a 8
> min**, e a leitura no `!activate` acontece **no próximo tick** (até 1 min), não na resposta da
> ativação.

## 1. Problema

O bot usa o WAHA/GOWS, uma API não oficial do WhatsApp, e o número pode ser banido a qualquer
momento (ADR-0054). Hoje, trocar de número exige que **um admin de cada grupo adicione o número
novo à mão** (runbook, passo 3B.5). Com 50 cursinhos e centenas de turmas, isso leva dias, depende
de dezenas de professores e alguns grupos nunca voltam.

## 2. Ideia

1. **Todo dia**, em um horário aleatório por grupo, o bot lê o link de convite de cada turma ativa
   e o guarda no Firestore. Assim sempre há um código recente, mesmo que um admin tenha
   redefinido o link.
2. **Quando o número cair**, você pareia o número reserva, e o bot **entra sozinho**, com calma,
   em cada grupo usando o código guardado. O id do grupo (`...@g.us`) não muda, e tudo no
   Firestore é guardado por esse id. Por isso a turma volta com vocabulário, configurações e
   histórico intactos, sem `!activate`.
3. O `/groups` mostra a **cobertura**: quais turmas o bot consegue recuperar sozinho e quais não
   (e por quê). Assim dá para resolver o problema com o professor **antes** de precisar.

### Requisito do cliente: "Convidar via link" ligada (decisão de 2026-12-09)

O bot é membro comum nos grupos. Então a recuperação só funciona se a opção **"Convidar via link"**
estiver ligada (ou se o bot for admin, mas isso não é exigido). Isso vira **cláusula dos termos
de compromisso com o cliente**. Sugestão de texto:

> Para que a turma possa ser restaurada caso o número do bot mude (por bloqueio, perda ou troca do
> chip), cada grupo atendido deve manter ligada a opção **"Convidar via link"** (Dados do grupo →
> Permissões do grupo). Com ela desligada, a restauração automática daquela turma não é possível e
> o número novo terá de ser adicionado manualmente por um admin do grupo.

Na prática, o bot confere e avisa sozinho:

1. **Na entrada (`!activate`)** ele tenta ler o link na hora. Se não conseguir, a resposta da
   ativação já pede a um admin do grupo que ligue a opção.
2. **No primeiro deploy (turmas que já existem)** a primeira leitura mapeia todos os grupos. Em cada
   grupo sem permissão, o bot manda **uma** mensagem curta pedindo para ligar a opção, e o dono
   recebe no privado a lista consolidada.
3. **Depois disso**, a leitura diária descobre sozinha quem ligou (o grupo passa a 🔗) e quem
   desligou. Um grupo que continua sem permissão recebe um lembrete por semana, no máximo 3 vezes.
   Depois disso, só o dono vê (`/groups`).

Texto sugerido para o grupo (em inglês, como todo texto do bot, em `messages.py`):

> 🔗 Quick setup for this class: please ask a group admin to turn on *Invite via link* (Group info →
> Group permissions). If my number ever changes, that's how I come back on my own, with everything
> you studied saved.

## 3. O que o teste real provou (2026-12-09)

O teste rodou com o WAHA `gows-2026.11.1` local, pareado com o número do bot, em 3 grupos (bot
admin em um, membro comum em dois). Os scripts eram temporários, fora do repositório, e o código
apareceu sempre mascarado.

| Verificação | Resultado |
|---|---|
| `GET /api/{s}/groups/{id}/invite-code` com o bot **admin** | ✅ devolve o código (22 caracteres) |
| O mesmo com o bot **membro comum** | ✅ devolve o código |
| Bot **membro comum** com **"Convidar via link" desligada** | ❌ HTTP 500: `you don't have the permission to get the group's invite link` |
| `GET /api/{s}/groups/join-info?code=...` | ✅ reconhece o grupo certo, inclusive de **fora** dele |
| Bot sai do grupo (`leave`) e volta só com o código guardado (`POST /groups/join`) | ✅ volta como `participant`, mesmo id de grupo |
| O código continua o mesmo depois da reentrada | ✅ |
| `GET /groups/{id}` expõe a configuração do grupo | `IsJoinApprovalRequired` (aprovar novos membros) e `MemberAddMode` (`all_member_add` / `admin_add`); **não** expõe "Convidar via link" |

Detalhes que viraram requisito:

- A resposta do `invite-code` é **texto puro**, não JSON. O cliente precisa tratar os dois formatos.
- Depois do `leave`, o `GET /groups` **continua listando o grupo** (cache do GOWS). Para saber se o
  bot está dentro, use os participantes (`participants/v2`), não a lista de grupos.
- **"Convidar via link" vale de verdade.** Com a opção desligada e o bot como membro comum, o
  WhatsApp recusa a leitura. A regra fica assim: **o bot lê o link se for admin OU se a opção
  estiver ligada** (o padrão em grupos com menos de 33 pessoas).
- O GOWS **não mostra** essa opção: o `MemberAddMode` continuou `all_member_add` com a leitura
  recusada. A única forma de saber é tentar ler o link.
- A recusa chega como **HTTP 500**, não como 401/403, com a mensagem `you don't have the permission
  to get the group's invite link`. O cliente precisa reconhecer essa mensagem e devolver "sem
  permissão", **sem** as retentativas que hoje faz para qualquer 5xx.

### Ainda não confirmado (validar antes ou durante o M67)

1. **Aprovação de novos membros ligada.** Esperado: o `join` fica pendente até um admin aprovar.
   Falta ver o que o WAHA responde nesse caso, para marcar o estado certo.
2. **Número que nunca esteve no grupo.** No teste, quem voltou foi o próprio bot. O mecanismo é o
   mesmo para um número novo, mas vale um ensaio com o chip reserva num grupo de teste.
3. **O código antigo depois de desligar "Convidar via link".** Desligar a opção, em princípio, não
   redefine o link: o último código guardado continuaria valendo para a reentrada. Vale confirmar
   com um `join-info`.

### Achado colateral: o WAHA da produção não conecta mais

O `gows-2026.8.2` fixado no `docker-compose.yml` é recusado pelo WhatsApp com
`Client outdated (405)`. Se a VM for ligada como está, a sessão vai a `FAILED`. Isso parece um ban,
mas é só versão velha. Por isso este plano começa pela Fase 0.

## 4. Fases e marcos propostos

### Fase 0 (M66): atualizar o WAHA e não deixar envelhecer de novo

- Trocar a tag para `devlikeapro/waha:gows-2026.11.1` (a mais recente, de 2026-12-02) no
  `docker-compose.yml` e na spec 10.7.
- Registrar em `docs/ideas/lessons_learned.md` o sintoma (`Client outdated (405)` → sessão
  `FAILED`), a causa e a correção.
- No runbook, passo 2, antes de concluir "é ban": procurar `Client outdated` no log do WAHA. Se
  aparecer, é versão velha: atualizar a tag e fazer deploy.
- (Opcional) Um lembrete mensal para conferir se há tag nova do WAHA.

**Aceite:** com a VM ligada, a sessão volta a `WORKING` e o `make check` passa.

### Fase 1 (M67): guardar o link de cada turma todo dia e mostrar a cobertura

**Canal** (`app/channel/base.py`, `waha.py`, `fake.py`, `console.py`; a lógica de negócio continua
sem importar o WAHA):

| Método novo | Endpoint do WAHA |
|---|---|
| `group_invite_code(chat_id) -> str` | `GET /api/{s}/groups/{id}/invite-code` (texto ou JSON; recusa = 500 com `don't have the permission` → `SemPermissaoDeConvite`) |
| `group_settings(chat_id) -> ConfigDoGrupo` | `GET /api/{s}/groups/{id}`: `IsJoinApprovalRequired`, `MemberAddMode` |
| `join_group(codigo) -> str` | `POST /api/{s}/groups/join` `{"code": ...}` → `{"id": ...}` (usado na Fase 2) |
| `bot_no_grupo(chat_id) -> bool` | `participants/v2` (não a lista de grupos, que fica em cache) |

O bot **nunca** chama `invite-code/revoke`: isso quebraria o link de todos.

**Dados:** uma coleção nova, separada de `espacos/`:

```
convites/{grupo}   { codigo, lido_em, proxima_leitura, status: ok|sem_permissao|fora_do_grupo|erro,
                     falhas_seguidas, aprovacao_exigida: bool, ultima_presenca,
                     avisos_enviados, ultimo_aviso_em }
```

- Ela fica separada por segurança. O snapshot de métricas (M28) e qualquer listagem de `espacos/`
  nunca tocam no código, e dá para apagar ou restringir a coleção sem mexer nas turmas.
- O `codigo` é **dado sensível**: quem tem o link entra no grupo e vê o telefone dos alunos. Ele
  nunca vai a log (só `status` e `id_curto`), nunca aparece no WhatsApp e nunca entra em métricas.
  Um teste garante que o log não contém o código.
- `Banco`: `obter_convite`, `gravar_convite`, `listar_convites_vencidos(agora, limite)` e
  `listar_convites`. Contrato testado na memória e no emulador (`make test-emulador`).

**Job no `Agendador._tick`** (mesmo padrão dos outros passos: falha nunca derruba o tick):

- A cada tick, pega até **N grupos** com `proxima_leitura <= agora` (N pequeno, por exemplo 2 por
  minuto, para não gerar rajada). Cada um passa por `group_invite_code` e `group_settings`.
- **Fator aleatório:** depois de cada leitura, `proxima_leitura = agora + 24 h ± sorteio` (por
  exemplo ±4 h, sorteado a cada vez, não fixo por grupo). Os horários se espalham pelo dia e mudam
  de um dia para o outro. Opcional: só sortear entre 8h e 22h, no fuso da turma.
- **Sucesso:** grava código, `lido_em`, `ultima_presenca = agora` e zera `falhas_seguidas`.
- **Falha de permissão** (HTTP 500 com `don't have the permission`, sem retentativa):
  `status = sem_permissao`, **mantém o último código** (ele pode continuar valendo) e soma
  `falhas_seguidas`. Na primeira recusa vão a mensagem ao grupo e o aviso ao dono descritos em
  "Requisito do cliente" (seção 2). Depois, um lembrete semanal, no máximo 3 vezes
  (`convites/{grupo}.avisos_enviados` e `ultimo_aviso_em`).
- **Bot fora do grupo** (removido pelo professor, cliente cancelou): `status = fora_do_grupo`. Esse
  grupo **nunca** entra na reentrada.
- **Gatilhos extras:** ler na hora no `!activate` (a turma fica coberta desde o primeiro dia; sem
  permissão, a resposta da ativação já pede para ligar a opção) e quando o bot volta a um grupo
  ativo (`group.v2.join`).
- **Primeira passada depois do deploy:** todas as turmas ativas começam com
  `proxima_leitura = agora + sorteio de 0 a 6 h`, para o mapeamento inicial sair espalhado. O dono
  recebe a lista consolidada das sem permissão quando a passada termina.
- **Opcional:** assinar também o `group.v2.leave` no `WHATSAPP_HOOK_EVENTS` para marcar
  `fora_do_grupo` na hora em que o bot é removido.

**Cobertura no `/groups`** (textos em `app/messages.py`, em inglês): cada turma ativa ganha um
marcador, e o rodapé mostra o total:

```
🔗 recoverable   ⚠️ no link (since 3 days)   ⏳ admin approval required   ❔ not checked yet
Recoverable: 47/50 classes
```

**Aceite (TDD, tudo com `FakeChannel` e relógio falso):** a leitura renova o código e sorteia a
próxima entre 20 h e 28 h; com falha de permissão, o código antigo fica e o dono é avisado uma vez
na 3ª falha; bot fora do grupo vira `fora_do_grupo`; `!activate` lê na hora; o `/groups` mostra os
marcadores; o log nunca contém o código; o contrato do `Banco` passa na memória e no emulador.

### Fase 2 (M68): reentrada pelo comando `/rejoin`

**Quem dispara:** o dono, no privado, pelo número novo, com `/rejoin`. Não é automático: trocar de
número já exige o QR (ação humana, ADR-0054). O comando também evita que um `FAILED` passageiro
dispare uma reentrada à toa.

```
/rejoin          começa (ou retoma) a reentrada e mostra o plano: "48 classes, ~4 h"
/rejoin status   feitas, faltando, aguardando aprovação, falhas
/rejoin stop     pausa
```

**Quem entra na fila:** só turmas com `ativo = True`, `status != fora_do_grupo` e
`ultima_presenca` recente (por exemplo, até 7 dias antes do ban). Essa última condição prova que o
bot estava lá. Assim ele nunca volta a um grupo de onde foi tirado de propósito.

**Ritmo (o maior risco é um novo ban):** um número novo entrando em dezenas de grupos em minutos
parece spam. Então:

- **Ordem:** primeiro as turmas mais ativas (última resposta em `respostas/`), para o que mais
  importa voltar antes.
- **Intervalo aleatório entre entradas** (por exemplo, 3 a 8 min) e um teto por hora configurável
  (`REENTRADA_POR_HORA`, padrão conservador ~10). Com 200 turmas, isso leva cerca de 20 h. É
  aceitável, porque as primeiras horas cobrem as turmas que mais usam.
- **Freio automático:** se a sessão sair de `WORKING` ou houver várias falhas seguidas, a
  reentrada pausa sozinha e avisa o dono.

**Estado persistido** (um restart do container retoma de onde parou, sem entrar duas vezes):

```
reentrada/{grupo}   { status: na_fila|feito|aguardando_aprovacao|falhou, tentativa_em, erro }
```

**Em cada grupo:**

1. `join_group(codigo)`. Se der erro de link inválido, tenta ler o `join-info`. Se o link morreu
   (admin redefiniu depois da última leitura), marca `falhou: link_expirado` e o grupo vai para a
   lista manual.
2. Se o grupo exige aprovação, marca `aguardando_aprovacao` e o grupo vai para a lista do
   `/rejoin status`, para você avisar o professor.
3. Entrou: o grupo já está ativo no Firestore, então o bot funciona na hora. Manda **uma** mensagem
   curta (texto em `messages.py`, desligável):
   *"Hi, class! I'm back with a new number. Everything you studied is saved. Please save this
   contact. 🙌"*
4. O número antigo continua na lista de membros. A mensagem pode sugerir ao professor removê-lo.

**Runbook (`docs/runbooks/banimento-do-numero.md`, passo 3B):** o passo 5 ("um admin adiciona o
número em cada grupo") vira "mande `/rejoin` e acompanhe com `/rejoin status`". O passo manual fica
só para as turmas listadas como sem link, aguardando aprovação ou com falha.

**Ensaio (simulação de incêndio):** ao fim do M68, e depois a cada trimestre, num grupo de teste:
o bot sai, `/rejoin` com filtro só para esse grupo, e confere que voltou e que o `!group` mostra a
turma intacta.

**Aceite (TDD):** a fila respeita a ordem por atividade, o teto por hora e o intervalo sorteado;
grupos `fora_do_grupo` ou sem presença recente ficam de fora; aprovação pendente vira
`aguardando_aprovacao`; um restart retoma sem duplicar; `/rejoin stop` pausa; sessão caída pausa e
avisa; só o dono usa `/rejoin`.

## 4b. Onde o job roda e como entra o fator aleatório

**Opções avaliadas:**

| Opção | Custo | Encaixe | Veredito |
|---|---|---|---|
| Airflow no **Cloud Composer** | O ambiente fica ligado 24 h (scheduler, Cloud SQL, workers): centenas de dólares por mês. Estimativas da comunidade dão ~US$ 500/mês para o menor ambiente do Composer 3 | Precisaria alcançar o WAHA, que hoje só escuta no loopback da VM (túnel IAP). Seria abrir rede só para isso | ❌ caro demais para ~200 leituras por dia |
| **Daemon na VM** (systemd timer ou cron + script) | Grátis | Duplica laço, estado, logs e tratamento de falha que o bot já tem. Precisa da API key do WAHA fora do container e de mais um processo na e2-micro de 1 GB. Cron não sorteia por grupo sem guardar estado | ⚠️ funciona, mas é peça a mais |
| **Laço do próprio bot** (o `Agendador`, tick de 60 s) | Grátis | Já roda a diária, o semanal, os pendentes e o snapshot, com estado no Firestore, logs estruturados e "uma falha não cala as outras" | ✅ **escolhido** |

O job é **mais um passo do `Agendador`**, que já é um daemon: um laço `asyncio` dentro do processo
do bot, reiniciado pelo Docker (`restart: unless-stopped`). Nada novo na VM nem no GCP. Se um dia o
volume pedir um orquestrador, o passo é uma classe isolada (`GuardiaoDeConvites.tick`) e muda de
lugar sem mudar a lógica.

**O fator aleatório:**

- Cada turma tem a sua `proxima_leitura` em `convites/{grupo}`. A cada tick, uma consulta pega as
  vencidas (no máximo 2).
- Depois de cada leitura, a próxima é **sorteada de novo**: `agora + 24 h + sorteio(-4 h, +4 h)`,
  com `random.SystemRandom` (entropia do sistema, sem semente previsível). O horário muda todo dia,
  e cada turma tem o seu.
- **Primeira passada** (turmas que já existiam): `agora + sorteio(0, 6 h)`, para o mapeamento
  inicial não sair de uma vez.
- **Erro passageiro:** nova tentativa em `sorteio(30, 90 min)`.
- **Volta (`/rejoin`):** intervalo entre entradas `sorteio(4, 8 min)`.
- O sorteio é injetado (`sortear: Callable[[float, float], float]`), então os testes usam valores
  fixos (mínimo, máximo, meio) e um `random.Random(42)`.

## 5. O que muda em documentos (no mesmo PR de cada marco)

- **ADR-0066** "Recuperação dos grupos pelo link de convite". Substitui em parte o ADR-0054: a
  troca de número continua manual (QR), mas a volta aos grupos deixa de depender de cada
  professor. Alternativas: número reserva já dentro dos grupos (item 7), só o passo manual
  (status quo) e API oficial (já descartada no ADR-0054).
- **Spec:** 5.2 (`/rejoin`, marcadores do `/groups`), 7.1 (`convites/`, `reentrada/`), 8.1
  (`group.v2.leave`, se entrar), 8.3 (métodos novos do cliente), 10.6b (contingência), 10.7 (tag do
  WAHA) e a tabela de marcos.
- **Runbook** de banimento (passos 2 e 3B).
- **Termos de compromisso do cliente** (fora do repositório): a cláusula da seção 2.
- **Guia da turma** (`docs/guia/`, PT e EN): na parte de "como colocar o bot no grupo", deixar a
  opção "Convidar via link" ligada.

## 6. Custos e limites

- **Firestore:** cerca de 1 leitura do WhatsApp e 1 escrita por turma por dia (200 turmas = 200
  escritas/dia), bem dentro da cota gratuita. Sem IA.
- **WhatsApp:** 200 leituras de link por dia, espalhadas, é tráfego baixo. O ponto sensível é só a
  reentrada em massa, tratada pelo ritmo da Fase 2.
- **Memória da VM:** nada relevante. É um passo a mais no tick que já existe.

## 7. Decisões (como ficaram na implementação)

1. **Número reserva já dentro dos grupos:** fora por agora (ADR-0066, alternativas).
2. **Ritmo da reentrada:** 4 a 8 min sorteados (~10 grupos/hora). Ajustável em
   `INTERVALO_DA_REENTRADA` (`app/domain/convites.py`).
3. **Janela da leitura diária:** 24 h ± 4 h em qualquer horário. Ler o link é invisível para a
   turma, então não há motivo para evitar a madrugada.
4. **Mensagem no grupo depois de voltar:** sim, `VOLTEI_AO_GRUPO`.
5. **Ver o link:** não. Nem o `/groups` nem o `/rejoin` mostram o código.
6. **`group.v2.leave`:** não assinado. A leitura diária descobre a remoção em até ~28 h, e o
   `ids_do_bot` evita confundir remoção com número novo.
7. **"Aprovar novos membros":** não exigido nos termos. A turma aparece como `⏳` no `/groups` e
   como "esperando aprovação" no `/rejoin status`.
8. **Lembrete no grupo:** na primeira recusa e depois uma vez por semana, até 3.

### Ainda a validar com o WhatsApp de verdade

- O que o WAHA responde num `join` com aprovação exigida. O código não depende disso: confere com
  `bot_in_group` depois de entrar.
- Um número **novo** (o chip reserva) entrando por link num grupo de teste.
- Ensaio de ponta a ponta depois do deploy: num grupo de teste, o bot sai, `/rejoin` e `!group`.
