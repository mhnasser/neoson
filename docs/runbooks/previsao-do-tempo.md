# Hora e previsão do tempo

## Hora

Cada pedido leva ao modelo uma nota curta com a hora local (`NEOSON_TIMEZONE`,
padrão `America/Sao_Paulo`). A nota vai logo antes da mensagem atual e não é
gravada no histórico; o início do prompt continua igual entre pedidos, o que
preserva o cache de entrada do provedor.

## Previsão do tempo

A ferramenta de leitura `weather_forecast` consulta o
[Open-Meteo](https://open-meteo.com/) (sem chave, uso não comercial) e devolve o
tempo agora e a previsão diária de até 7 dias: condição, mínima, máxima e chance
de chuva. O lugar é fixo: o modelo não escolhe coordenadas e nenhum texto da
conversa vai para o serviço. A resposta fica 10 minutos em memória.

Configure no env local do gateway, nunca em arquivo versionado:

```dotenv
NEOSON_WEATHER_LATITUDE=-10.00
NEOSON_WEATHER_LONGITUDE=-30.00
NEOSON_WEATHER_PLACE=Cidade Fictícia
```

Os valores acima são fictícios. Duas casas decimais (cerca de 1 km) bastam para a
previsão e evitam enviar o endereço exato. Com só uma das coordenadas o gateway
não sobe. Reinicie o gateway depois de mudar.

Falha de rede ou do serviço vira erro seguro da ferramenta; a conversa continua.
Para desligar, apague as duas coordenadas e reinicie.
