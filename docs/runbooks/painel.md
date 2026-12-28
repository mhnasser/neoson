# Painel web

O gateway serve um painel em `/painel` para ver o que o NeoSon fez, cuidar das tarefas e decidir
aprovações:

- **Execuções:** lista das mais recentes, com canal, estado, duração e tokens. Ao escolher uma,
  aparecem a fita dos passos (cada passo com a sua duração real) e a tabela do trace: rota,
  memórias recuperadas, chamadas ao modelo, ferramentas, delegação e aprovações pendentes.
- **Visão geral:** últimos 7 dias, com execuções, falhas e custo por dia; latência mediana e dos
  5% piores (execução e voz até o primeiro áudio); falhas por código; uso das ferramentas;
  estados das autorizações; skills e versões; mudanças de configuração.
- **Tarefas:** os objetivos (horizonte, progresso, impedimento e quantas tarefas de cada um
  estão concluídas ou esperando outra), os lembretes e trabalhos abertos (agenda, próxima
  execução, última falha), os
  últimos encerrados e as notificações recentes com o estado de cada uma: agendada, na fila,
  enviando ou entregue. O formulário cria um lembrete ou um trabalho do NeoSon com as mesmas
  regras de horário que ele usa nas conversas, e cada tarefa aberta tem Pausar ou Retomar e
  Cancelar. Um passo de objetivo sem data, anotado na conversa, tem Concluir no lugar de
  Pausar. Cancelar pede um segundo clique e não tem volta. Trabalhos criados aqui gastam o
  mesmo orçamento mensal das tarefas de fundo ([mensagens proativas](mensagens.md#mensagens-proativas)).
- **Autorizações:** ações esperando decisão, com os argumentos completos, e os botões Negar e
  Aprovar. Aprovar já executa a ação, como no painel da tela touch.
- **Memória:** fatos guardados (tipo e quantas vezes foram ditos) e itens do perfil, cada um com
  o botão Esquecer, que tira o item do prompt e da busca sem apagar o registro. Com o grafo
  ligado, mostra também os fatos pendentes de revisão, com Ativar e Retirar (a mesma decisão da
  CLI `neoson-graph`). Pelo WhatsApp, a revisão continua pela conversa: "esqueça o fato 3",
  "guarde a 1" (sugestão do briefing da manhã).
- **Decisões:** o que o NeoSon pode mudar sozinho, por categoria de escrita interna (memória,
  perfil, tarefas e objetivos, documentos, jogo): *Perguntar antes* (pede o seu sim, como uma
  autorização), *Fazer e avisar* (faz e acrescenta "Aviso: alterei … sem perguntar." no fim da
  resposta) ou *Fazer sem avisar* (o padrão, como antes). Agenda, e-mail e qualquer escrita
  externa sempre pedem o sim, e conversa com conteúdo de fora no histórico continua pedindo o sim
  para gravar. Abaixo, as decisões que ele registrou ao agir por iniciativa própria ou escolher
  entre caminhos (alternativas com risco, custo, benefício e se dá para desfazer; urgência e
  confiança), com os botões Útil e Não foi útil. As notificações entregues, na aba Tarefas, têm
  os mesmos botões; pelo WhatsApp, basta dizer se o último aviso foi útil.
  Na mesma aba, a **autoavaliação semanal**: o último relatório (sai na madrugada de segunda) e as
  propostas de mudança, cada uma com a evidência, a métrica-alvo (valor na proposta → valor
  medido nas semanas seguintes) e os botões Aceitar e Recusar. Aceitar não muda nada sozinho:
  a proposta entra na fila de mudanças, feitas por PR ou pela curadoria.
  Ainda na aba Decisões, as **funções pedidas** ao agente de código mostram o estado e, quando
  ficam prontas, o PR e os botões Publicar e Recusar
  ([construtor de funções](construtor-de-funcoes.md)).

Os passos e códigos estão descritos em [logs e resiliência](logs-e-resiliencia.md#trace-das-execuções).

## Acesso

O gateway continua só em `127.0.0.1` na Pi. Do PC, abra um túnel e use o navegador local:

```bash
ssh -N -L 8000:127.0.0.1:8000 <usuario>@<host-da-pi>
```

No Obsidian desktop, abra o vault do NeoSon, siga **Dashboard → Home → Execuções, tarefas e
autorizações** e passe para a visualização de leitura. A nota `Dashboard/Painel-Web.md`
incorpora o painel inteiro. Se ainda não existir, execute `neoson-worker --export-vault` na Pi
e atualize o espelho do vault no PC. Também é possível abrir `http://127.0.0.1:8000/painel` numa aba.

Cole o `NEOSON_API_TOKEN` no formulário dentro do painel. O token fica só na sessão do painel
(`sessionStorage`) e some ao fechá-lo; o botão Sair apaga na hora. O token e os argumentos das
aprovações nunca são escritos na nota Markdown. O painel só aparece quando o gateway tem as
consultas ligadas (implantação normal).

## Segurança

- Os arquivos do painel não exigem token, mas todos os dados vêm da API com o bearer do dono.
- Respostas do painel trazem `Content-Security-Policy: default-src 'self'` sem scripts ou estilos
  inline; `frame-ancestors` permite somente `app://obsidian.md`, a origem do Obsidian desktop.
  Há também `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer` e `no-store`.
- Todo dado aparece como texto (`textContent`): um e-mail ou página com HTML ou script aparece
  escrito, não executa. Um teste impede `innerHTML` e código inline nos arquivos do painel.
- Expor o gateway na rede da casa ou na internet não faz parte deste desenho; exigiria TLS e
  outra forma de autenticação no navegador.
- O [painel do sistema](painel-do-sistema.md), sem senha na rede de casa, é outro serviço:
  números da Pi, estado dos serviços, contagens e custos do uso, avisos e erros do journal
  e, em `/jogo`, o jogo pessoal, tudo só para leitura, sem botões, conversas ou memória.
