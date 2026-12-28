import { DatabaseSync } from 'node:sqlite';
import { join } from 'node:path';

// The request stopped before a reply existed, so part of it may have been done.
export const UNFINISHED = 'Não consegui concluir este pedido e não sei se alguma parte foi feita. '
  + 'Confira antes de pedir de novo.';

export class Store {
  constructor(directory) {
    // A separate SQLite lock survives reconnects and is released by the OS on crash.
    this.lock = new DatabaseSync(join(directory, 'instance.sqlite'));
    try {
      this.lock.exec('BEGIN EXCLUSIVE; CREATE TABLE IF NOT EXISTS instance (id INTEGER)');
      this.db = new DatabaseSync(join(directory, 'bridge.sqlite'));
      this.db.exec('PRAGMA journal_mode = WAL; PRAGMA synchronous = FULL;');
      this.db.exec(`
        CREATE TABLE IF NOT EXISTS sessions (owner TEXT PRIMARY KEY, session TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS inbox (
          owner TEXT NOT NULL, id TEXT NOT NULL, chat TEXT NOT NULL, text TEXT NOT NULL,
          state TEXT NOT NULL DEFAULT 'queued', reply TEXT, reply_id TEXT, media_json TEXT, quoted_json TEXT, forwarded TEXT,
          PRIMARY KEY (owner, id)
        );
        CREATE TABLE IF NOT EXISTS actions (
          owner TEXT NOT NULL, id TEXT NOT NULL, preview TEXT NOT NULL,
          PRIMARY KEY (owner, id)
        );
        CREATE TABLE IF NOT EXISTS awaiting (owner TEXT PRIMARY KEY, ids TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS media_delivery (
          owner TEXT PRIMARY KEY, chat TEXT NOT NULL, outputs TEXT NOT NULL
        );
      `);
      // First, so an "ok" to the notice below never approves an earlier pending action. After a
      // restart nothing proves that the owner saw the preview before answering.
      this.db.exec('DELETE FROM awaiting');
      this.db.prepare(`UPDATE inbox SET state='ready', reply=?, reply_id='3EB0' || hex(randomblob(16))
        WHERE state='working' AND reply IS NULL`).run(UNFINISHED);
      this.db.exec("UPDATE inbox SET state='uncertain' WHERE state='working'");
      for (const column of ['media_json', 'quoted_json', 'forwarded']) {
        try { this.db.exec(`ALTER TABLE inbox ADD COLUMN ${column} TEXT`); } catch (error) {
          if (!String(error?.message ?? error).includes('duplicate column name')) throw error;
        }
      }
    } catch (error) {
      this.db?.close();
      this.lock.close();
      throw error;
    }
  }

  close() { this.db.close(); this.lock.close(); }

  enqueue(owner, message) {
    const json = value => value ? JSON.stringify(value) : null;
    return this.db.prepare('INSERT OR IGNORE INTO inbox (owner,id,chat,text,media_json,quoted_json,forwarded) VALUES (?,?,?,?,?,?,?)')
      .run(owner, message.id, message.chat, message.text, json(message.media), json(message.quoted), json(message.forwarded)).changes === 1;
  }

  // A proactive message is stored ready in one statement: a crash can never leave it queued,
  // which would send its text to the model as if the owner had written it.
  deliver(owner, message, replyId) {
    return this.db.prepare("INSERT OR IGNORE INTO inbox (owner,id,chat,text,state,reply,reply_id) VALUES (?,?,?,?,'ready',?,?)")
      .run(owner, message.id, message.chat, message.text, message.text, replyId).changes === 1;
  }

  next(owner) {
    const item = this.db.prepare("SELECT * FROM inbox WHERE owner=? AND state IN ('queued','ready') ORDER BY rowid LIMIT 1")
      .get(owner);
    if (item?.media_json) item.media = JSON.parse(item.media_json);
    if (item?.quoted_json) item.quoted = JSON.parse(item.quoted_json);
    return item;
  }

  // What one sent message said, also when it went as a voice note.
  reply(owner, replyId) {
    return this.db.prepare('SELECT reply FROM inbox WHERE owner=? AND reply_id=?').get(owner, replyId)?.reply;
  }

  // Order of arrival of one message, or of the latest one.
  arrival(owner, id = null) {
    return this.db.prepare('SELECT MAX(rowid) AS n FROM inbox WHERE owner=?1 AND (?2 IS NULL OR id=?2)').get(owner, id).n ?? 0;
  }

  mark(owner, id, state) {
    this.db.prepare('UPDATE inbox SET state=? WHERE owner=? AND id=?').run(state, owner, id);
  }

  ready(owner, id, reply, replyId) {
    this.db.prepare("UPDATE inbox SET state='ready', reply=?, reply_id=? WHERE owner=? AND id=?")
      .run(reply, replyId, owner, id);
  }

  session(owner, value) {
    if (value !== undefined) {
      this.db.prepare('INSERT INTO sessions VALUES (?,?) ON CONFLICT(owner) DO UPDATE SET session=excluded.session')
        .run(owner, value);
    }
    return this.db.prepare('SELECT session FROM sessions WHERE owner=?').get(owner)?.session;
  }

  saveAction(owner, action) {
    this.db.prepare('INSERT INTO actions VALUES (?,?,?) ON CONFLICT(owner,id) DO UPDATE SET preview=excluded.preview')
      .run(owner, action.id, JSON.stringify(action));
  }

  // Actions of the last preview, while it is still the latest exchange; null clears.
  awaiting(owner, ids) {
    if (ids === null) this.db.prepare('DELETE FROM awaiting WHERE owner=?').run(owner);
    else if (ids !== undefined) {
      this.db.prepare('INSERT INTO awaiting VALUES (?,?) ON CONFLICT(owner) DO UPDATE SET ids=excluded.ids')
        .run(owner, JSON.stringify(ids));
    }
    const row = this.db.prepare('SELECT ids FROM awaiting WHERE owner=?').get(owner);
    return row ? JSON.parse(row.ids) : undefined;
  }

  action(owner, id) {
    const row = this.db.prepare('SELECT preview FROM actions WHERE owner=? AND id=?').get(owner, id);
    return row ? JSON.parse(row.preview) : undefined;
  }

  saveMedia(owner, chat, outputs) {
    this.db.prepare(`INSERT INTO media_delivery (owner,chat,outputs) VALUES (?,?,?)
      ON CONFLICT(owner) DO UPDATE SET chat=excluded.chat, outputs=excluded.outputs`)
      .run(owner, chat, JSON.stringify(outputs));
  }

  lastMedia(owner) {
    const row = this.db.prepare('SELECT chat, outputs FROM media_delivery WHERE owner=?').get(owner);
    if (!row) return undefined;
    const outputs = JSON.parse(row.outputs);
    return Array.isArray(outputs) ? { chat: row.chat, outputs } : undefined;
  }
}
