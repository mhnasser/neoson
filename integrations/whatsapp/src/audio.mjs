import { spawn } from 'node:child_process';

const DEADLINE_MS = 60_000;
const MAX_OUTPUT = 8 * 1024 * 1024;
const MAX_WAV_INPUT = 5 * 1024 * 1024;
const MAX_VOICE_INPUT = 44 + 180 * 32000; // gateway WAV cap
// Input is untrusted: only the pipe protocol and audio demuxers, so playlists (HLS/concat) cannot open files or URLs.
const INPUT_GUARD = ['-protocol_whitelist', 'pipe', '-format_whitelist', 'ogg,mp3,aac,wav,flac,amr,matroska,webm,mov,mp4,m4a'];

// Pipes only (stdin -> stdout): audio never touches disk.
function ffmpeg(args, input) {
  return new Promise((resolve, reject) => {
    const child = spawn('ffmpeg', ['-nostdin', '-hide_banner', '-loglevel', 'error', ...INPUT_GUARD, '-i', 'pipe:0', ...args, 'pipe:1'],
      { stdio: ['pipe', 'pipe', 'pipe'] });
    const out = [];
    let size = 0;
    let err = '';
    let failure;
    const fail = (message) => { failure ??= new Error(message); child.kill('SIGKILL'); };
    const timer = setTimeout(() => fail('ffmpeg timed out'), DEADLINE_MS);
    child.stdout.on('data', (chunk) => {
      size += chunk.length;
      if (size > MAX_OUTPUT) fail('ffmpeg output too large');
      else out.push(chunk);
    });
    child.stderr.on('data', (chunk) => { if (err.length < 2000) err += chunk.toString('utf8'); });
    child.stdin.on('error', () => {}); // EPIPE when ffmpeg rejects the input early; the exit code reports it
    child.on('error', (error) => { clearTimeout(timer); reject(new Error(`ffmpeg failed to start: ${error.code ?? 'error'}`)); });
    child.on('close', (code) => {
      clearTimeout(timer);
      if (failure) return reject(failure);
      const result = Buffer.concat(out);
      if (code !== 0) return reject(new Error(`ffmpeg exited with ${code}: ${err.trim().slice(0, 500)}`));
      if (result.length === 0) return reject(new Error('ffmpeg produced no audio'));
      resolve(result);
    });
    child.stdin.end(input);
  });
}

// ffmpeg writes WAV to a pipe with bogus sizes, so take raw PCM and build the 44-byte header here.
export async function toWav(input, maxSeconds = 180) {
  if (input.length > MAX_WAV_INPUT) throw new Error('audio input too large');
  const raw = await ffmpeg(['-t', String(maxSeconds), '-vn', '-ac', '1', '-ar', '16000', '-f', 's16le'], input);
  // Clamp to maxSeconds so the gateway cap holds even if ffmpeg overshoots -t; PCM16 needs whole samples.
  const limit = Math.min(raw.length, maxSeconds * 32000);
  const pcm = raw.subarray(0, limit - (limit % 2));
  if (pcm.length === 0) throw new Error('ffmpeg produced no audio');
  const header = Buffer.alloc(44);
  header.write('RIFF', 0, 'latin1'); header.writeUInt32LE(36 + pcm.length, 4); header.write('WAVEfmt ', 8, 'latin1');
  header.writeUInt32LE(16, 16); header.writeUInt16LE(1, 20); header.writeUInt16LE(1, 22);
  header.writeUInt32LE(16000, 24); header.writeUInt32LE(32000, 28); header.writeUInt16LE(2, 32); header.writeUInt16LE(16, 34);
  header.write('data', 36, 'latin1'); header.writeUInt32LE(pcm.length, 40);
  return Buffer.concat([header, pcm]);
}

export async function toVoice(wav) {
  if (wav.length > MAX_VOICE_INPUT) throw new Error('audio input too large');
  return ffmpeg(['-vn', '-ac', '1', '-c:a', 'libopus', '-b:a', '24k', '-application', 'voip', '-f', 'ogg'], wav);
}
