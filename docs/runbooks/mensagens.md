# WhatsApp local com Baileys

A ponte em `integrations/whatsapp/` vincula a conta dedicada do NeoSon como um
dispositivo do WhatsApp. É um processo Node separado na Raspberry Pi; usa a API
autenticada existente em loopback, sem alterar o banco principal.
Baileys é **não oficial**: mudanças do WhatsApp podem quebrar a conexão, exigir
novo pareamento ou restringir a conta. Use uma conta dedicada.

## Comportamento

- Texto privado de **um proprietário** configurado com DDI, diferente da conta do
  NeoSon. Identidades por telefone/LID são verificadas pelos metadados do Baileys.
  Número escrito na mensagem não concede acesso.
- Sessão persistida por proprietário. Grupos, status, histórico importado e
  mensagens próprias são ignorados.
- Ações sensíveis mostram ferramenta, argumentos e validade. Com uma única ação,
  basta uma resposta digitada curta logo após a prévia: `sim`, `ok`, `aprovar`… ou
  `não`, `negar`, `cancelar`…; qualquer outra mensagem cancela o atalho. Com várias
  ações, a prévia vem numerada e a resposta diz os números: `sim 1 e 3`, `não 2`; um
  `sim` sozinho não aprova nenhuma. Um `ok` escrito antes de a prévia chegar não decide
  nada: a ponte pede a resposta de novo. Um `ok` que cita outra mensagem também não
  aprova: vai ao modelo como uma mensagem comum. Se a prévia não saiu ou a ponte reiniciou, o
  atalho cai e o pedido precisa ser refeito. Só ações apresentadas pela ponte são aceitas; o
  gateway revalida cada uma e garante uso único. Respondida a última, o NeoSon faz na mesma
  mensagem o que faltou do pedido ("anota X e me diz Y"); se faltar outra ação, manda a
  prévia dela. Uma recusa encerra o pedido, a não ser que outra ação da prévia tenha sido
  aprovada.
- Reentregas são deduplicadas em SQLite. Se o processo cair durante chamada ou
  envio, o resultado fica **incerto**, sem repetição automática. Confira o efeito
  na interface autenticada antes de fazer outro pedido.
- Pedidos ainda não iniciados e respostas calculadas ainda não enviadas aguardam
  conexão. Um envio já tentado e incerto não é repetido automaticamente. Pode
  haver mensagem sem resposta; não há garantia de entrega exatamente uma vez.

Áudios são aceitos (veja abaixo). Fotos, GIFs e figurinhas seguem o guia de
[mídia](media-stickers.md); PDFs e textos, o de [documentos](documentos.md). A voz do
Robot independe deste canal.

## Responder citando uma mensagem

Ao responder citando uma mensagem, o texto citado (até 4.000 caracteres) vai ao modelo
junto com a pergunta, marcado como dado e não como instrução. Ele vale só para aquele
pedido e não é gravado como fala do dono.

- Foto, figurinha, GIF ou documento citado entra como anexo: "coloca escrito tchau"
  citando uma figurinha funciona. Se o arquivo não puder mais ser baixado, a pergunta
  segue sem ele, com o aviso.
- Citação que não está na conversa recente conta como conteúdo de fora: gravar memória,
  notas ou tarefas naquele pedido pede o `sim` do dono.
- Ficam de fora: citação em nota de voz; o arquivo citado quando a resposta já traz o seu
  próprio; o conteúdo de um áudio citado que o próprio dono mandou.

## Mensagem encaminhada

O texto é de outra pessoa: vai ao modelo marcado como dado e vale como conteúdo de fora,
naquele pedido e nos seguintes. Gravar memória, notas ou tarefas a partir dele pede o `sim`
do dono. Arquivo encaminhado sem legenda segue como qualquer arquivo do dono. Um "sim" encaminhado
não aprova ação pendente. Áudio encaminhado é transcrito e segue como texto encaminhado,
por isso a resposta volta escrita.

## Indicação de atividade

Enquanto uma mensagem está sendo processada, a ponte mostra `digitando...`
(`composing`) para texto ou `gravando áudio...` (`recording`) para áudio depois
de 750 ms. Respostas mais rápidas não mostram a indicação. Antes de enviar a
resposta, ou em falha/desconexão, a ponte envia `paused`; a presença é apenas
best-effort e não entra no histórico.

## Mensagens proativas

O NeoSon também pode começar a conversa. A cada 30 s a ponte busca no gateway as
notificações vencidas (`POST /api/v1/notifications/claim`), guarda cada uma pronta para
envio e confirma com `POST /api/v1/notifications/{id}/ack`. O ack grava o texto como
mensagem do NeoSon na conversa do WhatsApp, para que uma resposta como "feito!" chegue ao
modelo com contexto.

