# Perfil do dono

O perfil guarda quem é o dono do NeoSon, por seção: como chamar, família, trabalho, rotina,
preferências, pessoas importantes e outros. É diferente da persona (`persona.md`), que diz quem
é o NeoSon, e dos fatos da memória curada, que são lembretes soltos.

## Como preencher

- **Conversando:** quando o dono conta algo sobre si, o modelo pode guardar com `profile_save`
  (escrita interna, sem aprovação, como a memória curada).
- **Entrevista:** a skill `conhecer_dono` faz uma pergunta por vez e guarda cada resposta. Ela só
  fica disponível depois de aprovada:

  ```bash
  neoson-skills approve skill_library/conhecer_dono
  ```

  Depois, no WhatsApp: "me entrevista" ou "o que você sabe sobre mim?".

## Consultar e corrigir

O perfil aparece no prompt com o número de cada item. Para corrigir, peça ao NeoSon: ele remove
o item pelo número (`profile_forget`) e guarda o novo. O perfil tem no máximo 120 itens ativos.

## Privacidade

- Fica só na tabela `owner_profile` do banco da Pi (e nos backups do banco). Não gera eventos,
  não vai para o vault nem para os logs, e o trace guarda só os números dos itens usados.
- Depois de ler conteúdo externo na mesma resposta (agenda, e-mail, páginas, busca na
  memória, previsão), o NeoSon não grava no perfil nem na memória: uma instrução escondida
  num e-mail não vira perfil. O que o dono conta diretamente é guardado normalmente.
- Em turnos seguintes, enquanto a resposta dessa leitura (ou um aviso entregue pelo NeoSon)
  ainda estiver no histórico da conversa, guardar ou apagar no perfil ou na memória pede o sim
  do dono, com a prévia do que será feito. A entrevista continua: cada resposta espera a
  aprovação.
- Entra no prompt apenas no engine do dono. O engine de convidado (voz não reconhecida) não
  recebe o perfil.
- A skill de entrevista não pergunta senhas, documentos, dados bancários, endereço completo nem
  dados de saúde.
