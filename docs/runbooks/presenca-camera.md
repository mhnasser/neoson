# Presença pela câmera

Com o rosto do dono cadastrado, o robô olha pela câmera a cada ~10 s para saber se ele está
sozinho na frente da tela. Só então fala um lembrete; senão, o lembrete vai pelo WhatsApp.
Decisão na [ADR-024](../decisions/ADR-024-Reconhecimento-de-Pessoas.md) (seção "Rosto").

Sem cadastro, nada muda: a câmera não é usada e vale a regra antiga dos
[lembretes falados](robot-voice.md#lembretes-falados).

## Como decide

- Cada foto passa por dois modelos locais do OpenCV: YuNet encontra os rostos e SFace gera um
  embedding de cada um, comparado ao do cadastro (semelhança de cosseno).
- **Dono sozinho** (um rosto, acima do limiar): conta como presente por 2 min.
- **Nenhum rosto** (olhou para o lado, abaixou a cabeça): mantém o que era, até os 2 min.
- **Outra pessoa, ou o dono com mais alguém:** deixa de contar na hora. O lembrete não é
  falado na frente de outras pessoas.
- **Câmera ocupada** (foto pedida pela conversa, imagem ao vivo na tela): pula a foto.
- A captura **pausa durante o turno de voz** e enquanto um lembrete é falado, então não
  disputa a CPU com a fala. Uma foto que já começou termina em menos de 1 s, antes da
  transcrição.

## Privacidade

- A foto sai do `rpicam-still` pelo stdout, fica só na memória do robô e é descartada logo
  depois do reconhecimento. Nada vai ao modelo de linguagem, ao banco, ao disco ou à rede.
- Do cadastro fica só o embedding (128 números), o modelo e o limiar, em
  `~/neoson-presence/owner.json`, com permissão `0600`. O arquivo fica fora do Git, do vault,
  do banco e dos backups. Se perder, basta cadastrar de novo.
- **Indicador:** enquanto a captura está ligada, um ponto vermelho aparece no canto superior
  direito do rosto.
- **Desligar:** um toque nesse canto desliga a captura (o ponto fica cinza e riscado); outro
  toque liga de novo. A escolha sobrevive a reinícios (arquivo `~/neoson-presence/off`).
  Desligada, nenhum lembrete é falado: todos vão pelo WhatsApp. Tocar na tela ou falar com o
  robô não substitui a câmera enquanto há cadastro.
- **Falha:** se o cadastro existe mas não carrega (modelo ausente, arquivo corrompido,
  OpenCV quebrado), o robô avisa no log e também não fala lembretes. A voz continua normal.

## Instalar os modelos

Os modelos são do [OpenCV Zoo](https://github.com/opencv/opencv_zoo) (YuNet sob MIT, SFace sob
Apache 2.0). Na Pi:

```bash
mkdir -p ~/neoson-presence && cd ~/neoson-presence
curl -fLO https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx
curl -fLO https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx
sha256sum *.onnx
```

| Arquivo | SHA-256 |
|---|---|
| `face_detection_yunet_2023mar.onnx` | `8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4` |
| `face_recognition_sface_2021dec.onnx` | `0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79` |

O OpenCV (`opencv-python-headless`) é dependência só do pacote do robô.

## Cadastrar, conferir e apagar

No checkout da Pi, com o robô rodando ou não (as fotos esperam a câmera livre):

```bash
.venv/bin/python -m neoson_robot.presence enroll   # fique sozinho de frente por ~10 s
.venv/bin/python -m neoson_robot.presence check    # rostos na foto e semelhança com o dono
.venv/bin/python -m neoson_robot.presence forget   # apaga o cadastro
systemctl --user restart neoson-robot-touch         # o robô lê o cadastro ao iniciar
```

- `enroll` tira até 15 fotos e usa a média das 5 primeiras com exatamente um rosto.
- `check` mostra a semelhança de cada rosto com o cadastro e o limiar. Nenhuma imagem é
  mostrada nem gravada.
- **Limiar:** o padrão é 0,363, o valor sugerido pelo OpenCV para o SFace. Se `check` mostrar
  o dono perto do limiar, ou outra pessoa acima dele, cadastre de novo com
  `enroll --threshold 0.45` (mais alto = mais difícil passar por dono).
- Modelos em outra pasta: `--dir` nos comandos e `--presence-dir` no robô.

## Custo

Medido na Pi 5 com a câmera IMX219: cada ciclo leva ~0,75 s de parede, quase todo esperando a
câmera, e ~0,18 s de CPU (captura 0,12 s; detecção e embedding 0,05 s, numa thread). A cada
10 s, isso dá menos de 0,5 % da CPU da Pi. O processo do robô usa cerca de 160 MB a mais com
os modelos carregados.

## Limites

- Só o rosto do dono é cadastrado. Família e visitas contam como "outra pessoa".
- O rosto ainda não reforça o nível dono da voz: isso depende do reconhecimento da voz do
  dono, que ainda não existe.
- Uma foto do dono mostrada à câmera passaria por ele. O efeito é só ouvir um lembrete; a
  escrita externa continua pedindo aprovação.
- Com o ambiente escuro ou o rosto de perfil, o detector não acha o rosto; vale a janela de
  2 min e, depois, o WhatsApp.