- Nada é enviado duas vezes: a mesma notificação devolvida de novo (ack perdido, reinício)
  reaproveita o registro da ponte. Um envio interrompido fica incerto e não se repete.
- Uma notificação cancela o atalho de `sim`/`não` de uma prévia anterior: um "ok" ao
  lembrete nunca aprova uma ação. Peça de novo o que ficou sem resposta.
- Lembretes marcados pelo dono saem no horário pedido. As demais notificações esperam o
  fim do horário de silêncio (`NEOSON_NOTIFY_QUIET_START`/`NEOSON_NOTIFY_QUIET_END`, padrão
  22:00–07:00) e, passado o limite diário (`NEOSON_NOTIFY_DAILY_LIMIT`, padrão 10), vão
  para o dia seguinte. Exceção: os lembretes do jogo são descartados em vez de adiados.
  O fechamento semanal do jogo (domingo, `NEOSON_GAME_CLOSE_AT`) segue a regra comum.
- Gateway fora do ar: a busca falha, a ponte registra `notification_poll_failed` e tenta
  de novo no ciclo seguinte.
- As últimas notificações, com o estado de cada uma, aparecem na aba Tarefas do
  [painel web](painel.md).
- Com alguém perto do robô, os lembretes são falados por ele primeiro e só vêm pelo
  WhatsApp se ninguém ouvir ([lembretes falados](robot-voice.md#lembretes-falados)).
- Avisos que o NeoSon gera sozinho, como o lembrete antes de um compromisso, um conflito na
  agenda ou um serviço caído, estão em [sinais](sinais.md).

## Áudios

O áudio do proprietário é convertido para WAV pela ponte, transcrito pelo gateway e
tratado como texto na mesma conversa e memória. O modelo é avisado, naquele turno,
de que a mensagem veio de um áudio e de que a resposta volta em voz. Um áudio de
entrada recebe resposta em voz; uma mensagem digitada também, quando o dono pede um
áudio e o modelo usa `voice_reply` (oferecida só no WhatsApp e com a voz habilitada).
Respostas longas, prévias de aprovação e falhas seguem em texto.

- Limites: 3 minutos e 5 MiB. Acima disso: `Mande áudios de até 3 minutos.`
- Áudio perdido após reinício, ilegível ou silencioso:
  `Não consegui ouvir esse áudio. Pode mandar de novo?`
- Localização, contato, enquete, vídeo redondo e arquivos de outros tipos (Word, planilha,
  zip…) recebem um aviso de que o NeoSon ainda não abre esse tipo de mensagem. Um arquivo
  que não pôde ser baixado recebe um pedido para mandar de novo; acima de 20 MB ou
  corrompido, a resposta diz isso. Reações, edições e
  mensagens apagadas seguem ignoradas.
- Exige a voz habilitada no gateway (`NEOSON_VOICE_PROVIDER` diferente de
  `disabled`); sem ela as rotas de voz não existem e o áudio fica sem resposta.
- Aprovação só digitada: falar "sim" diante de uma prévia não aprova.
- Requisito na Pi: `ffmpeg` com libopus. Confira com
  `ffmpeg -hide_banner -encoders | grep libopus` e instale com
  `sudo apt install ffmpeg` apenas se faltar.
- O áudio fica só em memória. Exceção: durante o envio da resposta em voz, o
  Baileys grava o upload **cifrado** no diretório temporário do sistema e o apaga
  depois; uma queda pode deixá-lo até o reinício. Ver o
  [ADR-010](../decisions/ADR-010-Voice.md).

## Instalação

Requisitos: Node **24 ou superior**, npm e gateway funcionando em loopback.
Não precisa de Chromium ou Selenium. Este procedimento não reinicia os serviços
Python. Confira se os arquivos de destino já existem antes de copiá-los; guarde
uma cópia privada antes de substituir configurações ou unidades.

```bash
cd "$HOME/neoson/integrations/whatsapp"
npm ci --ignore-scripts --no-audit --no-fund
npm test
install -d -m 700 "$HOME/.config/neoson" "$HOME/.local/share/neoson/whatsapp"
# Somente se o arquivo de destino ainda não existir:
install -m 600 whatsapp.env.example "$HOME/.config/neoson/whatsapp.env"
```

Edite o arquivo em um editor local, sem colocar segredos em comandos/histórico:

| Variável | Valor |
|---|---|
| `NEOSON_GATEWAY_URL` | `http://127.0.0.1:8000` ou outro loopback numérico |
| `NEOSON_API_TOKEN` | Token do proprietário HTTP do gateway; nunca compartilhar |
| `NEOSON_WHATSAPP_OWNER` | Seu número pessoal com DDI, somente dígitos; `+` inicial opcional |
| `NEOSON_WHATSAPP_STATE_DIR` | Caminho absoluto do diretório privado criado acima |

Use atribuições literais, sem `export`, comandos ou expansão de variáveis.
A ponte recusa gateway externo, redirecionamentos HTTP e início sem proprietário.
Não precisa da chave da OpenAI. O token do gateway dá autoridade de proprietário:
trate esse arquivo como segredo.

O estado guarda chaves de dispositivo, sessões, mensagens e propostas privadas.
Diretório `0700`, arquivos `0600`, `UMask=0077`. Não copiar para vault, Git ou backups
compartilhados. Para backup privado, pare somente a ponte e copie o diretório
inteiro. Uma trava SQLite impede duas instâncias; o sistema a libera após queda.

## Pareamento

A conta dedicada precisa estar ativa no WhatsApp de um celular. Abra essa conta no
celular ao menos a cada 14 dias: depois disso o WhatsApp desconecta os aparelhos
vinculados e a ponte cai com o motivo 401. Pare a unidade, se já existir, antes de
parear para não abrir duas instâncias.

```bash
cd "$HOME/neoson/integrations/whatsapp"
node --env-file="$HOME/.config/neoson/whatsapp.env" src/main.mjs --pair
```

No WhatsApp **da conta do NeoSon**, abra *Dispositivos conectados → Conectar
dispositivo* e leia o QR no terminal privado. Não compartilhe QR ou capturas.
`--pair` exige terminal interativo e não responde a mensagens. Ao aparecer
`paired_stop_before_starting_service`, pressione Ctrl+C antes de iniciar a unidade.
As chaves persistidas permitem reconectar sem novo QR a cada boot.

## Serviço

A unidade assume checkout em `~/neoson` e `node` no PATH padrão do systemd. Se o
Node foi instalado no diretório do usuário, ajuste `ExecStart` para o caminho
absoluto daquele executável. Confira que o diretório de unidades já existe.

```bash
install -d -m 700 "$HOME/.config/systemd/user"
# Somente se não houver uma unidade existente:
install -m 644 neoson-whatsapp.service "$HOME/.config/systemd/user/neoson-whatsapp.service"
systemctl --user daemon-reload
systemctl --user enable --now neoson-whatsapp
systemctl --user is-active neoson-whatsapp
```

Nenhum gateway, worker, rosto ou voz é reiniciado. Para iniciar no boot sem login,
confira linger conforme os [serviços contínuos](servicos-continuos.md). Baileys
reconecta com espera crescente após perda de rede. Logout, substituição da conexão,
incompatibilidade e bloqueio exigem intervenção: saída 78 impede reinício em laço.
Mensagens do dono que chegaram com a ponte desligada são respondidas ao reconectar
se tiverem até 10 minutos; as mais antigas são ignoradas. O modo `--pair` não
responde, e o que chega durante ele se perde.

Envie uma mensagem **do número pessoal configurado** para o NeoSon. Confira
resposta, contexto, rejeição de outro contato, reinício e aprovação de uma ação de
teste. Os testes offline não comprovam pareamento ou entrega real pelo WhatsApp.

```bash
journalctl --user -u neoson-whatsapp -n 20 --no-pager
systemctl --user stop neoson-whatsapp
```

Os logs próprios contêm apenas eventos operacionais, sem texto, telefone, QR ou
credenciais. `disconnected` traz `reason`, o código devolvido pelo WhatsApp: 401
aparelho desconectado, 403 conta bloqueada, 440 sessão aberta em outro lugar, 411
incompatibilidade; com outros códigos ou sem código, a ponte tenta reconectar sozinha.
`request_uncertain` exige conferir o resultado antes de repetir. Se a falha ou o reinício
veio antes da resposta, a ponte avisa isso ao dono uma vez e não refaz o pedido; um envio
já tentado não se repete.
`pairing_required` ou `manual_repair_required` exige parar a unidade e revisar os
dispositivos vinculados antes de parear. Se as credenciais foram revogadas, guarde
uma cópia privada e mova apenas `auth.sqlite` e seus arquivos auxiliares WAL/SHM
para fora do diretório, com a ponte parada, antes de pedir novo QR. Preserve
`bridge.sqlite`: ele mantém deduplicação e vínculo de sessões. Para desativar, use `disable --now`
somente nessa unidade; os dados e os demais serviços ficam preservados.

## Referências

- [Baileys](https://github.com/WhiskeySockets/Baileys).
- [API oficial da Meta](https://developers.facebook.com/documentation/business-messaging/whatsapp/get-started),
  alternativa com cadastro, webhook e regras próprias.
