# Processamento de documentos num nó remoto (desligado)

> **Sem nó desde 2026-12-16.** O notebook que fazia este papel saiu do projeto. A Pi processa
> PDFs e imagens sozinha, com `neoson-docs process` (serviço `documents`, prioridade baixa e
> um núcleo para o OCR), e a API abaixo fica desligada (`NEOSON_COMPUTE_ENABLED=false`). Este
> roteiro fica para um nó futuro ([ADR-022](../decisions/ADR-022-Pi-Core-Compute-Node.md)).

O gateway oferece uma API opcional para um nó buscar PDFs e imagens já ingeridos
na fila de extração. A reserva é compartilhada com `neoson-docs process`: somente
um trabalho de extração fica em execução, local ou remoto. Não há uma segunda fila.
Documentos pendentes continuam pendentes quando nenhum nó busca trabalhos.

Esta API não participa da conversa por voz. Não altera STT, síntese ou reprodução,
não espera o nó e não executa OCR no gateway. Operações de arquivo/banco
rodam em threads; não há middleware adicional no caminho da voz. Isso não comprova
latência no equipamento real: antes de habilitar a integração, comparar a conversa
com documentos em processamento conforme [ADR-022](../decisions/ADR-022-Pi-Core-Compute-Node.md).

## Configuração

`NEOSON_COMPUTE_ENABLED=false` é o padrão; as rotas não existem nesse modo.
Para preparar uma instalação autorizada, configurar `NEOSON_COMPUTE_ENABLED=true`
e `NEOSON_COMPUTE_API_TOKEN` com segredo próprio, diferente de `NEOSON_API_TOKEN`.
Guardar somente em ambiente privado. O token do nó não autoriza mensagens,
aprovações ou consultas pessoais; o token do proprietário não autentica esta API.
Restringir o acesso à rede autorizada e proteger o transporte (rede confiável,
túnel SSH ou TLS). Não enviar tokens em URLs, logs ou comandos publicados.

A migração 24 acrescenta recibos à fila existente. Antes de atualizar a instalação
real, parar escritores e criar/verificar backup conforme o
[runbook de backup](backup-restauracao.md). Este documento não executa implantação.

## Contrato v1

Todas as rotas exigem `Authorization: Bearer` com o token do nó e usam `no-store`
nas respostas com dados. Corpos JSON são lidos com limite antes de decodificar;
argumentos extras são recusados. IDs de trabalho são hashes, nunca caminhos.

| Operação | Requisição | Resposta |
|---|---|---|
| `POST /api/v1/compute/claim` | `{"capabilities":["pdf","image"]}` | Trabalho reservado ou 204 sem trabalho |
| `POST /api/v1/compute/jobs/{job_id}/input` | `lease_id`, `source_sha256` | Bytes limitados da fonte reservada |
| `POST /api/v1/compute/jobs/{job_id}/complete` | Identidade da reserva e `pages` ou `error` | 204 aceito; duplicata idêntica também retorna 204 |

O trabalho informa `protocol_version`, `job_id`, `lease_id`, `source_sha256`,
`expires_at`, `kind`, `size_bytes` e limites numéricos de páginas, caracteres,
pixels e prazos. Não contém comandos de OCR, caminhos, credenciais de provedores
ou nomes originais. O nó decide somente entre implementações locais conhecidas
para `pdf` e `image`; capacidades de STT não são aceitas neste incremento.

Cada página contém `page` sequencial desde 1, `route` (`text`, `empty`, `ocr`),
`text`, `confidence` opcional de 0 a 100 e `warning` opcional
`no_embedded_image`. A soma dos textos respeita o limite configurado no servidor;
metadados desconhecidos e texto acima desse limite são recusados. O resultado é
dado externo e segue a renderização protegida das notas de documentos.

Falhas usam códigos fixos do contrato, sem traceback ou texto do documento.
`timeout` permite nova tentativa após 60 s, até três reservas; outras falhas são
terminais e podem ser reagendadas pelo comando local de retry. A reserva dura o
prazo de extração mais 30 s. Após expirar, o segredo muda; o anterior não pode ler
a fonte nem concluir outra tentativa. Só hashes dos segredos são persistidos.

Token/hash errado, fonte alterada/indisponível/esquecida ou reserva antiga retorna
409, sem efeitos. Resultado inválido retorna 422; corpo grande, 413; autenticação
ausente/incorreta, 401. A confirmação repetida tem recibo durável; conteúdo diferente
para a mesma conclusão é recusado. Esquecer a fonte também invalida o recibo.

## Worker do nó

`neoson-compute` roda no nó e só inicia requisições: reserva um trabalho, baixa
os bytes, confere tamanho e SHA-256, extrai com o mesmo parser local de
`neoson-docs process` e devolve as páginas ou o código de falha. Não abre porta, não
acessa o SQLite da Pi e não participa da voz.

Preparar o ambiente do nó com o extra de documentos e o Tesseract em português
(o worker recusa iniciar sem eles, para um nó incompleto não falhar trabalhos):

```bash
uv sync --locked --no-dev --inexact --all-packages --extra documents
sudo apt install tesseract-ocr tesseract-ocr-por
```

O gateway da Pi escuta em loopback. Levar a porta até o nó por um túnel SSH
iniciado no nó, por exemplo `ssh -N -L 8001:127.0.0.1:8000 neoson-pi.local`
numa unidade de usuário própria. No ambiente privado do nó:

```bash
NEOSON_COMPUTE_GATEWAY_URL=http://127.0.0.1:8001
NEOSON_COMPUTE_API_TOKEN=<mesmo segredo configurado no gateway>
NEOSON_WORKER_POLL_SECONDS=10
```

A URL precisa ser HTTPS ou HTTP em loopback (túnel), sem credenciais. O intervalo
mínimo entre consultas sem trabalho é 5 s, porque cada reserva escreve no banco da
Pi; com o gateway inacessível ou respondendo erro, a espera é seis vezes maior. Token
recusado (401) encerra o worker em vez de insistir. Limites enviados pela Pi só podem
apertar os do nó. Bytes que não conferem são abandonados sem resultado; a
reserva expira e o trabalho volta à fila.

Testar uma vez com `uv run --no-sync python -m neoson_worker.compute_main --once`.
Para serviço contínuo, `python infra/install.py --checkout <checkout> --environment
<ambiente> --services compute --no-sync` cria `neoson-compute.service` (reinicia em
falha); iniciá-lo explicitamente depois de preencher o ambiente.

## Reversão e validação

Desativar `NEOSON_COMPUTE_ENABLED` remove a API; o processamento local pode retomar
após expirar a reserva remota. Não reiniciar ou reenviar a conversa por esse motivo.
Parar `neoson-compute` no nó tem o mesmo efeito: trabalhos pendentes continuam
pendentes e nenhuma tentativa é consumida enquanto ele está parado.
Manter o código compatível com a migração aplicada; restauração de banco exige
procedimento de manutenção e backup compatível.

Testes sintéticos cobrem reservas concorrentes, expiração, autenticação, limites,
idempotência, fonte esquecida e uma consulta de voz concluída enquanto a fila está
parada artificialmente. O worker é testado contra o gateway real em memória: extração
completa, códigos de falha, esquecimento durante o trabalho, bytes adulterados,
limites, URL insegura, token recusado e espera sem trabalho. Instalação no nó,
túnel real, medições de voz e observação de uma semana permanecem etapas operacionais
posteriores.
