# Visão sob demanda pela câmera

O NeoSon pode responder a pedidos como “Olhe pela câmera e diga o que há ao redor”. A ferramenta captura **uma foto atual** pela câmera conectada à Pi, pede uma descrição ao modelo e devolve o texto na conversa. Não grava a foto no disco nem a coloca no histórico; a foto é enviada à OpenAI para análise. Não há vídeo contínuo ou identificação de pessoas.

## Ativar na Pi

1. Confirme que a câmera aparece em `rpicam-hello --list-cameras` para o mesmo usuário do gateway. A ferramenta usa `rpicam-still` com saída JPEG em memória.
2. No ambiente privado do gateway, configure `NEOSON_CAMERA_LOOK_ENABLED=true`. `OPENAI_API_KEY` e um modelo com visão em `NEOSON_LLM_MODEL` são necessários; `NEOSON_CAMERA_LOOK_MODEL` pode selecionar outro modelo com visão.
3. Reinicie apenas o gateway. Faça um pedido explícito para olhar pela câmera e confira a descrição falada. Se a câmera estiver ocupada pela prévia na tela, feche a prévia e tente novamente.

O recurso vem desligado. Como o reconhecimento seguro do dono pela voz ainda está em desenvolvimento, ative somente quando o acesso físico ao microfone e os canais autenticados estiverem sob controle. Para desligar, defina `NEOSON_CAMERA_LOOK_ENABLED=false` e reinicie o gateway.

Cada captura tem prazo de 8 segundos e limite de 1 MB. Erro de captura ou análise gera resposta de indisponibilidade; o NeoSon não deve afirmar que viu a cena nesse caso. As chamadas de visão têm custo de tokens separado das estimativas atuais do Agent Loop; consulte o uso do provedor.
