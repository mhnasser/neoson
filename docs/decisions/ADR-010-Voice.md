# ADR-010 — Portas de fala e transporte de áudio limitado

- **Status:** accepted
- **Data:** 2026-10-22
- **Referências:** especificação §12.1/D13; ADR-003, ADR-004, ADR-005 e ADR-006.

## Contexto e alternativas

A Raspberry precisa ativar captura de forma explícita, enviar áudio ao servidor e
receber feedback. Acoplar microfone, codec ou fornecedor ao motor impediria testes sem
hardware. Streaming contínuo acrescentaria captura, buffers e cancelamento antes de
existirem contratos de consentimento e limites. Um formato comprimido arbitrário também
exigiria um decodificador e limites próprios de expansão.

## Decisão

O primeiro transporte é `POST /api/v1/voice`, autenticado pelo bearer existente, com
WAV PCM16 mono de 16 kHz e `X-Neoson-Activation: explicit`. A rota é desativada por
padrão. Esse header declara a ativação no cliente; não comprova fisicamente um botão.
Captura/display pertencem ao Robot, em outro incremento. O serviço não abre microfone.

As portas `Transcriber`/`Synthesizer` e o pipeline ficam no motor e só dependem da
biblioteca padrão. Adaptadores ficam em `providers`; transporte e composição ficam no
gateway; resposta versionada em `neoson-contracts`. A Raspberry continua sem importar
o servidor. Não se escolhe fornecedor de STT/TTS neste incremento.

Antes de carregar o corpo, há admissão limitada por processo e rejeição sem fila quando
ocupado. O stream limita bytes mesmo sem Content-Length; formato/chunks, duração e
frames são conferidos. O WAV é reconstruído sem metadados auxiliares antes do STT.
Um prazo total inclui upload, STT, motor e TTS, com cancelamento propagado. Adaptadores
futuros também devem respeitar limites de rede/alocação/custo antes de produzir saídas.

Transcrição é entrada de usuário, com identidade atribuída pelo gateway, e não é
autoridade para aprovar ferramentas. Segue pelo mesmo motor, sessão e Policy Engine.
Não há retries automáticos ou concessão por reconhecer “sim”. O resultado do motor é
preservado se TTS falhar/exceder prazo: HTTP 200 com texto/IDs e `audio_status` explícito,
sem nova chamada ao motor. Se o prazo falhar durante o motor, o resultado pode ser
incerto; clientes não devem repetir automaticamente o POST.

Áudio fica na memória da requisição e não é salvo em arquivo, SQLite, evento ou vault.
O texto transcrito segue a política normal de histórico privado de conversas; não vai
para logs ou projeções de métricas. Respostas de áudio usam `Cache-Control: no-store`.

## Simulação e limites

`voice_provider=disabled` não monta a rota. `fake` retorna texto constante e silêncio,
com `simulated: true`; não é reconhecimento ou síntese real. A composição só permite
fake com `llm_provider=echo`, fora de produção, evitando ações reais decorrentes de
uma transcrição inventada. Testes podem injetar portas determinísticas no pipeline.

Limites padrão: 1 MiB, 15 segundos de áudio, 30 segundos de requisição e uma requisição
em andamento. Tetos configuráveis: 2 MiB/30 segundos de áudio/120 segundos totais/quatro
requisições por processo; texto STT/TTS limitado a 8000 caracteres. Não há alteração
de orçamento/permissões do motor nem migração de banco.

Procedimento em [voz](../runbooks/voice.md). Reconhecimento real, captura física e
feedback no display exigem validação própria e não são comprovados pelo modo fake.

## Feedback observável no Robot

O endpoint adicional `/api/v1/voice/stream` entrega eventos NDJSON versionados em
`events/v1/robot`, sem alterar a resposta JSON anterior. Progresso contém somente
estados, com buffer limitado. Callback por requisição informa using_tool apenas ao
executar ferramenta; não existe um observador global compartilhado entre sessões.
TTS é processamento; speaking é reservado à reprodução no cliente.

O Robot valida frames/áudio antes de reproduzir, exige ativação e indicador, encerra
dispositivos/stream em falhas e nunca faz retry automático. Continuidade entre reinícios
salva apenas sessão e vínculo ao gateway; não retoma captura/reprodução. Dispositivos
fake e CLI explícita permitem verificar o fluxo sem drivers. Procedimento em
[Robot de voz](../runbooks/robot-voice.md).

## Atualização — 2026-10-22: adaptador OpenAI

Primeiro adaptador real das portas, `providers/openai_speech.py`, escolhido só com
`NEOSON_VOICE_PROVIDER=openai`. Ele usa a chave já configurada para o modelo e transcreve
o WAV recebido com o idioma informado. A síntese pede PCM cru de 24 kHz e o converte
para WAV PCM16 mono de 16 kHz, o formato do pipeline e do Robot. A fala de cada resposta
é limitada a um número de caracteres, cortada no último fim de frase; o áudio
sintetizado tem limite próprio de duração (até 30 s), separado do limite de entrada.
Erros do fornecedor carregam só o tipo, e áudio e texto não vão para logs. A conversão
é linear e sem filtro: suficiente para fala, não para música. O áudio de cada pedido
passa pelo fornecedor; usar o modo é decisão de quem opera a instalação.

