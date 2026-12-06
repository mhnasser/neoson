import { DatabaseSync } from 'node:sqlite';
import { BufferJSON, initAuthCreds, proto } from '@whiskeysockets/baileys';

// Baileys sets `registered` only for pairing codes; a QR-linked device is identified by me.id.
export const paired = creds => Boolean(creds.me?.id);

// Same serialization as Baileys' SQLite adapter, using Node's built-in driver.
export function authState(path) {
  const db = new DatabaseSync(path);
  db.exec(`PRAGMA journal_mode = WAL; PRAGMA synchronous = FULL;
    CREATE TABLE IF NOT EXISTS auth (type TEXT NOT NULL, id TEXT NOT NULL, value TEXT NOT NULL,
    PRIMARY KEY(type,id));`);
  const read = db.prepare('SELECT value FROM auth WHERE type=? AND id=?');
  const put = db.prepare('INSERT INTO auth VALUES (?,?,?) ON CONFLICT(type,id) DO UPDATE SET value=excluded.value');
  const remove = db.prepare('DELETE FROM auth WHERE type=? AND id=?');
  const load = (type, id) => {
    const row = read.get(type, id);
    return row ? JSON.parse(row.value, BufferJSON.reviver) : undefined;
  };
  const creds = load('creds', 'current') ?? initAuthCreds();
  return {
    state: {
      creds,
      keys: {
        get: async (type, ids) => Object.fromEntries(ids.map(id => {
          let value = load(type, id);
          if (type === 'app-state-sync-key' && value) value = proto.Message.AppStateSyncKeyData.fromObject(value);
          return [id, value];
        })),
        set: async data => {
          db.exec('BEGIN IMMEDIATE');
          try {
            for (const [type, entries] of Object.entries(data)) {
              for (const [id, value] of Object.entries(entries ?? {})) {
                if (value == null) remove.run(type, id);
                else put.run(type, id, JSON.stringify(value, BufferJSON.replacer));
              }
            }
            db.exec('COMMIT');
          } catch (error) { db.exec('ROLLBACK'); throw error; }
        },
        clear: async () => { db.exec("DELETE FROM auth WHERE type != 'creds'"); },
        async *list(type) {
          for (const { id } of db.prepare('SELECT id FROM auth WHERE type=?').all(type)) yield [id, load(type, id)];
        },
        async *listIds(type) {
          for (const { id } of db.prepare('SELECT id FROM auth WHERE type=?').all(type)) yield id;
        },
      },
    },
    saveCreds: async () => { put.run('creds', 'current', JSON.stringify(creds, BufferJSON.replacer)); },
    close: () => db.close(),
  };
}
