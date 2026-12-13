# Mídia e figurinhas pelo WhatsApp

O NeoSon pode receber imagens pelo WhatsApp, transformar uma imagem em figurinha,
criar lotes de figurinhas e devolver os resultados como mensagens individuais.
GIFs e vídeos curtos podem ser convertidos em WebP animado quando o executável
`ffmpeg` estiver instalado no processo que executa o gateway.

## Configuração

Ative explicitamente o recurso no `neoson.env` privado:

```dotenv
NEOSON_MEDIA_ENABLED=true
NEOSON_MEDIA_PATH=./data/media
NEOSON_MEDIA_MAX_BYTES=20000000
NEOSON_MEDIA_PROVIDER=openai
NEOSON_MEDIA_MODEL=gpt-image-2.5-sunburst
NEOSON_MEDIA_TIMEOUT_SECONDS=180
```

O provedor de imagens usa a mesma `OPENAI_API_KEY` do modelo de conversa. Se o
provedor estiver `disabled`, renderização determinística de uma imagem recebida
continua disponível, mas geração de novas imagens e remoção de fundo ficam
desativadas.

Reinicie o gateway depois de mudar a configuração. A migração cria a tabela de
ativos no SQLite; os bytes ficam em `NEOSON_MEDIA_PATH`, fora do vault.

## Exemplos

- Envie uma foto com a legenda `faça uma figurinha com a frase oi`.
- Peça o estilo do texto: `texto em cima e embaixo`, `texto do lado`,
  `estilo meme` ou `faixa preta`. Sem pedido, foto em pé recebe o texto ao lado
  e as demais uma faixa da largura da foto.
- Envie uma foto e peça `remova o fundo e faça uma figurinha`.
- Peça `crie 10 figurinhas de macacos em poses diferentes`.
- Envie um GIF ou vídeo curto e peça `transforme em figurinha animada`.

Cada resultado é enviado individualmente. A ponte não tenta reenviar depois de
uma entrega incerta, preservando a mesma regra das mensagens de texto e áudio.

## Limites e privacidade

- O upload é autenticado pelo token do gateway e limitado por
  `NEOSON_MEDIA_MAX_BYTES`.
- Figurinhas estáticas são comprimidas para respeitar o limite de 100 KB do
  WhatsApp; figurinhas animadas usam o limite de 500 KB.
- O ativo original e os derivados recebem hash, nome sanitizado e registro de
  origem; logs não registram bytes nem prompts completos.
- A geração/edição por `openai` envia a mídia ao fornecedor configurado. Uma
  recusa de segurança não dispara troca automática para outro provedor.
- O recurso ainda envia os jobs pelo gateway. A separação para o worker remoto
  do notebook será feita quando a carga real exigir; a porta de processamento
  continua substituível.

