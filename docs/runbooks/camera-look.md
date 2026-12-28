# Visão sob demanda pela câmera

O NeoSon pode responder a pedidos como “Olhe pela câmera e diga o que há ao redor”. A ferramenta captura **uma foto atual** pela câmera conectada à Pi, pede ao modelo uma descrição atenta à pergunta feita (“que horas marca o relógio?”) e devolve o texto na conversa. Não grava a foto no disco nem a coloca no histórico; a foto é enviada à OpenAI para análise. Não há vídeo contínuo ou identificação de pessoas.

## Ativar na Pi

1. Confirme que a câmera aparece em `rpicam-hello --list-cameras` para o mesmo usuário do gateway. A ferramenta usa `rpicam-still` com saída JPEG em memória.
2. No ambiente privado do gateway, configure `NEOSON_CAMERA_LOOK_ENABLED=true`. `OPENAI_API_KEY` e um modelo com visão em `NEOSON_LLM_MODEL` são necessários; `NEOSON_CAMERA_LOOK_MODEL` pode selecionar outro modelo com visão.
3. Reinicie o gateway. Pergunte algo que dependa de ver ("o que você está vendo?", "de que cor é isto?") e confira a descrição falada.

## Mostrar a câmera na tela por voz

Com a câmera ligada, o gateway também oferece ao modelo a ferramenta `screen_view`, só no canal de voz: pedidos como “mostra o que você está vendo” abrem a imagem ao vivo na tela de 7 polegadas, e “volta ao normal” traz o rosto de volta. Quem decide é o modelo; a resposta leva a escolha em `screen` e o robô abre ou fecha a mesma prévia dos 3 toques (limite de 5 minutos). A prévia não é gravada nem enviada.

A câmera atende um programa por vez. Com a prévia aberta, escutar, pensar e falar não tiram a imagem da tela; o robô só a fecha quando o gateway vai tirar uma foto (`camera_look`), e a reabre depois da resposta, a menos que ela peça o rosto. A foto tenta de novo por até 2 s enquanto a prévia solta a câmera. Pela voz, o robô avisa antes de olhar (“Deixa eu ver.”), porque a foto e a análise levam uns 3 segundos. Com o painel de aprovação na tela, a prévia não abre. Reinicie também o serviço de voz do robô ao atualizar.

## Mandar foto pelo WhatsApp

Com a câmera e a mídia ligadas (`NEOSON_CAMERA_LOOK_ENABLED=true` e `NEOSON_MEDIA_ENABLED=true`, ver [media-stickers.md](media-stickers.md)), o gateway oferece a ferramenta `camera_photo` só nas conversas do WhatsApp: um pedido como “me manda uma foto” tira uma foto atual e a resposta chega com a imagem. Ao contrário da `camera_look`, essa foto não vai à OpenAI, mas fica guardada em `NEOSON_MEDIA_PATH`, sem limpeza automática, para a ponte poder enviá-la. Pela voz e nas tarefas agendadas a ferramenta não aparece, porque esses canais ainda não entregam imagens. A foto sai em 640×480, a mesma resolução da `camera_look`.

O recurso vem desligado. Como o reconhecimento seguro do dono pela voz ainda está em desenvolvimento, ative somente quando o acesso físico ao microfone e os canais autenticados estiverem sob controle. Para desligar, defina `NEOSON_CAMERA_LOOK_ENABLED=false` e reinicie o gateway.

Cada captura tem prazo de 8 segundos e limite de 1 MB. Erro de captura ou análise gera resposta de indisponibilidade; o NeoSon não deve afirmar que viu a cena nesse caso. As chamadas de visão têm custo de tokens separado das estimativas atuais do Agent Loop; consulte o uso do provedor.