## Atualização — 2026-11-19: toque, reconexão e recibos

O rosto Tk aceita callbacks opcionais de ação/estado, mantendo seu funcionamento
standalone. O cliente contínuo só captura por toque quando livre e conectado;
reconexão repete apenas health, com espera crescente limitada a 30 s. Gestos da
câmera cancelam a ativação de fala pendente. A interface mostra estados fixos e
nunca reenvia um turno após falha.

O cliente envia UUID e horário Unix por pedido. Por opt-in, o gateway exige ambos
e consome um recibo SQLite atômico antes do processamento; repetição retorna 409,
sem cache de resposta. Recibos sem conteúdo persistem entre processos/reinícios,
expiram após a janela original e têm teto de volume. A exigência vem desligada
para compatibilidade. Detalhes e reversão no [runbook](../runbooks/voice.md).

## Atualização — 2026-11-19: TTS local, efeitos e telemetria

A escolha de TTS passa a ser independente de STT, preservando o padrão anterior.
Piper roda em subprocesso local com texto por stdin e PCM limitado por stdout,
prazo e encerramento em cancelamento, sem nova dependência do workspace. A taxa
vem do JSON do modelo; a saída comum permanece WAV PCM16 mono/16 kHz.

O efeito é um wrapper da porta Synthesizer, sem alterar o texto da conversa.
O timbre escolhido combina tom mais agudo com duração compensada no backend,
modulação de 35 Hz e filtro pente suave; vem desativado por padrão. Modelos e
instalação Piper existentes são reutilizados por configuração.

Métricas por execução persistida são registradas em transação com evento outbox:
fornecedores, duração STT, caracteres TTS e estimativa com preços opcionais. Sem
preço ou medição completa, custo desconhecido. A exportação no vault é agregada,
sem áudio/texto; chamadas anteriores à criação de execução não são contabilizadas
por esse registro e o painel não substitui a fatura de fornecedores.

## Atualização — 2026-11-25: transcrição local e avaliação de voz

A escolha de STT passa a ser independente da rota, como a de TTS, preservando o
padrão anterior. O adaptador `whisper` roda faster-whisper num subprocesso vivo de
outro Python, no mesmo molde do Piper: WAV pelo stdin, texto e CPU pelo stdout,
prazo e cancelamento encerrando o processo. Não entra como extra do workspace:
ctranslate2/onnxruntime pesariam o lock e o CI, e um processo separado é o que
permite interromper a CPU no prazo e devolver a memória do modelo. Uma reserva
opcional usa a OpenAI quando o Whisper falha antes do prazo; o custo continua
registrado pelo fornecedor configurado.

Antes de escolher o fornecedor, mede-se com a voz do usuário: o comando
`neoson-voice-eval` roda o corpus gravado contra cada candidato (WER, CER,
latência, RTF, CPU) e gera amostras cegas de síntese para notas de 1 a 5. Os
relatórios guardam só agregados e números por clipe; áudio, texto esperado e
transcrições não saem da pasta do corpus.

## Atualização — 2026-12-08: mensagens de voz em canais de texto (WhatsApp)

O WhatsApp usa rotas e um modo de pipeline próprios (`POST /api/v1/voice/notes` e
`POST /api/v1/voice/transcriptions`), e não `/api/v1/voice`: o Robot tem limites
curtos (15–30 s), um prompt voltado a emoji/rosto e encerramento de conversa, e um
único slot compartilhado, que um áudio longo do WhatsApp bloquearia. As rotas novas
têm limites, prazo (120 s) e slot próprios, mas reutilizam os mesmos adaptadores de
STT/TTS e a mesma contabilização. Exigem `X-Neoson-Activation: explicit` e
`audio/wav`; não há proteção de replay.

Limites: até 180 s ou 5 MiB no WhatsApp; WAV de até 44 + 180×32000 bytes. A fala é
produzida depois da resposta, frase a frase, respeitando o limite por chamada dos
adaptadores; acima de 1500 caracteres falados, a resposta segue só em texto.

O gateway nunca decodifica áudio comprimido: a ponte converte com ffmpeg restrito
a entrada por pipe e a demuxers de áudio.

A aprovação continua só digitada. Uma palavra de confirmação falada diante de uma
prévia recebe `Para responder à ação, digite *sim* ou *não*.` e a prévia permanece.
Isso estende a regra de que não há concessão por reconhecer "sim".

Privacidade: o áudio fica só em memória (Maps da ponte, requisição do gateway); a
caixa de entrada guarda texto e a transcrição entra no histórico como texto comum.
Exceção explícita: o Baileys grava o upload **cifrado** no diretório temporário do
sistema durante o envio e o apaga depois (o `upload()` recebe um caminho de
arquivo). É o mesmo texto cifrado enviado aos servidores do WhatsApp, e a chave da
mídia fica em memória; uma queda pode deixar o arquivo até o reinício. A ponte só
envia voz com duração conhecida, para o Baileys nunca gravar áudio em claro para
medi-la.

Uso e custo: execuções de nota de voz registram segundos de STT e caracteres de TTS
por execução, como o Robot. Chamadas só de transcrição (usadas enquanto há prévia
pendente) não têm execução e não aparecem no painel por execução.
