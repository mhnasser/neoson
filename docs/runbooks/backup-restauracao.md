# Runbook — Backup e restauração

Procedimento para copiar e recuperar os dados do NeoSon: o banco SQLite (`NEOSON_DB_PATH`), o
vault do Obsidian (`NEOSON_VAULT_PATH`) e os originais dos documentos (`NEOSON_DOCUMENTS_PATH`). Referências: especificação §18 e §21, ADR-002.

## O que entra no backup

| Item | Como | Observação |
|---|---|---|
| Banco SQLite | API de backup do SQLite | Cópia consistente mesmo com gateway e worker rodando |
| Vault | cópia da pasta inteira | Arquivos `.tmp` de escrita em andamento ficam de fora |
| Originais dos documentos | cópia de `NEOSON_DOCUMENTS_PATH` | Restaurados junto quando o backup os tem; backups antigos, sem essa pasta, continuam válidos |
| `manifest.json` | gerado no backup | Data, versão do esquema, contagens por tabela e SHA-256 de cada arquivo |

**Não entra:** o `neoson.env`, porque tem segredos (chave da OpenAI, token da API, token do bot).
Guarde uma cópia dele à parte, num cofre de senhas, e nunca no Git nem no vault.

## Criar um backup

```bash
uv run --package neoson-worker neoson-backup create
```

O backup vai para `NEOSON_BACKUP_PATH` (padrão `data/backups/`), numa pasta
`neoson-backup-AAAAMMDD-HHMMSS`. Use `--dest <pasta>` para outro lugar, por exemplo um disco
externo. O comando já verifica o backup que acabou de criar e mostra as contagens.

Frequência sugerida: diária, e sempre antes de atualizar o NeoSon. Com `--keep N`, depois que o
backup novo é verificado, o comando mantém esse backup e os N-1 outros mais novos e apaga as demais
pastas `neoson-backup-AAAAMMDD-HHMMSS` do mesmo destino; outras pastas nunca são tocadas. O backup
recém-criado nunca é apagado, mesmo que a Pi (sem relógio de hardware) ligue com a hora atrasada.
Sem `--keep`, nada é apagado.

## Backup diário no notebook, sem cópias na Pi (implantação atual)

A Pi não guarda backups. Todo dia às 03:30 o notebook pede um backup novo, a Pi o gera numa
pasta temporária, envia como tar pelo SSH e apaga a pasta. O notebook confere a cópia
(`verify`) e só então substitui a anterior: fica **uma** cópia, a mais nova. Pi desligada,
cópia incompleta ou adulterada: nada é adotado e a cópia anterior continua.

O notebook usa uma chave própria, que na Pi só consegue rodar o `export` (sem shell, sem túnel).
A chave do túnel do processamento continua separada.

```bash
# No notebook: chave e alias
ssh-keygen -t ed25519 -N "" -C neoson-backup -f ~/.ssh/neoson_backup
cat >> ~/.ssh/config <<'CFG'
Host neoson-pi-backup
  HostName <host-da-pi>
  User <usuario-da-pi>
  IdentityFile ~/.ssh/neoson_backup
  IdentitiesOnly yes
CFG
```

Na Pi, a chave pública entra no `~/.ssh/authorized_keys` presa ao comando (uma linha):

```text
restrict,command="cd ~/neoson && set -a && . ~/.config/neoson/server.env && set +a && exec .venv/bin/python -m neoson_worker.backup_main export" ssh-ed25519 AAAA... neoson-backup
```

No notebook, com `NEOSON_BACKUP_PATH` apontando para a pasta da cópia no arquivo de ambiente:

```bash
python infra/install.py --checkout ~/neoson --environment ~/.config/neoson/backup.env   --services backup-pull --no-sync
systemctl --user enable --now neoson-backup-pull.timer
systemctl --user start neoson-backup-pull.service   # primeira cópia, conferida
```

Com uma só cópia, um problema só percebido dias depois já estará nela: restaurar volta ao estado
do último backup. Para restaurar na Pi, copie a pasta do notebook para a Pi e use `restore`
(seção abaixo).

