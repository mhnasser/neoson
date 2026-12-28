# Robot: estados e voz sem hardware

O cliente tem portas de captura, reprodução e display com adaptadores fake. Não abre
microfone, alto-falante ou LCD reais. O display recebe somente estados e avisos fixos.

## Demonstração

Configure o gateway de desenvolvimento com `NEOSON_LLM_PROVIDER=echo`,
`NEOSON_VOICE_PROVIDER=fake` e seu token local. No processo do Robot, configure
`NEOSON_API_TOKEN` e, se necessário, `NEOSON_GATEWAY_URL`. Ele não lê o `neoson.env`
do servidor. Não exponha tokens em argumentos ou histórico de comandos.

```bash
uv run --no-sync python -m neoson_robot.voice_main --simulate
uv run --no-sync python -m neoson_robot.voice_main --simulate --activate
```

Sem `--activate`, fica em idle e não captura nem envia. Com a flag, faz um único pedido
e encerra. `--simulate` produz silêncio, playback sem som e display em memória; o
modo real está em "Dispositivos reais" abaixo. O terminal mostra somente estado/aviso. A captura fake envia
`X-Neoson-Simulated: true`; o servidor rejeita se não estiver simulado.

`--gateway-url` escolhe o servidor; `--state-file` escolhe o estado local, padrão
`data/robot-session.json`. Quando a resposta informa sessão, salva somente UUID/versão/
hash da URL, atomicamente. Echo pode não informar sessão. Reinício carrega o UUID daquele
gateway, começa em idle e não repete áudio ou operação. Arquivo corrompido/de outro
gateway impede inicialização; use um arquivo novo para começar outra sessão. Não há
tokens, texto ou áudio nesse arquivo.

## Estados

### Rosto com wake word "Ei NeoSon"

Na sessão gráfica da Pi, com Tk/PipeWire e o ambiente privado do Robot carregado:

```bash
.venv/bin/python -m neoson_robot.touch_voice
# Para conferir em uma janela, sem os gestos da câmera:
.venv/bin/python -m neoson_robot.touch_voice --windowed
```

Diga **"Ei NeoSon"**; quando o display do peito mostrar **Escutando...**, faça o pedido.
O pedido termina com cerca de 0,64 s de silêncio (no máximo `--seconds`, padrão 12,
até 15 s); se cortar quem pausa no meio da frase, subir `END_SILENCE_FRAMES` em
`wake.py` para 10 (0,8 s). Sem fala em ~4 s depois da wake word, o robô volta ao
repouso sem enviar nada.
Depois de cada resposta falada, o robô continua escutando por cerca de 3 s sem a wake word
(rosto "escutando" e `Escutando...` no peito): é só continuar a conversa. Se ninguém
começar a falar nesses 3 s, volta a precisar de "Ei NeoSon". Ruído que a transcrição
não entende volta ao repouso sem aviso de erro.
Quando você se despede ("tchau", "até mais", "por hoje é só") ou pede para parar de
escutar, o modelo usa a ferramenta `end_conversation`. O robô responde e volta ao
repouso sem abrir outra janela. Para conversar de novo, diga "Ei NeoSon". O detector
local da wake word continua ativo; o histórico é preservado. Um agradecimento
isolado ou uma frase que apenas menciona uma despedida não deve encerrar a conversa.
O gateway envia `end_conversation` (padrão `false`) no resultado JSON e no evento
NDJSON `completed`; atualize gateway e Robot juntos para habilitar o comportamento.
O limiar de fala acompanha o ruído da sala também durante a conversa: som contínuo,
como chuva ou ventilador, vira fundo. Som que dura o pedido inteiro sem nenhuma pausa
(até `--seconds`) não é tratado como pedido: nada vai para a transcrição e o robô
volta ao repouso. Em repouso, o rosto fica
30 min acordado e 1 h dormindo, e recomeça acordado depois de cada conversa.
O peito mostra `Escutando...`, `Pensando...`, `Consultando...`, `Olhando...` e `Falando...` e volta
para CPU/RAM no fim; avisos curtos (`Nao consegui`, `Aprove na tela`, `Sem servidor`)
somem sozinhos. O rosto não mostra texto, exceto o painel de aprovação. Esfregar a tela
é carinho; três toques rápidos abrem a câmera e dois voltam; segurar 3 s com o dedo
parado, ou Esc, fecha (gestos no [runbook do rosto](rosto-do-robo.md)). No serviço
`robot-touch`, fechar encerra o processo e o systemd reabre o rosto depois de 15 s
(`Restart=always`, `RestartSec=15`), tempo para usar outro app na tela; nesse intervalo
não há escuta. Só `systemctl --user stop` deixa o rosto fechado. A parada normal sai com
0: `Failed with result` no journal indica problema de verdade. Isso depende de
`KillMode=mixed` na unidade; uma instalada antes dessa linha precisa ser refeita pelo
instalador.
Enquanto processa (transcrição, modelo ou ferramenta), o rosto faz "hmm" com três
pontinhos no lugar da boca, subindo um depois do outro ("carregando"). Escutando, a boca é
um zigue-zague que pulsa; ao falar, um "o" que abre e fecha no ritmo das sílabas. Emojis da
resposta mudam a expressão (com boca) por
4 s, e a boca continua falando: 😊 feliz, 😂 rindo, 😉 piscadela, 🤩 empolgado,
😮 surpreso, 😕 confuso, 🤔 pensando, 😢 triste, 😠 bravo, 😴 sono e 🥰 carinho. Não execute outra instância do rosto ou
do Robot junto.

