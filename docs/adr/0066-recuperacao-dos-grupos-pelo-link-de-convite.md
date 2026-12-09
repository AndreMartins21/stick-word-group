# ADR-0066: Recuperar as turmas pelo link de convite, com o job no laço do próprio bot

- **Status:** Aceito
- **Data:** 2026-12-09

## Contexto

O número do bot pode ser banido ou perdido a qualquer momento (WAHA/GOWS, API não oficial,
ADR-0054). Hoje a troca de número exige que um admin de cada grupo adicione o número novo à mão.
Com dezenas de cursinhos e centenas de turmas, isso leva dias, e algumas turmas nunca voltam.

Um teste real em 2026-12-09 (WAHA `gows-2026.11.1` local, pareado com o número do bot) mostrou:

- O bot lê o link de convite de um grupo (`GET /groups/{id}/invite-code`) quando é admin **ou**
  quando é membro comum com **"Convidar via link"** ligada. Com a opção desligada, o WhatsApp
  recusa: HTTP 500 com `you don't have the permission to get the group's invite link`.
- Com o código guardado, o bot saiu de um grupo e voltou sozinho (`POST /groups/join`). Voltou como
  membro, no **mesmo id de grupo**. Como o Firestore guarda tudo por esse id, a turma volta inteira.
- O GOWS expõe `IsJoinApprovalRequired`, mas **não** expõe "Convidar via link". A resposta do
  `invite-code` é texto puro, e a lista de grupos fica em cache depois de sair.

O usuário decidiu que os termos com o cliente exigem **"Convidar via link" ligada** em cada grupo
(o bot continua membro comum).

## Decisão

1. **Link diário (M67).** O bot lê o link de cada turma ativa uma vez por dia e o guarda em
   `convites/{grupo}`, fora de `espacos/` e das métricas. O código nunca vai a log nem ao
   WhatsApp. A próxima leitura é **sorteada a cada vez** em 24 h ± 4 h (`random.SystemRandom`), e
   a primeira, entre agora e 6 h. Os horários se espalham pelo dia e mudam de um dia para o outro.
   No máximo 2 grupos por minuto. Grupo sem permissão recebe um pedido no próprio grupo (na
   primeira recusa e depois uma vez por semana, até 3). O dono recebe a lista, no máximo uma
   mensagem por hora. O `/groups` mostra a cobertura de cada turma.
2. **Volta pelo `/rejoin` (M68).** O dono, já com o número novo pareado, manda `/rejoin`. O bot
   entra num grupo por vez, com intervalo sorteado de 4 a 8 min (~10 por hora), as turmas mais
   ativas primeiro. Só volta a turmas ativas em que esteve nos últimos 14 dias e de onde não foi
   removido. Para distinguir "fui removido" de "sou um número novo", o convite guarda os ids (número
   e LID) do bot que viu o grupo. A fila fica em `meta/reentrada`, então um restart continua de
   onde parou. Três falhas seguidas pausam a volta e avisam o dono.
3. **Onde roda:** como mais dois passos do `Agendador` que já existe, um laço `asyncio` no processo
   do bot, com tick de 60 s. O estado (próxima leitura, fila) fica no Firestore. Nada novo na VM nem
   no GCP.

## Alternativas consideradas

- **Airflow no Cloud Composer** — descartada. O ambiente fica ligado 24 h (scheduler, banco
  Cloud SQL, workers) e custa centenas de dólares por mês. Estimativas da comunidade dão
  ~US$ 500/mês para o menor ambiente do Composer 3, contra um projeto que cabe no nível gratuito
  (seção 10.8). Também seria preciso expor o WAHA ao Composer: hoje ele só escuta no loopback da VM
  e é acessado por túnel IAP. Para ~200 leituras por dia, o custo e a superfície de ataque não se
  justificam.
- **Daemon próprio na VM (systemd timer ou cron + script)** — descartada. É grátis, mas duplica o
  que o `Agendador` já faz: laço, relógio, estado no Firestore, tratamento de falha, logs
  estruturados. Também precisaria da API key do WAHA fora do container do bot e de mais um processo
  na e2-micro de 1 GB. Um cron não sorteia por grupo sem guardar estado, que é justamente o que o
  Firestore já guarda.
- **Cloud Scheduler + Cloud Run job** — descartada pelo mesmo motivo do WAHA fechado no loopback. Seria
  preciso abrir um caminho de rede até a VM só para isso.
- **Deslocamento fixo por grupo (como o jitter da diária, ADR-0053)** — descartado. O hash
  espalharia as turmas, mas cada uma leria sempre no mesmo horário. O usuário pediu um fator
  aleatório, e sortear a cada leitura também deixa o tráfego menos previsível.
- **Bot admin em todos os grupos** — não exigido. Funciona, mas pede mais ao professor do que ligar
  uma opção, e não é necessário: membro comum lê o link com a opção ligada.
- **Número reserva já dentro dos grupos** — fica para depois (ver
  `docs/ideas/recuperacao-dos-grupos-por-link.md`). Dispensaria a reentrada, mas é um contato a
  mais em cada grupo e dois números para o professor adicionar.
- **Volta automática quando o número muda** — descartada. Trocar de número já exige o QR (ação
  humana, ADR-0054), e um `FAILED` passageiro não deve disparar uma reentrada.

## Consequências

- Trocar de número deixa de depender de cada professor. Ficam no passo manual só as turmas com a
  opção desligada, as que exigem aprovação de admin e as que falharem. O `/rejoin status` lista
  todas.
- O ADR-0054 continua valendo (a troca de número é manual). Muda só o passo de "adicionar o número
  em cada grupo" do runbook.
- O código do convite é dado sensível guardado no Firestore. Ele entra nos backups (PITR, ADR-0051)
  e precisa continuar fora de logs, métricas e mensagens. Há teste garantindo que o log não o contém.
- O custo é baixo: cerca de 1 escrita por turma por dia e 2 leituras por tick (os convites
  vencidos e o estado da reentrada).
- **Monitorar:** taxa de `convite_lido` com `motivo=sem_permissao` (turmas fora dos termos) e, num
  ban real, se ~10 entradas por hora não disparam um novo bloqueio. Se dispararem, aumentar o
  intervalo (`INTERVALO_DA_REENTRADA`).
- Revisitar se o WhatsApp mudar a regra do convite para membros, se o WAHA passar a expor "Convidar
  via link", ou se o volume justificar o número reserva dentro dos grupos.
