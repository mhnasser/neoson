# ADR-022 — Núcleo na Raspberry Pi e notebook de processamento

- **Status:** accepted
- **Data:** 2026-11-28
- **Aceite:** 2026-12-03, condicionado a preservar a latência da conversa por voz.
- **Referências:** [ADR-002](ADR-002-Persistencia.md),
  [ADR-004](ADR-004-Packaging.md), [ADR-021](ADR-021-Multimodal-Ingestion.md).

## Contexto e proposta

Gateway, motor, banco e voz já foram implantados na Pi. O notebook está preparado
para processamento pesado; ainda não existe worker remoto. Esta proposta define
a F8 e não altera serviços, dados ou rede. WhatsApp será uma interface local na
Pi, por navegador ou app, conforme o [planejamento](../runbooks/mensagens.md).

```mermaid
flowchart LR
    R[Robot e interface local] --> G[Gateway autenticado na Pi]
    G --> E[Motor e Piper na Pi]
    E <--> DB[(SQLite único na Pi)]
    DB <--> W[Outbox e fila na Pi]
    N[Notebook: STT e extração pesada] -->|busca trabalhos| G
    G -->|bytes e lease| N
    N -->|resultado com hash e reserva| G
    W --> V[Vault e backups verificados na Pi]
    PC[PC: cópia quando disponível] -->|busca via SSH| V
```

## Responsabilidades e falhas

- A Pi mantém o banco canônico, autenticação, autorizações, filas, memória e
  síntese local. O worker da outbox deve operar nela; isso exige implantação
  separada. O notebook não monta nem abre o SQLite pela rede.
- O notebook busca jobs por API autenticada na Pi, sem abrir porta de
  processamento nele. Recebe bytes limitados e parâmetros tipados, sem comandos
  de shell, tokens de fornecedores ou caminhos arbitrários. STT local, PDF/OCR
  e modelos locais são capacidades selecionadas explicitamente.
- Claims usam lease, token de reserva e hash da fonte. Resultados atrasados,
  alterados ou de documento esquecido são recusados; uma reserva expirada pode
  ser recuperada. Queda do notebook mantém trabalhos pendentes e não consome
  tentativas de execução enquanto ele está indisponível.
- A voz mantém os provedores configurados. Troca ou fallback para nuvem exige
  configuração explícita; documentos não passam ao multimodal automaticamente.
  O núcleo deve continuar respondendo com o notebook desligado.

## Condição de latência da voz

O processamento remoto começa pelos trabalhos em segundo plano. Captura,
transcrição, geração e reprodução da conversa mantêm o caminho atual; uma fala
não espera documentos, OCR, exportações ou disponibilidade do notebook. A fila
fica desligada por padrão e não altera os provedores de voz selecionados.

Não promover STT remoto para a conversa antes de comparar a latência com a base
atual, na mesma rede e com as mesmas frases. Medir fim da fala até primeiro áudio
e resposta completa, incluindo p50/p95, falhas, notebook indisponível e documentos
em processamento. A promoção exige evidência de ausência de regressão além da
variação da medição. Disputas por CPU, disco e banco também entram nessa validação;
não executar extração pesada no laço HTTP nem manter transações durante chamadas
de rede. Se a voz piorar, desativar a integração e manter o caminho anterior.

O aceite do desenho não comprova esse desempenho: a implantação depende das
medições no equipamento real e da janela de manutenção com backup verificado.

## Dados, riscos e reversão

O banco já está na Pi: o banco antigo do PC não deve originar outro servidor.
Antes de atualizar esquema ou serviços, parar escritores e criar backup
verificado. O vault e backups são produzidos na Pi; o PC busca cópias por SSH
para os destinos locais configurados. Se estiver desligado, a exportação espera;
os arquivos devem ser preparados em destino temporário e conferidos antes de
substituir a cópia anterior. Credenciais não entram nesses arquivos.

Disco único, falta de espaço, rede instável e segredos na Pi permanecem riscos.
Medir capacidade e fila, manter backup fora do disco de origem e restringir os
serviços à rede autorizada. Segredos ficam em ambiente protegido/keyring.
Reversão desliga o processamento remoto e retoma o worker local após expirar as
reservas antigas; mudanças de esquema exigem código e backup compatíveis.

## Implementação e validação futura

Dividir em quatro entregas: API da fila e contratos; worker do notebook;
exportação/backup pela rede; implantação e observação de uma semana. O desenho
foi aprovado com a condição de latência acima; implementar os incrementos nessa ordem.

Validar queda e retorno do notebook, lease expirado e resultado duplicado,
fonte esquecida, rede indisponível, limite de recursos e restauração de backup
em destino descartável. O aceite operacional exige uma semana sem intervenção
manual no núcleo, com filas/erros registrados e recuperação de serviços. Essa
validação ainda não foi executada.

## Emenda (2026-12-16): Pi sem notebook

O notebook deixou a instalação. A Pi processa PDFs e imagens com o worker local
`neoson-docs process` (serviço `documents`, com prioridade baixa e um núcleo para o
OCR, para não disputar CPU com a voz), gera o backup diário e o PC copia dela. A API
de processamento fica desligada (`NEOSON_COMPUTE_ENABLED=false`); o desenho acima
continua válido para um nó futuro.
