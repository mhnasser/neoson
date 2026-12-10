# ADR-024 — Reconhecimento do dono, da família e privilégios

- **Status:** accepted
- **Data:** 2026-12-10
- **Aceite:** 2026-12-10, pelo dono, com a tabela de níveis desta decisão.
- **Referências:** [ADR-003](ADR-003-Seguranca-Tools.md), [ADR-012](ADR-012-Personal-Writes.md),
  [ADR-022](ADR-022-Pi-Core-Compute-Node.md), [ADR-023](ADR-023-Companion.md).

## Contexto

A rota de voz trata qualquer pessoa como o dono: quem fala perto do robô usa a agenda, o e-mail,
a memória e o histórico dele. A ADR-023 previu dois níveis, dono e convidado, e deixou para esta
decisão as regras do reconhecimento.

Ao detalhar, o dono pediu mais: reconhecer também outras pessoas da casa (a esposa, por exemplo).
Elas conversam com a memória e o histórico, e o NeoSon sabe que não é o dono quem fala. Visitas
continuam sem nada pessoal.

Restrições que continuam valendo:

- reconhecer dá acesso, nunca aprovação (ADR-003, ADR-012, ADR-023);
- a voz não pode piorar (ADR-022);
- biometria não sai da Pi.

## Decisão

### Três níveis

Cada pessoa cadastrada tem um nome e um nível. Há um único dono.

| | Dono | Família (cadastrada) | Visita (voz não reconhecida) |
|---|---|---|---|
| Conversa, hora, previsão do tempo, encerrar | sim | sim | sim |
| Memória, perfil e histórico | sim | sim, só leitura, sabendo quem fala | não |
| Guardar fatos | sim | sim, como fatos da própria pessoa | não |
| Ler a agenda | sim | sim | não |
| E-mail | sim | não | não |
| Câmera sob demanda | sim | sim | não |
| Pedir escrita externa (agenda, rascunho) ou página web | sim, com aprovação | só pedir; quem aprova é o dono | não |
| Apagar fatos, mudar o perfil | sim | não | não |

- **Quem fala vai para o contexto.** O engine recebe o nome e o nível de quem fala e responde de
  acordo: para a família, "o dono tem dentista amanhã", não "você tem".
- **Cada fala no histórico guarda quem falou.** Um fato contado por alguém da família é dessa
  pessoa: o texto a nomeia e a proveniência aponta para ela.
- **Visita** roda sem principal, em sessão separada, sem ler o histórico do dono, e nunca cria ação
  aprovável. A pedidos pessoais responde que não reconheceu a voz e sugere o WhatsApp.
- **WhatsApp e painel** continuam como hoje: dono pelo número e pelo token.

### Aprovação continua só do dono

- Voz reconhecida não aprova nada.
- Hoje o botão de aprovar aparece na tela do robô para quem estiver na frente. Um pedido feito pela
  família **não** mostra esse botão: a decisão vai para o WhatsApp do dono.
- Enquanto o NeoSon não inicia conversa no WhatsApp (ADR-023, notificações), a família fica sem as
  ferramentas de escrita e sem página web, e o NeoSon responde que o pedido precisa do dono.

### Verificação da voz

- **Onde:** no gateway, em paralelo com a transcrição, com um modelo local de embedding de voz
  (ONNX). O modelo é escolhido medindo com gravações reais da casa; a licença precisa permitir o uso.
- **Como decide:** compara a fala com todos os cadastros e fica com o mais parecido. Abaixo do limiar
  daquela pessoa, ou empatado com outro cadastro, vira visita. **Na dúvida, visita.**
- **Limiar:** calibrado nas gravações. A meta é que outra voz passe por dono em no máximo 1% das
  falas, e que o dono seja recusado em no máximo 10%.
- **Erro para cada lado:**
  - dono recusado: vira visita e pode repetir mais perto, ou usar o WhatsApp;
  - outra pessoa aceita como dono: é o erro grave, por isso o limiar privilegia recusar.
- **Fala curta demais para medir** (um "sim", um "e amanhã?") herda o nível da fala anterior da
  mesma conversa, nunca acima dele.
- **Trace:** span `speaker` com nível e pontuação. Nenhum áudio é guardado.

### Rosto (presença pela câmera)

- Mantém o plano de 08/12: captura periódica (cerca de 10 s), só na memória, pausada durante a fala.
- Enquanto captura, há um **indicador visível** (LCD do peito ou olhos), e um **gesto na tela
  desliga** a captura.
- Só o rosto do dono é cadastrado por enquanto. O rosto reforça o nível dono da voz e diz se o dono
  está presente para receber uma notificação falada.

### Biometria guardada

- Cada cadastro guarda só o embedding (voz ou rosto), o nome e o nível, num arquivo `0600` na Pi.
  Fica fora do Git, do vault, do banco e dos backups. Se perder, basta cadastrar de novo.
- Nenhum áudio nem imagem é guardado para o reconhecimento. As gravações usadas no cadastro ficam
  numa pasta privada da Pi e podem ser apagadas depois.
- Cadastrar outra pessoa exige o consentimento dela, confirmado na CLI. Apagar um cadastro remove o
  embedding na hora.

## Alternativas consideradas

| Alternativa | Por que não |
|---|---|
| Só dono e convidado (ADR-023) | O dono quer a família reconhecida, com memória e histórico |
| Visita com memória e histórico | Uma voz desconhecida pode ser qualquer pessoa, até a TV |
| Lista de permissões por pessoa | Configuração a mais para duas ou três pessoas; níveis fixos bastam |
| Verificar só no começo da conversa | Outra pessoa pode falar no meio; cada fala é verificada |
| Verificação em serviço na nuvem | A biometria sairia da Pi |
| Guardar o áudio para recadastrar | Contraria "nenhum áudio guardado"; recadastrar é gravar de novo |
| Aprovar pela voz reconhecida | Já recusada na ADR-023 |

## Consequências

- A composição monta três engines (dono, família, visita), sem mudar o laço.
- As mensagens e os fatos ganham quem falou.
- O histórico pode conter trechos de e-mail que o dono consultou. Ao liberar o histórico para a
  família, ela pode ver esses trechos, mesmo sem a ferramenta de e-mail.
- Até existirem notificações no WhatsApp, a família não pede escrita pelo robô.
- O dono pode ser recusado de vez em quando; o limiar é ajustável com novas gravações.
