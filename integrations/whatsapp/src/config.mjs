import { mkdirSync, lstatSync, chmodSync } from 'node:fs';
import { resolve, isAbsolute, join } from 'node:path';

export function config(env = process.env) {
  const owner = (env.NEOSON_WHATSAPP_OWNER ?? '').replace(/^\+/, '');
  if (!/^[1-9]\d{7,14}$/.test(owner)) {
    throw new Error('Configure NEOSON_WHATSAPP_OWNER com DDI e número do proprietário.');
  }
  const token = env.NEOSON_API_TOKEN;
  if (!token || token.trim() !== token) throw new Error('Configure NEOSON_API_TOKEN.');
  const url = new URL(env.NEOSON_GATEWAY_URL || 'http://127.0.0.1:8000');
  if (url.protocol !== 'http:' || !['127.0.0.1', '[::1]'].includes(url.hostname)
      || url.username || url.password || url.search || url.hash || url.pathname !== '/') {
    throw new Error('O gateway da ponte deve ser HTTP em loopback, sem caminho ou credenciais na URL.');
  }
  const directory = env.NEOSON_WHATSAPP_STATE_DIR || resolve('data/whatsapp');
  if (!isAbsolute(directory)) throw new Error('NEOSON_WHATSAPP_STATE_DIR deve ser absoluto.');
  return { owner, token, url: url.origin, directory };
}

export function privateDirectory(directory) {
  mkdirSync(directory, { recursive: true, mode: 0o700 });
  const stat = lstatSync(directory);
  if (!stat.isDirectory() || stat.isSymbolicLink()) throw new Error('Diretório de estado inválido.');
  if (process.platform !== 'win32') chmodSync(directory, 0o700);
  const files = ['bridge.sqlite', 'auth.sqlite', 'instance.sqlite']
    .flatMap(name => ['', '-wal', '-shm', '-journal'].map(suffix => name + suffix));
  for (const name of files) {
    const file = join(directory, name);
    const entry = lstatSync(file, { throwIfNoEntry: false });
    if (entry) {
      if (!entry.isFile() || entry.isSymbolicLink()) throw new Error('Arquivo de estado inválido.');
      if (process.platform !== 'win32') chmodSync(file, 0o600);
    }
  }
}
