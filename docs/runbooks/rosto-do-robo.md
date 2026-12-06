# Rosto do robô na tela de 7"

O `neoson-face` ocupa a tela touch de 7" com o rosto do robô: olhos, boca e detalhes em
neon azul, no tom da luz de fundo do LCD do peito, sobre fundo preto, sem barra de tarefas
nem cursor. Cada forma tem três camadas (brilho escuro, borda na cor base e miolo mais
claro). Olhos e boca têm sempre o mesmo número de pontos, então uma expressão se transforma
na outra em meio segundo.

| Expressão | Quando | Aparência |
|---|---|---|
| neutro | repouso (30 min acordado) | olhos redondos; olha para os lados e pisca |
| dormindo | repouso (30 min dormindo) | olhos fechados em arco, boquinha e "Z"s subindo |
| escutando | ouvindo o pedido | olhos atentos e ondas de som dos lados |
| carregando | transcrevendo, pensando, usando ferramenta | olhos se recolhem; anel de pontos girando |
| falando | respondendo | olhos sorrindo ("^ ^") e barras de som na boca |
| triste | erro (some sozinho) | pálpebras caídas para fora e lágrimas |
| sonolento | sem servidor | olhos pesados e um "z" |
| carinho | esfregar a tela | corações rosa batendo e balançando |
| feliz, rindo, piscadela, empolgado, surpreso, confuso, pensando, bravo | emoji da resposta (4 s) | arcos com bochechas, "> <", piscadela, estrelas, olhos grandes com boca em "o", espirais, olho desconfiado com pontinhos, olhos vermelhos |

Gestos na tela, que não se confundem: um toque é curto (menos de 0,6 s) e com o dedo
parado; dedo que se move é carinho e nunca conta como toque nem como segurar.

- **esfregar** (cerca de meia largura de tela de caminho do dedo, com ou sem ir e voltar):
  carinho, que continua enquanto o dedo se move e acaba 2,5 s depois;
- **toque isolado**: nada;
- **3 toques rápidos** (até 0,5 s entre eles): mostra a imagem ao vivo da câmera em tela
  cheia, por cima do rosto. Esfregar no meio da sequência a cancela;
- **2 toques rápidos**, com a câmera aberta: fecha a câmera e volta ao rosto;
- **segurar 3 s com o dedo parado** no rosto, ou **Esc**: fecha o rosto e devolve a área de
  trabalho (para, por exemplo, reiniciar a Pi pelo menu). O atalho "Rosto do NeoSon" no menu
  reabre o rosto. Esfregar por mais de 3 s não fecha; com a câmera aberta, segurar não fecha
  nada.

A posição do dedo vem do próprio touchscreen (`ABS_X`/`ABS_Y`, escalados pela largura do eixo
lida do dispositivo). Em `--windowed`, arrastar o mouse com o botão apertado também faz carinho.

### Câmera

A imagem da câmera é o `rpicam-hello -t 0 --fullscreen`, aberto e fechado pelo rosto. Como a
janela da câmera fica na frente, os toques são lidos direto do touchscreen (`/dev/input/eventN`,
o primeiro dispositivo com `BTN_TOUCH` em `capabilities/key`), sem tomá-lo da sessão gráfica: o
usuário precisa estar no grupo `input`. Sem touchscreen encontrado (ou com `--windowed`), os
toques vêm do Tk e os gestos da câmera ficam desligados, para nunca deixar a câmera aberta sem
jeito de voltar. Por segurança, a câmera também volta sozinha ao rosto depois de 5 minutos
(`CAMERA_MAX`) ou se o `rpicam-hello` parar (por exemplo, sem câmera conectada). Fechar o rosto
(Esc, toque longo ou `systemctl --user stop`) fecha a câmera junto.

O programa é o módulo `neoson_robot.face`, só com a biblioteca padrão (Tk para desenhar). A
lógica (formas, linha do tempo e cena em pixels) é testada sem tela; o desenho é escalado e
centralizado para qualquer resolução a partir de um projeto de 800x480.

## Executar

Na sessão gráfica da Pi (terminal da própria tela):

```bash
uv run --package neoson-robot neoson-face
```

Sem instalar nada, copiando só o módulo, e abrindo pela sessão SSH na tela da Pi:

```bash
ssh neoson-pi.local 'mkdir -p ~/neoson-face'
scp apps/robot/src/neoson_robot/face.py neoson-pi.local:neoson-face/
ssh neoson-pi.local 'systemd-run --user --unit=neoson-face -E DISPLAY=:0 \
  -E WAYLAND_DISPLAY=wayland-0 /usr/bin/python3 -I "$HOME/neoson-face/face.py"'
ssh neoson-pi.local 'systemctl --user stop neoson-face'   # fechar
```