## Backup diário na Pi e cópia no PC (modo anterior)

Na Pi, o instalador cria o serviço e o timer (`neoson-backup.timer`, todo dia às 03:30 com
atraso aleatório de até 10 min; `Persistent=true` executa depois do boot se a Pi estava
desligada). O serviço roda `create --keep 7`. A cópia SQLite é consistente com o gateway no ar.

```bash
python infra/install.py --checkout ~/neoson --environment ~/.config/neoson/server.env \
  --services backup --no-sync
systemctl --user enable --now neoson-backup.timer
systemctl --user list-timers neoson-backup.timer
```

No PC, a cópia vai **da Pi para o PC** pelo SSH já configurado (chave, sem senha no comando).
O backup mais novo é baixado para uma pasta temporária, verificado pelo manifesto e só então
adotado com o nome definitivo. Pi desligada, cópia incompleta ou adulterada: o comando sai com
erro, nada é adotado e a próxima execução tenta de novo.

```powershell
uv run --no-sync neoson-backup pull --remote neoson-pi.local `
  --remote-dir /home/neoson/neoson/data/backups --dest D:/NeoSon-Backups-Pi --keep 14 `
  --vault D:/NeoSon-Vault-Pi
```

Use pastas exclusivas para a cópia (`--dest`) e o espelho (`--vault`): o `--keep` apaga backups
antigos do destino escolhido. `--remote` aceita o nome ou o alias do `~/.ssh/config` (sem usuário ou opções na linha);
`--remote-dir` precisa ser um caminho absoluto simples. `--vault` mantém um espelho do vault
da Pi para abrir no Obsidian: a cópia é conferida antes de substituir a anterior e a pasta
`.obsidian` do espelho é preservada. O espelho é somente leitura (cada exportação o substitui)
e o comando recusa uma pasta existente que não seja espelho, para nunca sobrescrever um vault
próprio. Para rodar todo dia, crie uma tarefa no Agendador do Windows com esse comando no
diretório do checkout, por exemplo com `schtasks /Create /SC DAILY /ST 09:00`; se o PC estiver
desligado, a cópia espera a próxima execução. O `neoson.env` continua fora dos backups.

## Verificar um backup

```bash
uv run --package neoson-worker neoson-backup verify data/backups/neoson-backup-AAAAMMDD-HHMMSS
```

Confere se o banco passa no `PRAGMA integrity_check` e se o banco e cada arquivo do vault têm o
hash registrado no manifesto. Saída 0 quando está íntegro; 1 com o motivo, caso contrário.

## Restaurar

1. **Pare o gateway e o worker.** A restauração troca o arquivo do banco.
2. Confira o backup escolhido com `neoson-backup verify <pasta>`.
3. Restaure:

   ```bash
   uv run --package neoson-worker neoson-backup restore <pasta>
   ```

   Se já existirem banco ou vault no destino, o comando recusa. Para restaurar mesmo assim, use
   `--force`: o banco atual (com `-wal` e `-shm`) e o vault atual são **renomeados** para
   `*.antes-da-restauracao-AAAAMMDD-HHMMSS`, nunca apagados. Apague essas cópias só depois de
   confirmar que está tudo certo.
4. Recoloque o `neoson.env` guardado à parte, se a máquina for nova.
5. Suba os serviços e confira:
   - `GET /api/v1/health/live` responde `{"status": "ok"}`;
   - uma conversa antiga continua com `neoson-robot --session-id <id>`;
   - `neoson-worker --export-vault` regera os painéis sem erro.

## Testar a restauração sem mexer nos dados reais

Restaure num diretório temporário, apontando o banco e o vault para lá só nesse comando:

```bash
NEOSON_DB_PATH=/tmp/neoson-teste/neoson.db \
NEOSON_VAULT_PATH=/tmp/neoson-teste/vault \
uv run --package neoson-worker neoson-backup restore <pasta>
```

Os dados reais não são tocados. Faça esse teste de vez em quando, também com um backup trazido
da Pi: backup que nunca foi restaurado não é garantia.
