import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readdirSync, rmSync, statSync, symlinkSync, mkdirSync, writeFileSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { config, privateDirectory } from '../src/config.mjs';
import { authState, paired } from '../src/auth.mjs';
import { mediaFiles } from '../src/files.mjs';

test('QR-linked device counts as paired by me.id, not by the pairing-code flag', () => {
  assert.equal(paired({ registered: true }), false);
  assert.equal(paired({ registered: false, me: { id: '15550001111:1@s.whatsapp.net' } }), true);
});

test('configuration fails closed without owner/token and accepts only loopback', () => {
  const base = { NEOSON_WHATSAPP_OWNER: '+15550001111', NEOSON_API_TOKEN: 'fake-token' };
  assert.equal(config(base).owner, '15550001111');
  for (const patch of [{ NEOSON_WHATSAPP_OWNER: '' }, { NEOSON_API_TOKEN: '' },
    { NEOSON_API_TOKEN: ' token ' }, { NEOSON_GATEWAY_URL: 'http://example.com' },
    { NEOSON_GATEWAY_URL: 'http://secret@127.0.0.1' }, { NEOSON_GATEWAY_URL: 'http://127.0.0.1/path' },
    { NEOSON_WHATSAPP_STATE_DIR: 'relative' }]) assert.throws(() => config({ ...base, ...patch }));
});

test('credentials and binary Signal keys survive restart; multi-key writes are atomic', async t => {
  const directory = mkdtempSync(join(tmpdir(), 'neoson-auth-'));
  t.after(() => rmSync(directory, { recursive: true }));
  const file = join(directory, 'auth.sqlite');
  let auth = authState(file);
  const original = Buffer.from(auth.state.creds.noiseKey.private);
  auth.state.creds.registered = true; await auth.saveCreds();
  await auth.state.keys.set({ session: { first: Buffer.from([1, 2, 3]) },
    'app-state-sync-key': { app: { keyData: Buffer.from([4, 5]) } } });
  await assert.rejects(auth.state.keys.set({ session: { rolledBack: Buffer.from([4]) }, invalid: { bad: 1n } }));
  assert.equal((await auth.state.keys.get('session', ['rolledBack'])).rolledBack, undefined);
  auth.close(); auth = authState(file);
  assert.deepEqual(auth.state.creds.noiseKey.private, original);
  assert.equal(auth.state.creds.registered, true);
  assert.deepEqual((await auth.state.keys.get('session', ['first'])).first, Buffer.from([1, 2, 3]));
  assert.deepEqual((await auth.state.keys.get('app-state-sync-key', ['app'])).app.keyData, Buffer.from([4, 5]));
  const ids = []; for await (const id of auth.state.keys.listIds('session')) ids.push(id);
  assert.deepEqual(ids, ['first']);
  await auth.state.keys.set({ session: { first: null } });
  assert.equal((await auth.state.keys.get('session', ['first'])).first, undefined);
  auth.close();
});

test('state directory is private and directory symlinks are refused', { skip: process.platform === 'win32' }, t => {
  const directory = mkdtempSync(join(tmpdir(), 'neoson-private-'));
  t.after(() => rmSync(directory, { recursive: true }));
  const state = join(directory, 'state'); privateDirectory(state);
  assert.equal(statSync(state).mode & 0o777, 0o700);
  mkdirSync(join(directory, 'target')); symlinkSync(join(directory, 'target'), join(directory, 'linked'));
  assert.throws(() => privateDirectory(join(directory, 'linked')));
  writeFileSync(join(state, 'bridge.sqlite-wal'), 'private', { mode: 0o666 });
  privateDirectory(state);
  assert.equal(statSync(join(state, 'bridge.sqlite-wal')).mode & 0o777, 0o600);
  symlinkSync(join(directory, 'missing'), join(state, 'auth.sqlite'));
  assert.throws(() => privateDirectory(state));
});

test('a received file leaves the disk once it is read for the gateway', async t => {
  const directory = mkdtempSync(join(tmpdir(), 'neoson-whatsapp-files-'));
  t.after(() => rmSync(directory, { recursive: true }));
  const files = mediaFiles(directory);
  const saved = await files.save(Buffer.from('foto'), { kind: 'image', fileName: '../fé.png' });
  assert.equal(saved.kind, 'image');
  assert.deepEqual(readdirSync(join(directory, 'media')).map(name => join(directory, 'media', name)), [saved.path]);
  assert.equal(String(await files.read(saved.path)), 'foto');
  assert.deepEqual(readdirSync(join(directory, 'media')), []);
});

test('startup validation never prints configuration or credentials and cannot pair without a TTY', () => {
  const env = { ...process.env, NEOSON_WHATSAPP_OWNER: '', NEOSON_API_TOKEN: 'do-not-print-this' };
  for (const args of [[], ['--pair']]) {
    const result = spawnSync(process.execPath, ['src/main.mjs', ...args], {
      cwd: new URL('..', import.meta.url), env, encoding: 'utf8', timeout: 10_000,
    });
    assert.equal(result.status, 78); assert.equal(result.stdout, '');
    assert.doesNotMatch(result.stderr, /do-not-print-this|NEOSON_API_TOKEN/);
    assert.match(result.stderr, /startup_or_connection_failed/);
  }
});