A sessão gráfica da Pi é Wayland (labwc); o Tk abre pelo Xwayland em `DISPLAY=:0`, que o
labwc inicia sob demanda.

| Opção | Efeito |
|---|---|
| `--expression NOME` | repete só essa expressão (a cada 6 s); nomes na tabela acima |
| `--fps N` | quadros por segundo (padrão 30, de 5 a 60) |
| `--color #rrggbb` | cor base do rosto (padrão `#0a50ff`, azul saturado no tom do LCD 1602) |
| `--seconds S` | fecha depois de S segundos (padrão 0: não fecha) |
| `--windowed` | janela de 800x480 em vez de tela cheia, para testar num computador |

Saída 0 ao fechar; 1 sem tela gráfica (sem `DISPLAY`); 2 para opção inválida.

Na Pi 5, a 30 quadros por segundo, o rosto usou cerca de 2% de um núcleo e 25 MB de memória.

## Iniciar junto com a Pi

O rosto precisa da sessão gráfica, então quem o inicia é a própria sessão, pelo início
automático do XDG (`lxsession-xdg-autostart`, chamado pelo labwc), através de um serviço do
usuário. Assim ele só abre quando a tela já existe, reinicia se falhar e pode ser controlado
com `systemctl --user`.

`~/.config/systemd/user/neoson-face.service`:

```ini
[Unit]
Description=NeoSon: rosto do robô na tela de 7 polegadas
# Iniciado pela sessão gráfica (~/.config/autostart/neoson-face.desktop).
# No máximo 5 partidas em 2 min; depois desiste, em vez de ficar em laço.
StartLimitIntervalSec=120
StartLimitBurst=5

[Service]
Environment=DISPLAY=:0 WAYLAND_DISPLAY=wayland-0
ExecStart=/usr/bin/python3 -I %h/neoson-face/face.py
# Toque longo ou Esc encerram com 0: fica fechado. Falhas reiniciam após 5 s.
Restart=on-failure
RestartSec=5
```

`~/.config/autostart/neoson-face.desktop` (abre ao entrar na sessão):

```ini
[Desktop Entry]
Type=Application
Name=NeoSon: rosto
Comment=Abre o rosto do robô em tela cheia ao entrar na sessão gráfica
Exec=systemctl --user start neoson-face
NoDisplay=true
```

`~/.local/share/applications/neoson-face.desktop` (atalho "Rosto do NeoSon" no menu, para
reabrir pelo toque depois de fechar):

```ini
[Desktop Entry]
Type=Application
Name=Rosto do NeoSon
Comment=Mostra o rosto do robô em tela cheia (toque longo de 3 s fecha)
Exec=systemctl --user start neoson-face
Icon=face-smile
Categories=Utility;
```

Confira com `desktop-file-validate` e `systemd-analyze --user verify`, depois
`systemctl --user daemon-reload`. O serviço não tem `[Install]`: não é habilitado, quem o
inicia é a sessão. Para desligar o início automático, apague o arquivo de
`~/.config/autostart`; para fechar agora, `systemctl --user stop neoson-face`.

No boot, o rosto abre logo depois do labwc e é ele quem faz o Xwayland iniciar; o primeiro
pedido de tela cheia pode chegar antes de o gerenciador de janelas estar pronto e se perder
(a janela aparecia pequena, com barra de título). Por isso a janela já nasce do tamanho da
tela e, no primeiro minuto, o rosto confere algumas vezes (`FULLSCREEN_CHECKS`) se está mesmo
em tela cheia e refaz o pedido se não estiver. A lista de conferências é finita: com duas
telas ligadas, a área total nunca bate com uma janela em tela cheia, e o pedido não pode se
repetir para sempre.

## Conferir sem olhar a tela

Com o rosto aberto, uma captura da tela mostra o que está sendo exibido:

```bash
ssh neoson-pi.local 'WAYLAND_DISPLAY=wayland-0 grim /tmp/rosto.png'
scp neoson-pi.local:/tmp/rosto.png .
```

## Ajustes

As expressões ficam em `EXPRESSIONS`: dois olhos e a boca (`Mark`, contorno fechado com `N`
pontos, feito por `oval`, `stroke` sobre um `arc`, `star` ou `heart`) e detalhes soltos
(lágrimas, "Z"s, bochechas), que trocam no meio da transição. `lid`/`tilt` do `oval` fazem
as pálpebras. A ordem e a duração do repouso ficam em `PROGRAM`. A espessura das camadas fica
em `LAYERS`; as cores saem de uma cor base por `palette` (brilho externo a 28% da cor, borda
na cor e miolo 30% mais perto do branco); corações e bochechas usam `PINK` e bravo `RED`.
Uma expressão nova precisa de uma entrada em `EXPRESSIONS` e, se tiver movimento próprio,
de um caso em `behave`.
