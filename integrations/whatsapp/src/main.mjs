import { join } from 'node:path';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import makeWASocket, { Browsers, DisconnectReason, downloadMediaMessage } from '@whiskeysockets/baileys';
import pino from 'pino';
import qr from 'qrcode-terminal';
import { config, privateDirectory } from './config.mjs';
import { Store } from './store.mjs';
import { authState, paired } from './auth.mjs';
import { Bridge, Gateway } from './bridge.mjs';
import { toVoice, toWav } from './audio.mjs';

process.umask(0o077);
const log = (event, extra) => process.stderr.write(JSON.stringify({ component: 'whatsapp', event, ...extra }) + '\n');
let store, auth, socket, bridge, poll;
let stopping = false;

async function stop(code = 0) {
  if (stopping) return;
  stopping = true;
  if (bridge) bridge.online = false;
  clearInterval(poll);
  // Allow the bounded gateway request to finish recording its outcome before closing SQLite.
  try { await bridge?.running; await socket?.destroy(); }
  finally { auth?.close(); store?.close(); process.exitCode = code; }
}

async function main() {
  const pairing = process.argv.includes('--pair');
  if (process.argv.slice(2).some(arg => arg !== '--pair')) throw new Error('Argumento inválido.');
  if (pairing && !process.stdout.isTTY) throw new Error('Pareamento exige terminal privado interativo.');
  const settings = config();
  privateDirectory(settings.directory);
  store = new Store(settings.directory);
  auth = authState(join(settings.directory, 'auth.sqlite'));
  if (!paired(auth.state.creds) && !pairing) {
    log('pairing_required');
    return stop(78);
  }
  const logger = pino({ level: 'silent' });
  socket = makeWASocket({
    auth: auth.state,
    logger,
    browser: Browsers.ubuntu('NeoSon'),
    autoConnect: false,
    syncFullHistory: false,
    shouldSyncHistoryMessage: () => false,
    markOnlineOnConnect: false,
    generateHighQualityLinkPreview: false,
  });
  bridge = new Bridge({
    owner: settings.owner, store, gateway: new Gateway(settings), notify: log,
    debug: detail => log({ event: 'request_failed', ...detail }),
    send: (chat, content, messageId) => socket.sendMessage(chat, content, { messageId }),
    presence: (chat, state) => socket.sendPresenceUpdate(state, chat),
    media: {
      download: message => downloadMediaMessage(message, 'buffer', { options: { signal: AbortSignal.timeout(60_000) } }, { logger, reuploadRequest: socket.updateMediaMessage }),
      save: async (data, metadata) => {
        const file = join(settings.directory, 'media', metadata.fileName.replace(/[^A-Za-z0-9_.-]/g, '_') + '-' + Date.now());
        await mkdir(join(settings.directory, 'media'), { recursive: true, mode: 0o700 });
        await writeFile(file, data, { mode: 0o600 });
        return { ...metadata, path: file, asset_id: file.split(/[\\/]/).pop() };
      },
      read: path => readFile(path),
      toWav, toVoice,
    },
  });
  socket.ev.on('creds.update', () => auth.saveCreds().catch(() => {
    log('state_write_failed'); void stop(1);
  }));
  socket.ev.on('messages.upsert', event => {
    if (!pairing && !stopping) {
      void bridge.accept(event, lid => socket.signalRepository.lidMapping.getPNForLID(lid))
        .catch(() => { log('message_failed'); void stop(1); });
    }
  });
  socket.ev.on('connection.update', update => {
    bridge.online = update.connection === 'open' || (!update.connection && bridge.online);
    if (update.qr && pairing) qr.generate(update.qr, { small: true });
    if (update.connection === 'open') {
      log(pairing ? 'paired_stop_before_starting_service' : 'connected');
      if (!pairing) void bridge.drain().catch(() => { log('state_failed'); void stop(1); });
    } else if (update.connection === 'close') {
      const reason = update.lastDisconnect?.error?.output?.statusCode;
      log('disconnected', { reason });
      if ([DisconnectReason.loggedOut, DisconnectReason.forbidden, DisconnectReason.connectionReplaced,
        DisconnectReason.multideviceMismatch].includes(reason)) {
        log('manual_repair_required'); void stop(78);
      }
    }
  });
  // Gateway restarts must not stop the bridge: a failed poll is logged and retried later.
  poll = setInterval(() => {
    if (!pairing && !stopping) void bridge.notifications().catch(() => log('notification_poll_failed'));
  }, 30_000);
  process.once('SIGTERM', () => { void stop(); });
  process.once('SIGINT', () => { void stop(); });
  await socket.connect();
}

main().catch(async () => { log('startup_or_connection_failed'); await stop(78); });
