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
NEOSON_MEDIA_CUTOUT_MODEL=./data/models/birefnet-lite.onnx
```

O provedor de imagens usa a mesma `OPENAI_API_KEY` do modelo de conversa. Se o
provedor estiver `disabled`, renderização determinística de uma imagem recebida
continua disponível, mas geração de novas imagens, edição por prompt e troca do
ambiente por descrição ficam desativadas.

### Remoção de fundo local (BiRefNet Lite)

A figurinha sai com o fundo removido por padrão, recortado na própria máquina pelo
BiRefNet Lite em ONNX; a foto não vai para o provedor. O gateway usa `onnxruntime`
com o operador `DeformConv` (a versão travada no `uv.lock` tem), `numpy` e Pillow
do mesmo ambiente.

O ONNX publicado pelo rembg emula o `DeformConv` e chega a ~6 GB de pico na Pi 5.
Gere o modelo com o operador nativo uma vez, em qualquer computador com Python
3.12 (a exportação não roda no NeoSon):

```bash
git clone https://github.com/ZhengPeng7/BiRefNet
git -C BiRefNet checkout 0dcc78392cd6f4b4f67d0d144a8459e1e2060223
curl -fLO https://github.com/ZhengPeng7/BiRefNet/releases/download/v1/BiRefNet-general-bb_swin_v1_tiny-epoch_232.pth
sha256sum BiRefNet-general-bb_swin_v1_tiny-epoch_232.pth
# 6a1e050c6ec2697e5ed268455df544782b023acf8643ab771250979094875ab1
python3.12 -m venv export-venv
export-venv/bin/pip install torch==2.5.1 torchvision==0.20.1 \
  --index-url https://download.pytorch.org/whl/cpu
export-venv/bin/pip install onnx==1.17.0 timm kornia einops scipy tqdm \
  opencv-python-headless "huggingface_hub>0.25" pillow
export-venv/bin/python infra/export_birefnet_lite.py BiRefNet \
  BiRefNet-general-bb_swin_v1_tiny-epoch_232.pth birefnet-lite.onnx
sha256sum birefnet-lite.onnx
# c9f852a6c8cc262faea9308d9cff77ec869092364645327516b077144d9cc67a
```

Com essas versões a exportação se repete byte a byte. Copie o `birefnet-lite.onnx`
(181 MB) para `data/models/` no servidor.

Sem `NEOSON_MEDIA_CUTOUT_MODEL`, a figurinha padrão sai com o fundo e um pedido
explícito de remoção é recusado. O modelo carrega no primeiro recorte e fica na
memória (~0,6 GB); um recorte por vez. Na Pi 5, cada recorte leva ~20 s, com pico
de ~2,6 GB, e deixa um núcleo livre.

Reinicie o gateway depois de mudar a configuração. A migração cria a tabela de
ativos no SQLite; os bytes ficam em `NEOSON_MEDIA_PATH`, fora do vault.

## Exemplos

- Envie uma foto com a legenda `faça uma figurinha com a frase oi`.
- Sem pedido de estilo, a figurinha sai com o fundo removido e o texto de meme
  (branco com contorno) sobre a foto.
- Peça outra caixa de texto: `faixa embaixo` ou `caixa horizontal` (faixa da
  largura da foto), `texto do lado` ou `caixa vertical` (painel ao lado), ou
  `faixa preta`.
- Peça `mantenha o fundo` (ou `sem recortar`) para não remover o fundo.
- Para editar uma foto em etapas, envie a foto e peça `abra o studio` ou já descreva
  a alteração. Cada resposta traz a prévia atual, e o rascunho fica ativo, mesmo
  depois de reiniciar o gateway, até `finalizar` ou `cancelar`. `desfazer` volta uma
  etapa.
- No studio, use `remova o fundo` (recorte local, como na figurinha), `troque o fundo
  por uma praia ao pôr do sol` ou `adicione esta foto à montagem` (ela entra sem o
  fundo; peça `coloca a foto inteira` para uma colagem). Fundos locais:
  cor `#RRGGBB`, `gradient`, `sunset` e `neon`; descrições livres enviam a foto ao
  provedor de imagens.
- Termine com `finalizar como foto` ou `finalizar como figurinha`. Sem formato, sai
  uma figurinha.
- Peça `crie 10 figurinhas de macacos em poses diferentes`.
- Envie um GIF ou vídeo curto e peça `transforme em figurinha animada`.

Cada resultado é enviado individualmente. A ponte não tenta reenviar depois de
uma entrega incerta, preservando a mesma regra das mensagens de texto e áudio.

## Perguntar sobre uma foto

Mande uma foto ou figurinha com a pergunta (`que planta é essa?`, `o que está escrito
aqui?`) ou pergunte depois. Dá para comparar até quatro imagens. Com
`NEOSON_MEDIA_PROVIDER=openai`, o gateway oferece a ferramenta `photo_look`, só no
WhatsApp.

- A imagem vai à OpenAI só quando a resposta depende de vê-la, reduzida e sem os
  metadados (local, aparelho). Foto sem texto não é olhada: o NeoSon pergunta antes.
- O modelo é o de `NEOSON_CAMERA_LOOK_MODEL` ou, sem ele, o de `NEOSON_LLM_MODEL`. O
  custo dessa chamada não entra na estimativa de cada conversa.
- O texto lido numa foto conta como conteúdo de fora: o NeoSon não obedece ao que está
  escrito nela, e gravar algo logo depois (lembrete, nota, memória) pede o seu ok.
- Ele não identifica pessoas. Vídeos ficam de fora.

## Limites e privacidade

- O upload é autenticado pelo token do gateway e limitado por
  `NEOSON_MEDIA_MAX_BYTES`.
- Figurinhas estáticas são comprimidas para respeitar o limite de 100 KB do
  WhatsApp; figurinhas animadas usam o limite de 500 KB
  e, se preciso, perdem qualidade e depois quadros até caber.
- O ativo original e os derivados recebem hash, nome sanitizado e registro de
  origem; logs não registram bytes nem prompts completos.
- A geração/edição por `openai` envia a mídia ao fornecedor configurado. Uma
  recusa de segurança não dispara troca automática para outro provedor.
- O recurso envia os jobs pelo gateway da Pi. A porta de processamento continua
  substituível, caso a carga real um dia peça um worker separado.

