import test from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { toWav, toVoice } from '../src/audio.mjs';

const hasFfmpeg = spawnSync('ffmpeg', ['-version']).status === 0;

function sineWav(rate = 16000, seconds = 1) {
  const n = rate * seconds;
  const pcm = Buffer.alloc(n * 2);
  for (let i = 0; i < n; i++) pcm.writeInt16LE(Math.round(8000 * Math.sin(2 * Math.PI * 440 * i / rate)), i * 2);
  const h = Buffer.alloc(44);
  h.write('RIFF', 0); h.writeUInt32LE(36 + pcm.length, 4); h.write('WAVEfmt ', 8);
  h.writeUInt32LE(16, 16); h.writeUInt16LE(1, 20); h.writeUInt16LE(1, 22);
  h.writeUInt32LE(rate, 24); h.writeUInt32LE(rate * 2, 28); h.writeUInt16LE(2, 32); h.writeUInt16LE(16, 34);
  h.write('data', 36); h.writeUInt32LE(pcm.length, 40);
  return Buffer.concat([h, pcm]);
}

test('wav and voice round-trip through ffmpeg', async (t) => {
  if (!hasFfmpeg) return t.skip('ffmpeg not installed');
  const ogg = await toVoice(sineWav());
  assert.equal(ogg.subarray(0, 4).toString('latin1'), 'OggS');
  const wav = await toWav(ogg);
  assert.equal(wav.subarray(0, 4).toString('latin1'), 'RIFF');
  assert.equal(wav.readUInt32LE(24), 16000);
  assert.ok(wav.length >= 44 + 30000 && wav.length <= 44 + 34000, `length ${wav.length}`);
});

test('toWav output has the canonical 44-byte header the gateway validates', async (t) => {
  if (!hasFfmpeg) return t.skip('ffmpeg not installed');
  const wav = await toWav(sineWav(44100, 1));
  assert.equal(wav.readUInt32LE(4), wav.length - 8);
  assert.equal(wav.subarray(8, 16).toString('latin1'), 'WAVEfmt ');
  assert.deepEqual(
    [wav.readUInt32LE(16), wav.readUInt16LE(20), wav.readUInt16LE(22), wav.readUInt32LE(24),
      wav.readUInt32LE(28), wav.readUInt16LE(32), wav.readUInt16LE(34)],
    [16, 1, 1, 16000, 32000, 2, 16]);
  assert.equal(wav.subarray(36, 40).toString('latin1'), 'data');
  assert.equal(wav.readUInt32LE(40), wav.length - 44);
  assert.ok(wav.subarray(44).some((b) => b !== 0), 'audio is not silence');
});

test('toWav truncates to maxSeconds', async (t) => {
  if (!hasFfmpeg) return t.skip('ffmpeg not installed');
  const wav = await toWav(sineWav(16000, 3), 1);
  assert.ok(wav.length <= 44 + 32000 + 2000, `length ${wav.length}`);
});

test('garbage audio is rejected', async (t) => {
  if (!hasFfmpeg) return t.skip('ffmpeg not installed');
  await assert.rejects(toWav(Buffer.from('not audio')));
});

test('oversize input is rejected before ffmpeg runs', async () => {
  await assert.rejects(toWav(Buffer.alloc(5 * 1024 * 1024 + 1)), /too large/);
  await assert.rejects(toVoice(Buffer.alloc(44 + 180 * 32000 + 1)), /too large/);
});

test('playlist inputs cannot make ffmpeg open files or URLs', async (t) => {
  if (!hasFfmpeg) return t.skip('ffmpeg not installed');
  // A real audio file the playlists point at: if ffmpeg followed them, toWav would succeed.
  const dir = mkdtempSync(join(tmpdir(), 'audio-test-'));
  try {
    const file = join(dir, 'secret.wav');
    writeFileSync(file, sineWav());
    const hls = `#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\nfile://${file}\n#EXT-X-ENDLIST\n`;
    const concat = `ffconcat version 1.0\nfile '${file}'\n`;
    const http = '#EXTM3U\n#EXTINF:1,\nhttp://127.0.0.1:9/x.mp3\n';
    for (const body of [hls, concat, http]) await assert.rejects(toWav(Buffer.from(body)));
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