Modelos da wake word (fora do Git), em `~/neoson-wake` ou `--wake-dir`:
`melspectrogram.onnx` e `embedding_model.onnx` (openWakeWord v0.5.1) e
`ei_neoson.onnx` (modelo da frase, treinado com vozes sintéticas). `--wake-threshold`
(padrão 0,9) troca acertos por menos disparos falsos: suba se acordar sozinho, desça
se não atender. Medido com vozes sintéticas que o modelo não viu no treino: a 0,9,
~93% de acerto e ~0,8 disparo falso por hora em 10,7 h de áudio comum; a 0,5, ~96% e
~3,6 por hora.

Para medir no ambiente real, compare no log quantas vezes ele acordou com quantos turnos teve
resposta. Cada disparo grava só a nota do detector, sem áudio nem texto:

```bash
journalctl --user -u neoson-robot-touch --since -7d -o short-iso | grep -E "acordou|1º áudio"
```

Um `acordou` sem `1º áudio` logo depois é disparo falso, desistência ou falha. Se os falsos
ficarem perto do limiar e os pedidos de verdade bem acima, suba `--wake-threshold`. Perguntas
feitas durante a conversa não têm `acordou`, porque dispensam a wake word.

Privacidade: o microfone fica sempre aberto, mas o áudio antes da wake word é
analisado em trechos de 80 ms na própria Pi e descartado (fica no máximo 3 s em
memória). Só a fala depois da wake word, ou dentro do minuto de conversa depois de uma
resposta, vai para o gateway e, de lá, para a transcrição configurada. Enquanto o robô fala, o microfone é ignorado, para ele não
se acordar com a própria voz. O fim da fala segue o ruído medido antes da wake word
(fala acima do dobro do ruído de fundo); em ambiente muito barulhento o pedido pode ir
até o limite de tempo.

A interface começa offline e só acorda após `health/ready` responder pronto.
Falhas de saúde usam espera de 1, 2, 4, 8, 16 e no máximo 30 segundos; conectada,
confere a cada 10 segundos. O teste de saúde não chama LLM. Wake word dita offline,
com outro turno em andamento ou com o painel de aprovação na tela é ignorada, sem
fila. Uma falha durante a fala nunca reenvia o pedido: é preciso chamar de novo. Um
erro pode ter ocorrido depois de um efeito; confira o canal autenticado antes de
repetir uma ação sensível. Se o microfone parar, o serviço sai com erro e o systemd
o reinicia.

Tk só desenha no thread principal; escuta/rede/reprodução rodam em segundo plano. O
estado vai para `$XDG_RUNTIME_DIR/neoson-robot-status` (texto fixo e validade, nunca
transcrição ou resposta), que o `neoson-chest` lê; um estado vale no máximo 2 min,
então o peito não fica preso se o Robot parar. Instalação: serviço `robot-touch` no
[runbook de serviços](servicos-continuos.md), somente após preparar a sessão gráfica.
Os testes usam microfone, detector e tela simulados; confirmar a wake word no equipamento.

| Estado | Origem |
|---|---|
| `idle` | Inicialização, conclusão ou cancelamento |
| `listening` | Indicador apresentado antes da captura |
| `transcribing` | Evento após validação/admissão do áudio no servidor |
| `thinking` | Pedido em processamento ou atividade do servidor |
| `using_tool` | Entrada observada na execução de ferramenta permitida |
| `speaking` | Reprodução de áudio validado no cliente |
| `error` | Falha de servidor, protocolo, áudio ou dispositivo |
| `offline` | Falha de transporte de rede |

Síntese em andamento não significa speaking. Falta de áudio gera aviso fixo
`audio_unavailable`; `needs_approval` gera `approval_required` e não concede autorização.
Resultados failed e falhas de limpeza são error. Display não recebe respostas,
argumentos, IDs de sessão ou exceções. Esses dispositivos continuam simulados.

### Lembretes falados

Com alguém por perto, o robô fala sozinho os lembretes que vencem. Com o rosto do dono
cadastrado, "perto" quer dizer que a câmera viu o dono sozinho nos últimos 2 min
([presença pela câmera](presenca-camera.md)); com a captura desligada pelo gesto, nenhum
lembrete é falado. Sem cadastro, quer dizer que um pedido por voz foi respondido ou que a tela
foi tocada nos últimos 10 min. Enquanto isso,
a cada ~10 s, a verificação de saúde também busca lembretes em
`POST /api/v1/notifications/voice/claim`, mostra **Falando...** no peito, toca o áudio gerado
pelo Piper no gateway e confirma com `channel: "voice"`. O lembrete fica gravado na conversa
de voz, que o robô passa a usar: responder "feito" ou "me lembra de novo em uma hora" logo
depois tem contexto.

- Só lembretes marcados pelo dono vão para a voz. Resultados de trabalhos e avisos vão
  sempre pelo WhatsApp.
- Durante a fala, a escuta continua lendo o microfone, mas a wake word não abre pedido.
  Depois, o que o microfone ouviu (inclusive a própria voz do robô) é descartado.
- Painel de aprovação na tela, ninguém perto, gateway sem voz ou síntese com falha: o
  lembrete vai pelo WhatsApp. Lembrete buscado e não confirmado em 2 min vai também.
- Ainda não há reconhecimento da voz do dono: sem a câmera de presença, qualquer pessoa que
  fale com o robô ou toque na tela conta como presente, e o lembrete pode ser ouvido por quem
  estiver perto.

## Stream e cancelamento

`POST /api/v1/voice/stream` usa os mesmos headers/WAV/limites da [rota JSON](voice.md).
Retorna `application/x-ndjson` com protocol_version1 e eventos progress (somente estado),
result (resposta de voz final) ou error (status_code/ErrorResponse seguro). Antes do
primeiro progresso, erros mantêm o HTTP correspondente; depois dos headers200, usam
evento terminal error. Buffer de progresso limitado pode descartar estados intermediários;
resultado/erro final é mantido. O cliente limita frames/bytes/prazo e exige terminal único.
Stream truncado, duplicado ou áudio inválido não provocam reprodução. Não há retry automático.

### Resposta frase a frase

Com o cabeçalho `X-Neoson-Speech: stream` (o Robot sempre manda), o gateway fala
enquanto o modelo escreve: cada frase sintetizada vira um evento `speech`
(`index` crescente, `audio_base64` WAV 16 kHz) antes do `result`, que chega com
`audio_status: "streamed"` e sem áudio. O Robot toca cada frase assim que chega,
na ordem, mostrando `Falando`; o servidor segue sintetizando as próximas enquanto
isso. O tempo de reprodução não conta no prazo do cliente, que vale só para a
espera pelo servidor. Sem o cabeçalho, ou com gateway antigo, o áudio vem inteiro
no `result`, como antes. Frases muito curtas ("Claro!") se juntam à seguinte;
frase longa sem ponto é cortada na vírgula. O total falado segue os limites de
caracteres e de duração da voz; falha de síntese no meio para a fala e mantém o
texto (`synthesis_failed`/`synthesis_timeout`, aviso de sem áudio no Robot).

Uma interação por instância do controlador. Cancelamento fecha stream e para dispositivos;
o servidor cancela o trabalho associado e libera a admissão. Callback de cancelamento é
observado entre etapas/eventos; leitura bloqueante pode aguardar timeout de transporte
(35 segundos na CLI). Ctrl+C também cancela. Drivers reais devem limitar captura/
reprodução, observar cancelamento e implementar stop idempotente. Não estão incluídos.
Execução interrompida pode ter efeito incerto; não repetir automaticamente.

## Pedido que exige aprovação

Quando a fala leva a uma ação sensível (`calendar_create`, `email_draft`), o gateway
suspende a execução e o Robot mostra `approval_required`. O NeoSon fala que precisa da
aprovação e manda conferir na tela, sem dizer o nome da ferramenta. O status, o terminal
e o arquivo de estado continuam sem argumentos e sem o `run_id`.

### Aprovar na tela touch

Com o rosto (`neoson_robot.touch_voice`), logo depois desse turno a tela mostra um painel
por cima do rosto com o que o NeoSon quer fazer, em português ("Posso excluir este
compromisso?"), o destino, o horário em que o pedido vence e o conteúdo, como no WhatsApp.
Só o id interno do compromisso ou do e-mail fica de fora. Ferramenta ou argumento que a
tela não conhece aparece com o nome e todos os valores. Embaixo ficam **Negar** (esquerda) e
**Aprovar** (direita). O painel só mostra ações do pedido que acabou de ser falado
(`GET /api/v1/runs/{run_id}/actions`, filtrado no servidor); ações de outros pedidos
ficam para o canal autenticado.

- **Aprovar** decide e executa a chamada salva uma única vez; **Negar** não executa nada.
  A tela mostra por 5 s o que a ferramenta respondeu, inclusive uma recusa ("Esse horário
  já passou"), ou "Pronto, feito." quando ela não diz nada. Se o mesmo pedido tiver outra
  ação pendente, ela aparece em seguida.
- Depois da última ação, o NeoSon faz o que faltava do pedido ("marca o dentista e me diz se
  chove"): a tela avisa que está vendo isso e mostra a resposta por 15 s, sem falar. Se
  faltar outra ação sensível, ela aparece para aprovar.
- Toques no primeiro segundo do painel não decidem nada, para evitar aprovação acidental.
  Durante o envio, novos toques são ignorados.
- Enquanto o painel aparece, nenhum toque vira gesto: não grava nova fala, não abre a
  câmera e não fecha o rosto pelo toque longo.
- A tela só aprova o que mostra inteiro. Os botões só aparecem e só respondem quando o
  texto, como o Tk o desenhou, termina acima deles; senão a tela avisa por 10 s que o
  pedido não cabe e ele fica para o painel web. Caracteres de controle, de formatação e
  separadores Unicode aparecem escapados (`\u2028`, `\u202e`...), e só a quebra de
  linha comum quebra a linha.
- Com o painel na tela o robô não escuta. Sem resposta em 2 min, ele sai e a escuta
  volta; o pedido continua no painel web, em **Autorizações**, até vencer.
- Pedidos vencidos somem. Ações já aprovadas e ainda não executadas ficam para o canal
  autenticado.

O painel usa a mesma API e o mesmo token (`NEOSON_API_TOKEN`) que o Robot já usa para a
voz, então não há permissão nova no servidor. Quem tocar na tela pode aprovar, e quem
estiver perto vê os argumentos: deixe o Robot onde só você tem acesso. Os toques com
posição chegam pela sessão gráfica (Tk); a validação na tela real ainda está pendente.

### Canal autenticado

Fora da tela, a decisão acontece pelo canal autenticado do
[runbook de aprovações](action-approvals.md):

1. `GET /api/v1/actions` lista as ações abertas do proprietário, as mais recentes
   primeiro, com ferramenta, argumentos completos e destino.
2. `POST /api/v1/actions/{id}/decision` com `{"approve": true}` ou `false`.
3. `POST /api/v1/actions/{id}/resume` executa a chamada salva uma única vez.

A próxima fala continua a mesma sessão pelo arquivo de estado local. Fechar o stream
durante o processamento cancela a execução no servidor: ela é gravada como falha, com o
uso já medido, e nenhuma ação pendente é criada.

Para montar essa jornada em desenvolvimento, o gateway precisa do motor com OpenAI e
das ferramentas de escrita com `NEOSON_PERSONAL_WRITE_PROVIDER=fake`. A voz fake hoje
exige `NEOSON_LLM_PROVIDER=echo`, que não cria ações. Por isso a jornada completa é
validada pelo teste isolado abaixo, não pela composição do servidor.

## Validação

`uv run --no-sync python -m pytest -q tests/test_voice_approval_journey.py` executa a
jornada voz → análise delegada → aprovação → efeito no sandbox → nova fala na mesma
sessão, com Robot, cliente HTTP, gateway, motor, SQLite e sandbox reais, e fala,
dispositivos e modelo simulados. Também cobre negação sem efeito e cancelamento pelo
stream durante a análise delegada. O caso da tela touch percorre a mesma jornada até o
painel: fala, painel com os argumentos, Aprovar com um único efeito, toque repetido sem
segundo efeito e recusa com token errado.

`uv run --no-sync python -m pytest -q tests/test_robot_voice.py` cobre ativação, estados,
privacidade, cancelamento, desconexão, parsing limitado, limpeza, estado atômico e
reinício, com cliente/gateway/loop reais e dispositivos/provedores fake. Transporte de
teste é no processo. Não comprova reconhecimento, fala, rede da Pi ou hardware reais.
Consulte o [inventário](../raspberry-pi-os.md); drivers, volume, GPIO e validação física
continuam separados. Não há alteração de hardware necessária para a simulação.

## Dispositivos reais (PipeWire)

Na Pi, o Robot pode usar o microfone e a saída de som padrão do PipeWire, pelos comandos
`pw-record` e `pw-play` que já vêm com o sistema (sem dependência Python nova):

```bash
uv run --no-sync python -m neoson_robot.voice_main --device pipewire
uv run --no-sync python -m neoson_robot.voice_main --device pipewire --activate --seconds 5
```

`--simulate` e `--device pipewire` são exclusivos, e um dos dois é obrigatório. Sem
`--activate`, nada é capturado. A captura grava por `--seconds` (até 15 s; o servidor
aceita até `NEOSON_VOICE_MAX_SECONDS`) em PCM16 mono de 16 kHz, num WAV temporário
privado que é apagado depois do envio. A captura termina com SIGINT; se o processo não
sair, é forçado. A reprodução usa outro arquivo temporário e para no cancelamento ou se
passar do tempo esperado. Mensagens de erro são fixas e o terminal mostra só estado e
aviso. Como a captura é real, use o gateway com voz real (`NEOSON_VOICE_PROVIDER=openai`). A
rota real recusa captura simulada; a rota simulada aceita captura real, mas só responde
silêncio, sem reconhecer a fala.

O dispositivo usado é o padrão do PipeWire; confira com `wpctl status` se é o microfone
USB do inventário. Este comando não detecta fala: a ativação é o `--activate`. No robô
instalado, o `neoson-robot-touch` acorda com a wake word ou com o toque (seção "Rosto com
wake word" acima).

## Validação física

Desde a implantação na Raspberry Pi 5, a jornada roda com o hardware real:

- captura e reprodução pelo PipeWire com o microfone e a saída USB do
  [inventário](../raspberry-pi-os.md);
- rosto na tela touch de 7" e estado no [LCD do peito](display-do-peito.md);
- transcrição pela OpenAI (ou Whisper local, opcional) e fala local com o Piper ([voz](voice.md));
- agenda e e-mail reais pelo [outlook-mcp](outlook-mcp.md), com cada escrita aprovada na tela
  ou no WhatsApp.

Os serviços e a atualização da Pi estão em [serviços contínuos](servicos-continuos.md).
Continua pendente reconhecer a voz do dono: hoje qualquer voz perto do robô usa as
ferramentas pessoais (ver acima).
