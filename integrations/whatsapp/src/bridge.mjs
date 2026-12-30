import { randomBytes } from 'node:crypto';
import { normalizeMessageContent, toNumber } from '@whiskeysockets/baileys';
import { UNFINISHED } from './store.mjs';

const PHONE = '@s.whatsapp.net';
const LID = '@lid';
const RECENT_APPEND_SECONDS = 10 * 60;
const uuid = '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}';
const isUuid = value => typeof value === 'string' && new RegExp(`^${uuid}$`, 'i').test(value);
const normalize = jid => typeof jid === 'string' ? jid.replace(/:\d+@/, '@') : '';
// Whole-message replies only: "não, mude para 14h" must reach the model, not deny silently.
const SHORT = Object.fromEntries([
  ...['sim', 'ok', 'pode', 'aprovar', 'aprovado', 'aprovo', 'aprova', 'confirmar', 'confirmo', 'confirma', '/aprovar']
    .map(word => [word, 'aprovar']),
  ...['nao', 'negar', 'negado', 'nego', 'recusar', 'recuso', 'cancelar', 'cancela', '/negar']
    .map(word => [word, 'negar']),
]);
const plain = text => text.toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/[\s.!]+$/, '');
// "pode guardar", "sim, pode salvar": approval words, neutral words and only the verbs that
// name the pending tool (nothing for delete or forget). Anything else reaches the model.
const NEUTRAL = new Set(['fazer', 'faz', 'seguir', 'segue', 'executar', 'executa', 'por', 'favor', 'claro', 'isso']);
const TOOL_VERBS = [
  [/_(save|create|update)$|^email_draft$/, ['guardar', 'guarda', 'salvar', 'salva', 'gravar', 'grava', 'criar', 'cria']],
  [/^browser_submit$/, ['enviar', 'envia', 'mandar', 'manda']],
];
const yes = word => SHORT[word] === 'aprovar' && !word.startsWith('/');
const verbOf = (text, tool = '') => {
  const words = plain(text).replace(/[,;]/g, ' ').split(/\s+/).filter(Boolean);
  if (words.length === 1) return SHORT[words[0]];
  const fits = new Set(TOOL_VERBS.filter(([pattern]) => pattern.test(tool)).flatMap(([, verbs]) => verbs));
  return words.some(yes) && words.every(word => yes(word) || NEUTRAL.has(word) || fits.has(word))
    ? 'aprovar' : undefined;
};
// "sim 1 e 3": the numbers shown in a preview with several actions; `verb` is missing in "1 e 3".
const picksOf = text => {
  const words = plain(text).replace(/[,;.]/g, ' ').split(/\s+/).filter(word => word && word !== 'e');
  const verb = SHORT[words[0]], numbers = verb ? words.slice(1) : words;
  return numbers.length && numbers.every(word => /^\d{1,2}$/.test(word))
    ? { verb, numbers: [...new Set(numbers.map(Number))] } : undefined;
};
const BY_NUMBER = 'Responda pelo número: *sim 1*, *sim 1 e 2* ou *não 1*.';
const waiting = ids => `Esperam resposta: ${ids.flatMap((id, index) => id ? [index + 1] : []).join(', ')}.`;
// Kinds the owner sends on purpose; reactions, edits and other signals stay silent.
const UNOPENED = ['documentMessage', 'locationMessage', 'liveLocationMessage', 'contactMessage',
  'contactsArrayMessage', 'ptvMessage', 'pollCreationMessage', 'pollCreationMessageV2', 'pollCreationMessageV3'];
const CANNOT_OPEN = 'Ainda não abro esse tipo de mensagem. Posso ler texto, áudio, foto, vídeo curto, figurinha, '
  + 'PDF e arquivo de texto.';
const REFUSED = 'Não consegui usar esse arquivo: ele passa de 20 MB ou está corrompido.';
const NOT_DOWNLOADED = 'Não consegui baixar esse arquivo. Pode mandar de novo?';
const NOT_CONTINUED = 'Não consegui ver se faltou algo do pedido. Confira antes de pedir de novo.';
const HEARD_NOT = 'Não consegui ouvir esse áudio. Pode mandar de novo?';
const HEARING = new Set(['invalid_transcription', 'transcription_timeout', 'speech_unavailable',
  'voice_upload_timeout', 'voice_busy']);
const PRESENCE_DELAY_MS = 750;
const replyId = () => '3EB0' + randomBytes(16).toString('hex').toUpperCase();
const RESEND_MEDIA = /^\s*(?:me\s+mande|manda(?:r)?|envia(?:r)?|reenvia(?:r)?)(?:\s+(?:a\s+)?(?:figurinha|sticker|imagem|foto))?[!.?\s]*$/i;
// O WhatsApp não lê markdown: negrito e títulos viram *negrito*, links viram "texto: url".
const whatsappText = text => text
  .replace(/\*\*(.+?)\*\*/g, '*$1*')
  .replace(/^#{1,6}[ \t]+(.+)$/gm, '*$1*')
  .replace(/\[([^\]\n]+)\]\((https?:\/\/[^)\s]+)\)/g, '$1: $2');
const DOCUMENT_TYPES = new Set(['application/pdf', 'text/plain', 'text/markdown']);
const hour = iso => new Date(iso).toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' });
const day = iso => {
  const at = new Date(iso);
  return at.toLocaleDateString('pt-BR', { weekday: 'long', day: '2-digit', month: '2-digit',
    ...(at.getFullYear() === new Date().getFullYear() ? {} : { year: 'numeric' }) });
};
// Single-line fields must not forge extra preview lines.
const line = value => String(value).replace(/\s+/g, ' ');
const slot = (start, end) => `${day(start)}, das ${hour(start)} às `
  + (day(end) === day(start) ? hour(end) : `${day(end)}, ${hour(end)}`);
const event = a => `*${line(a.title)}*\n${slot(a.start, a.end)}`;
const EVERY = { daily: ['todo dia', 'dias'], weekly: ['toda semana', 'semanas'],
  monthly: ['todo mês', 'meses'], yearly: ['todo ano', 'anos'] };
const WEEKDAY = { monday: 'seg', tuesday: 'ter', wednesday: 'qua', thursday: 'qui', friday: 'sex',
  saturday: 'sáb', sunday: 'dom' };
const date = iso => line(iso).split('-').reverse().join('/');
const moment = text => {
  const [, on, at] = /^(\d{4}-\d\d-\d\d) (\d\d?:\d\d)$/.exec(text) ?? [];
  return Number.isNaN(Date.parse(`${on}T12:00`)) ? line(text) : `${day(`${on}T12:00`)}, às ${at}`;
};
// The rules of the task tools; an unknown one is shown as it came.
const when = rule => {
  const [kind, first, at] = line(rule).split(' ');
  if (kind === 'once') { const text = moment(line(rule).slice(5)); return text.includes(',') ? text : line(rule); }
  if (kind === 'daily' && first) return `todo dia às ${first}`;
  if (kind === 'weekdays' && first) return `de segunda a sexta às ${first}`;
  if (kind === 'every' && /^\d+m$/.test(first)) return `a cada ${first.slice(0, -1)} min`;
  if (kind === 'weekly' && at) {
    const name = short => Object.entries(WEEKDAY).find(([full]) => full.startsWith(short))?.[1] ?? short;
    return `toda ${first.split(',').map(name).join(', ')} às ${at}`;
  }
  return line(rule);
};
const LEVEL = { low: 'baixa', normal: 'normal', high: 'alta' };
const STATE = { active: 'ativa', paused: 'pausada', done: 'concluída' };
const taskDetails = a => (a.rule ? `\nQuando: ${when(a.rule)}` : '')
  + (a.due && a.rule !== `once ${a.due}` ? `\nPrazo: ${moment(a.due)}` : '')
  + (a.priority && (a.task_id || a.priority !== 'normal') ? `\nPrioridade: ${LEVEL[a.priority] ?? line(a.priority)}` : '')
  + (a.goal_id ? `\nObjetivo: #${line(a.goal_id)}` : '')
  + (a.depends_on ? `\nDepois da tarefa: #${line(a.depends_on)}` : '')
  + (a.expected_result ? `\nEntrega: ${line(a.expected_result)}` : '')
  + (a.status ? `\nSituação: ${STATE[a.status] ?? line(a.status)}` : '');
const HORIZON = { short: 'semanas', medium: 'meses', long: 'um ano ou mais' };
const GOAL_STATE = { active: 'ativo', done: 'concluído', dropped: 'abandonado' };
const mail = a => `De: ${line(a.sender)}\nAssunto: ${line(a.subject)}`;
const repeats = ({ frequency, interval = 1, days = [], until, count }) => {
  const [one, many] = EVERY[frequency] ?? [line(frequency), ''];
  return `\n🔁 Repete ${interval === 1 ? one : `a cada ${interval} ${many}`}`
    + (days.length ? ` (${days.map(d => WEEKDAY[d] ?? line(d)).join(', ')})` : '')
    + (until ? `, até ${date(until)}`
      : count ? `, ${count} vezes` : ', sem data para acabar');
};
const changes = a => (a.new_title ? `\nNovo título: *${line(a.new_title)}*` : '')
  + (!a.new_start ? '' : a.series
    ? `\nNovo horário: das ${hour(a.new_start)} às ${hour(a.new_end)}, em todas as datas`
    : `\nNovo horário: ${slot(a.new_start, a.new_end)}`)
  + (a.recurrence ? repeats(a.recurrence) : '')
  + (a.until ? `\n⏹️ Última data: ${date(a.until)}, com os mesmos dias` : '');
const KIND = { preference: 'preferência', habit: 'hábito', need: 'necessidade', fact: 'fato',
  reflection: 'reflexão', autobiographical: 'autobiográfico' };
const instead = (a, target) => !a.replaces ? ''
  : `\nNo lugar do #${line(a.replaces)}` + (target ? `: ${line(target)}` : ', que já saiu');
// [required, optional, layout]
const DESCRIBE = {
  calendar_create: ['end,start,title', 'recurrence',
    a => `📅 Posso criar este compromisso?\n${event(a)}${a.recurrence ? repeats(a.recurrence) : ''}`],
  calendar_delete: ['end,event_id,start,title', 'series', a => (a.series
    ? '🗑️ Posso excluir a série inteira deste compromisso? Todas as datas somem.\n'
    : '🗑️ Posso excluir este compromisso?\n') + event(a)],
  calendar_update: ['end,event_id,start,title', 'new_end,new_start,new_title,recurrence,series,until',
    a => `✏️ Posso alterar ${a.series ? 'a série inteira deste compromisso' : 'este compromisso'}?`
      + `\n${event(a)}${changes(a)}`],
  memory_save: ['content', 'confidence,kind,namespace,replaces', (a, target) => '🧠 Posso guardar isto na memória ('
    + (a.namespace === 'neoson' ? 'como regra do próprio NeoSon' : 'sobre você')
    + `, ${KIND[a.kind ?? 'fact'] ?? line(a.kind)}`
    + (a.confidence === undefined || a.confidence === 1 ? '' : `, confiança ${line(a.confidence)}`)
    + `)?\n${line(a.content)}${instead(a, target)}`],
  memory_forget: ['fact_id', '', (a, target) => `🗑️ Posso esquecer o fato #${line(a.fact_id)} da memória?\n`
    + (target ? line(target) : 'Ele não está mais na memória.')],
  profile_save: ['content,section', 'replaces', (a, target) =>
    `🧠 Posso guardar isto no seu perfil (seção ${line(a.section)})?\n${line(a.content)}${instead(a, target)}`],
  profile_forget: ['item_id', '', (a, target) => `🗑️ Posso apagar o item #${line(a.item_id)} do seu perfil?\n`
    + (target ? line(target) : 'Ele não está mais no perfil.')],
  note_save: ['category,text,title,topics', 'day', a => `📝 Posso guardar esta nota em ${line(a.category)}`
    + (a.day ? `, no dia ${date(a.day)}?` : '?')
    + `\n*${line(a.title)}*\n${a.text}\nAssuntos: ${[a.topics].flat().map(line).join(', ')}`],
  note_update: ['note_id', 'append,category,text,title,topics', (a, target) =>
    `✏️ Posso alterar a nota #${line(a.note_id)}?\n` + (target ? `*${line(target)}*` : 'Ela não existe mais.')
    + (a.title ? `\nNovo título: ${line(a.title)}` : '')
    + (a.category ? `\nNova categoria: ${line(a.category)}` : '')
    + (a.topics ? `\nAssuntos: ${[a.topics].flat().map(line).join(', ')}` : '')
    + (a.text ? `\nNovo texto:\n${a.text}` : '')
    + (a.append ? `\nAcrescentar ao fim:\n${a.append}` : '')],
  note_delete: ['note_id', '', (a, target) => `🗑️ Posso apagar a nota #${line(a.note_id)}?\n`
    + (target ? `*${line(target)}*` : 'Ela não existe mais.')],
  note_category_create: ['name', '', a => `🗂️ Posso criar esta categoria no seu diário?\n*${line(a.name)}*`],
  document_save: ['asset_id', '', (a, target) => '📄 Posso guardar este arquivo nos seus documentos?\n'
    + (target ? `*${line(target)}*` : `Arquivo ${line(a.asset_id)}`)],
  task_create: ['title', 'depends_on,due,expected_result,goal_id,kind,priority,rule', a => (a.kind === 'agent'
    ? '🤖 Posso agendar este trabalho? Eu faço sozinho, no horário.' : '⏰ Posso criar este lembrete?')
    + `\n*${line(a.title)}*${a.rule ? '' : '\nQuando: sem data'}${taskDetails(a)}`],
  task_update: ['task_id', 'depends_on,due,expected_result,goal_id,priority,rule,status,title', (a, target) =>
    `✏️ Posso alterar a tarefa #${line(a.task_id)}?\n` + (target ? `*${line(target)}*` : 'Ela não está mais aberta.')
    + (a.title ? `\nNovo título: ${line(a.title)}` : '') + taskDetails(a)],
  task_cancel: ['task_id', '', (a, target) => `🗑️ Posso cancelar a tarefa #${line(a.task_id)}?\n`
    + (target ? `*${line(target)}*` : 'Ela não está mais aberta.')],
  goal_create: ['horizon,title', 'target', a => `🎯 Posso criar este objetivo?\n*${line(a.title)}*`
    + `\nHorizonte: ${HORIZON[a.horizon] ?? line(a.horizon)}` + (a.target ? `\nData-alvo: ${date(a.target)}` : '')],
  goal_update: ['goal_id', 'blocker,progress,status,target,title', (a, target) =>
    `✏️ Posso alterar o objetivo #${line(a.goal_id)}?\n` + (target ? `*${line(target)}*` : 'Ele não está mais ativo.')
    + (a.title ? `\nNovo título: ${line(a.title)}` : '')
    + ((a.progress ?? null) === null ? '' : `\nProgresso: ${line(a.progress)}%`)
    + ((a.blocker ?? null) === null ? '' : `\nImpedimento: ${line(a.blocker) || 'nenhum'}`)
    + (a.status ? `\nSituação: ${GOAL_STATE[a.status] ?? line(a.status)}` : '')
    + (a.target ? `\nData-alvo: ${date(a.target)}` : '')],
  email_reply_draft: ['body,message_id,sender,subject', '', a =>
    `✉️ Posso criar este rascunho de resposta? Ele não será enviado.\n${mail(a)}\n\n${a.body}`],
  email_flag: ['flagged,message_id,sender,subject', '', a =>
    `🚩 Posso ${a.flagged ? 'sinalizar este' : 'tirar a sinalização deste'} e-mail?\n${mail(a)}`],
  email_move: ['folder,message_id,sender,subject', '', a =>
    `📂 Posso mover este e-mail para *${line(a.folder)}*?\n${mail(a)}`],
  email_draft: ['body,recipient,subject', '', a => '✉️ Posso criar este rascunho? Ele não será enviado.\n'
    + `Para: ${line(a.recipient)}\nAssunto: ${line(a.subject)}\n\n${a.body}`],
};
// The gateway converts types before running ("false" becomes false, 0 a date), so the friendly
// layout needs real booleans and numbers, and no empty value besides the two that mean something.
const NUMBERS = ['task_id', 'goal_id', 'note_id', 'fact_id', 'item_id', 'replaces', 'depends_on'];
const REPEAT_KEYS = ['count', 'days', 'frequency', 'interval', 'until'];
const EMPTY = { blocker: '', progress: 0 };
const expected = ([key, value]) => {
  if (value === null || value === EMPTY[key]) return true;
  if (key === 'series' || key === 'flagged') return typeof value === 'boolean';
  if (NUMBERS.includes(key)) return Number.isInteger(value);
  if (key === 'recurrence') return Object.entries(value).every(item => REPEAT_KEYS.includes(item[0]) && expected(item));
  return Boolean(value) && value !== true;
};
// Only a known argument set gets the friendly layout; anything else shows every value as JSON.
const describe = ({ tool, arguments: args, target }) => {
  const [required = '', optional = '', text] = DESCRIBE[tool] ?? [];
  const needed = required.split(','), known = [...needed, ...optional.split(',')];
  if (text && needed.every(key => (args[key] ?? null) !== null) && Object.keys(args).every(key => known.includes(key))
      && Object.entries(args).every(expected)) {
    return text(args, target);
  }
  return `Posso executar *${tool}*?\n` + Object.entries(args).map(([key, value]) => `${key}: ${JSON.stringify(value)}`).join('\n');
};

export async function incoming(message, owner, resolveLid) {
  const key = message.key;
  if (!key || key.fromMe || key.participant || typeof key.id !== 'string' || !key.id
      || key.id.length > 200) return;
  const chat = normalize(key.remoteJid);
  let phone = chat;
  if (chat.endsWith(LID)) {
    phone = normalize(key.remoteJidAlt);
    if (!phone.endsWith(PHONE)) phone = normalize(await resolveLid(chat));
  }
  if (!phone.endsWith(PHONE) || phone !== owner + PHONE) return;
  const content = normalizeMessageContent(message.message);
  if (content?.audioMessage) return { id: key.id, chat, text: '', audio: message };
  const quoted = quotedMessage(content, chat);
  const forwarded = Object.values(content ?? {}).some(part => part?.contextInfo?.isForwarded);
  const media = mediaMessage(content);
  // Without a caption there are no words from someone else, only a file, like any other the owner sends.
  if (media) return { id: key.id, chat, text: media.caption ?? '', media: { ...media, message }, quoted,
    forwarded: forwarded && Boolean(media.caption) };
  const text = content?.conversation ?? content?.extendedTextMessage?.text;
  if (typeof text !== 'string' || !text.trim()) {
    return UNOPENED.some(kind => content?.[kind]) ? { id: key.id, chat, text: '', unopened: true } : undefined;
  }
  return { id: key.id, chat, text: text.trim(), quoted, forwarded };
}

// The message the owner replied to: id, text and its file, if it has one.
function quotedMessage(content, chat) {
  const info = Object.values(content ?? {}).find(part => part?.contextInfo?.quotedMessage)?.contextInfo;
  if (typeof info?.stanzaId !== 'string') return;
  const message = normalizeMessageContent(info.quotedMessage);
  const media = mediaMessage(message);
  const text = message?.conversation ?? message?.extendedTextMessage?.text ?? media?.caption;
  return { id: info.stanzaId, text: text || '',
    ...(media ? { media: { ...media, message: { key: { remoteJid: chat, id: info.stanzaId }, message } } } : {}) };
}

function mediaMessage(content) {
  if (content?.imageMessage) {
    const item = content.imageMessage;
    return { kind: 'image', mimetype: item.mimetype || 'image/jpeg', fileName: 'received-image',
      caption: item.caption || '' };
  }
  if (content?.videoMessage) {
    const item = content.videoMessage;
    return { kind: item.gifPlayback ? 'gif' : 'video', mimetype: item.mimetype || 'video/mp4',
      fileName: item.gifPlayback ? 'received.gif' : 'received.mp4', caption: item.caption || '' };
  }
  if (content?.stickerMessage) {
    const item = content.stickerMessage;
    return { kind: 'sticker', mimetype: item.mimetype || 'image/webp', fileName: 'received.webp', caption: '' };
  }
  if (content?.documentMessage && /^(image|video)\//.test(content.documentMessage.mimetype || '')) {
    const item = content.documentMessage;
    return { kind: item.mimetype.startsWith('video/') ? 'video' : 'image', mimetype: item.mimetype,
      fileName: item.fileName || 'received-media', caption: item.caption || '' };
  }
  // PDFs and text files go to the document pipeline through the document_save tool.
  const mimetype = (content?.documentMessage?.mimetype || '').split(';')[0].trim().toLowerCase();
  if (DOCUMENT_TYPES.has(mimetype)) {
    const item = content.documentMessage;
    return { kind: 'document', mimetype, fileName: item.fileName || 'documento', caption: item.caption || '' };
  }
}

// The sender's app writes the type, and it goes into the prompt: only known ones do.
const SHOWN_TYPES = new Set([...DOCUMENT_TYPES, 'image/jpeg', 'image/png', 'image/webp', 'image/gif', 'image/heic', 'video/mp4']);

export class Gateway {
  constructor(settings, fetcher = fetch) { this.settings = settings; this.fetcher = fetcher; }

  async request(path, body) {
    const response = await this.fetcher(this.settings.url + '/api/v1' + path, {
      method: body === undefined ? 'GET' : 'POST',
      headers: {
        Authorization: `Bearer ${this.settings.token}`,
        ...(Buffer.isBuffer(body) ? { 'Content-Type': 'audio/wav', 'X-Neoson-Activation': 'explicit' }
          : { 'Content-Type': 'application/json' }),
      },
      body: body === undefined || Buffer.isBuffer(body) ? body : JSON.stringify(body),
      signal: AbortSignal.timeout(150_000), redirect: 'error',
    });
    if (!response.ok) {
      // Only status and the speech code leave here, never request or response text.
      let code;
      try { code = (await response.json()).message; } catch { /* not JSON */ }
      throw Object.assign(new Error('gateway_request_failed'),
        { status: response.status, ...(typeof code === 'string' ? { code } : {}) });
    }
    return response.json();
  }

  async upload(data, metadata) {
    const response = await this.fetcher(this.settings.url + '/api/v1/media/assets', {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${this.settings.token}`,
        'Content-Type': metadata.mimetype,
        'X-Neoson-Mime': metadata.mimetype,
        // Header values must be ASCII; the name only keeps the extension useful.
        'X-Neoson-Name': String(metadata.fileName).replace(/[^\x20-\x7e]/g, '_'),
        'X-Neoson-Source': 'whatsapp',
      },
      body: data,
      signal: AbortSignal.timeout(150_000), redirect: 'error',
    });
    if (!response.ok) throw Object.assign(new Error('media_upload_failed'), { status: response.status });
    return response.json();
  }

  async downloadMedia(id) {
    const response = await this.fetcher(this.settings.url + '/api/v1/media/assets/' + id, {
      method: 'GET', headers: { Authorization: `Bearer ${this.settings.token}` },
      signal: AbortSignal.timeout(150_000), redirect: 'error',
    });
    if (!response.ok) throw Object.assign(new Error('media_download_failed'), { status: response.status });
    return {
      data: Buffer.from(await response.arrayBuffer()),
      kind: response.headers.get('x-neoson-media-kind'),
      mimeType: response.headers.get('content-type')?.split(';', 1)[0],
    };
  }
}

export class Bridge {
  constructor({ owner, store, gateway, send, media, presence = async () => {},
    notify = () => {}, debug = () => {} }) {
    Object.assign(this, { owner, store, gateway, send, media, presence, notify, debug });
    // Audio lives in memory only, keyed by message id, and is dropped once used.
    this.pending = new Map();
    this.written = new Map(); // When the owner sent each queued message, in WhatsApp seconds.
    this.voice = new Map();
    this.online = false;
    this.running = undefined;
    this.polling = false;
    this.lastMedia = [];
    this.quoted = undefined; // What the latest request quoted: the gateway does not keep it.
  }

  async accept(event, resolveLid) {
    if (event.type !== 'notify' && event.type !== 'append') return;
    for (const message of event.messages) {
      // Baileys delivers what arrived while the bridge was down as 'append'; only recent ones still deserve a reply.
      if (event.type === 'append' && Date.now() / 1000 - toNumber(message.messageTimestamp) > RECENT_APPEND_SECONDS) continue;
      const item = await incoming(message, this.owner, resolveLid);
      if (!item) continue;
      if (item.unopened) { this.tell(item, CANNOT_OPEN); continue; }
      if (item.media?.message) {
        try {
          const data = await this.media.download(item.media.message);
          item.media = await this.media.save(data, item.media);
        } catch { this.notify('media_download_failed'); this.tell(item, NOT_DOWNLOADED); continue; }
      }
      if (item.quoted) await this.openQuoted(item);
      if (!this.store.enqueue(this.owner, item)) continue;
      this.written.set(item.id, toNumber(message.messageTimestamp) || 0);
      if (item.audio) this.pending.set(item.id, item.audio);
    }
    return this.drain();
  }

  // Answered by the bridge itself, without the model.
  tell({ id, chat }, text) { this.store.deliver(this.owner, { id, chat, text }, replyId()); }

  // A quoted file becomes the attachment of a reply that has none; the question survives without it.
  async openQuoted(item) {
    const { id, text, media } = item.quoted;
    let words = text || this.store.reply(this.owner, id) || '';
    if (media && !item.media) {
      try { item.media = await this.media.save(await this.media.download(media.message), media); } catch {
        this.notify('media_download_failed');
        words = '(arquivo que não está mais disponível)';
      }
    }
    item.quoted = { id, text: [...words].slice(0, 4000).join('') };
  }

  // Proactive messages: claim the due ones, keep each in the inbox, then ack so the gateway
  // records it in the conversation. A repeated claim reuses the same inbox id, never resending.
  async notifications() {
    if (!this.online || this.polling) return;
    this.polling = true;
    try {
      const batch = await this.gateway.request('/notifications/claim', { protocol_version: 1, channel: 'whatsapp' });
      if (!Array.isArray(batch?.items)) throw new Error('invalid_gateway_response');
      for (const item of batch.items) {
        if (!isUuid(item.id) || typeof item.text !== 'string' || !item.text.trim() || item.text.length > 60_000) {
          throw new Error('invalid_notification');
        }
        const id = 'notification-' + item.id.toLowerCase();
        if (this.store.deliver(this.owner, { id, chat: this.owner + PHONE, text: item.text },
          replyId())) {
          // A reply like "ok" to the reminder must not approve an earlier pending action.
          this.store.awaiting(this.owner, null);
        }
        const session = this.store.session(this.owner);
        const acked = await this.gateway.request(`/notifications/${item.id}/ack`,
          { protocol_version: 1, ...(session ? { session_id: session } : {}) });
        if (!isUuid(acked?.session_id)) throw new Error('invalid_gateway_response');
        this.store.session(this.owner, acked.session_id);
      }
    } finally { this.polling = false; }
    return this.drain();
  }

  drain() {
    if (!this.running) {
      this.running = this.process().finally(() => { this.running = undefined; });
    }
    return this.running;
  }

  async process() {
    let item;
    while (this.online && (item = this.store.next(this.owner))) {
      let stage = 'processing';
      let stopPresence = async () => {};
      try {
        let outputs = [], refused = false;
        if (item.state === 'queued') {
          this.store.mark(this.owner, item.id, 'working');
          stopPresence = this.schedulePresence(
            item.chat,
            item.text === '' && !item.media ? 'recording' : 'composing',
          );
          const saved = !item.media && !item.quoted && RESEND_MEDIA.test(item.text)
            ? this.store.lastMedia(this.owner)
            : undefined;
          if (saved) {
            outputs = saved.outputs;
          } else if (item.media) {
            stage = 'upload_input';
            const data = await this.media.read(item.media.path);
            const uploaded = await this.beforeModel(() => this.gateway.upload(data, item.media));
            if (uploaded) item.media.asset_id = uploaded.id;
            else refused = true;
          }
          let reply;
          if (saved) {
            reply = 'Aqui está a figurinha.';
          } else if (refused) {
            this.store.awaiting(this.owner, null);
            reply = REFUSED;
          } else {
            stage = 'gateway_reply';
            reply = item.text === '' && !item.media
              ? await this.answerVoice(item.id)
              : await this.answer(item.text || 'Recebi um arquivo de mídia.', item.media ? [item.media] : [], item.id,
                item.quoted, item.forwarded);
          }
          if (!saved) {
            outputs = this.lastMedia.splice(0);
            if (outputs.length) this.store.saveMedia(
              this.owner,
              item.chat,
              outputs.map(output => ({ id: output.id, kind: output.kind })),
            );
          }
          this.written.delete(item.id);
          this.store.ready(this.owner, item.id, reply, replyId());
          item = this.store.next(this.owner);
        }
        await stopPresence();
        if (!this.online) return;
        // The bridge's own message may go out after a preview: an "ok" to it must not approve the action.
        if (item.reply === item.text) this.store.awaiting(this.owner, null);
        // Once sending starts, delivery may be uncertain; never send again automatically.
        this.store.mark(this.owner, item.id, 'working');
        const spoken = this.voice.get(item.id);
        this.voice.delete(item.id);
        // One inbound request can produce a reply plus several media messages.
        // Reusing the reply id for every send makes WhatsApp discard later
        // messages as duplicates.
        let firstOutbound = true;
        const send = content => {
          const messageId = firstOutbound ? item.reply_id : undefined;
          firstOutbound = false;
          return this.send(item.chat, content, messageId);
        };
        if (spoken) {
          stage = 'send_voice';
          await send({ audio: spoken.audio, mimetype: 'audio/ogg; codecs=opus', ptt: true, seconds: spoken.seconds });
        } else if (item.reply) {
          stage = 'send_text';
          await send({ text: item.reply, linkPreview: null });
        }
        this.previewSent(item.reply_id);
        for (const output of outputs) {
          stage = `download_output:${output.kind}`;
          const downloaded = await this.gateway.downloadMedia(output.id);
          const content = downloaded.kind === 'animated_sticker'
            ? { sticker: downloaded.data, mimetype: 'image/webp', isAnimated: true }
            : downloaded.kind === 'sticker'
              ? { sticker: downloaded.data, mimetype: 'image/webp', isAnimated: false }
              : downloaded.kind === 'video'
                ? { video: downloaded.data, mimetype: downloaded.mimeType || 'video/mp4', gifPlayback: true }
                : { image: downloaded.data, mimetype: downloaded.mimeType || 'image/png' };
          stage = `send_output:${downloaded.kind}`;
          await send(content);
        }
        this.store.mark(this.owner, item.id, 'sent');
      } catch (error) {
        await stopPresence();
        this.pending.delete(item.id); this.voice.delete(item.id); this.written.delete(item.id);
        // No reply yet: the loop sends this notice once. An attempted send is never repeated.
        if (item.reply) {
          // The owner may never have seen this preview.
          if (this.newPreview) this.store.awaiting(this.owner, null);
          this.newPreview = false;
          this.store.mark(this.owner, item.id, 'uncertain');
        } else {
          // An "ok" to this notice must not approve an earlier pending action.
          this.store.awaiting(this.owner, null);
          this.store.ready(this.owner, item.id, UNFINISHED, replyId());
        }
        this.debug({
          error: error instanceof Error ? error.name : 'unknown_error',
          stage,
        });
        this.notify('request_uncertain');
      }
    }
  }

  schedulePresence(chat, state) {
    let active = true;
    let sent = false;
    let inFlight = Promise.resolve();
    const update = next => {
      inFlight = Promise.resolve().then(() => this.presence(chat, next)).catch(() => {});
      return inFlight;
    };
    const timer = setTimeout(() => {
      if (active) {
        sent = true;
        void update(state);
      }
    }, PRESENCE_DELAY_MS);
    return async () => {
      if (!active) return;
      active = false;
      clearTimeout(timer);
      if (sent) {
        await inFlight;
        await update('paused');
      }
    };
  }

  previewSent(id) {
    if (this.newPreview) {
      this.shown = { id, arrival: this.store.arrival(this.owner), at: Math.floor(Date.now() / 1000) };
    }
    this.newPreview = false;
  }

  // Written before the owner could read the preview: already here when it went out, or late to arrive.
  beforePreview(id) {
    if (id === undefined) return false;
    return !this.shown || this.store.arrival(this.owner, id) <= this.shown.arrival
      || (this.written.get(id) ?? 0) <= this.shown.at;
  }

  async answer(text, media = [], id = undefined, quoted = undefined, forwarded = undefined) {
    if (text.length > 8000) return 'Envie até 8.000 caracteres por mensagem.';
    const awaiting = this.store.awaiting(this.owner);
    const tool = awaiting?.length === 1 ? this.store.action(this.owner, awaiting[0])?.tool : undefined;
    // Neither a caption, a forwarded text nor a reply to another message answers the preview: all reach the model.
    const aside = media.length || forwarded || (quoted && quoted.id !== this.shown?.id);
    const verb = aside ? undefined : verbOf(text, tool);
    const picks = awaiting?.length > 1 && !aside ? picksOf(text) : undefined;
    // Quoting the preview proves that the owner saw it.
    if (awaiting && (verb || picks) && !quoted && this.beforePreview(id)) {
      return 'Esta resposta chegou antes da prévia. Confira a prévia e responda de novo.';
    }
    if (picks || (awaiting?.length > 1 && verb)) {
      if (!picks?.verb || picks.numbers.some(number => !awaiting[number - 1])) {
        return `${BY_NUMBER} ${waiting(awaiting)}`;
      }
      const replies = [];
      const [any] = awaiting.filter(Boolean);
      let left;
      for (const number of picks.numbers) {
        replies.push(`${number}. ${await this.decide(picks.verb, awaiting[number - 1])}`);
        // A notice delivered meanwhile cancelled the shortcut: never bring it back.
        const live = JSON.stringify(this.store.awaiting(this.owner)) === JSON.stringify(awaiting);
        awaiting[number - 1] = null; // The other numbers keep their meaning.
        left = live && awaiting.some(Boolean) ? awaiting : undefined;
        if (live) this.store.awaiting(this.owner, left ?? null);
      }
      return left ? replies.concat(waiting(left)).join('\n') : this.finish(any, replies.join('\n'));
    }
    if (awaiting && verb) {
      const reply = await this.decide(verb, awaiting[0]);
      this.store.awaiting(this.owner, null);
      return verb === 'aprovar' ? this.finish(awaiting[0], reply) : reply;
    }
    this.store.awaiting(this.owner, null);
    if (/^\/(aprovar|negar)(?:\s|$)/i.test(text)) {
      const command = new RegExp(`^/(aprovar|negar) (${uuid})$`, 'i').exec(text);
      if (!command) return 'Use /aprovar ID ou /negar ID da ação apresentada.';
      const [verb, action] = [command[1].toLowerCase(), command[2].toLowerCase()];
      const reply = await this.decide(verb, action);
      return verb === 'aprovar' ? this.finish(action, reply) : reply;
    }
    const session = this.store.session(this.owner);
    const note = media.length
      ? `${text}\n\n[Anexo do WhatsApp: ${media.map(item => `asset_id=${item.asset_id} (${SHOWN_TYPES.has(item.mimetype) ? item.mimetype : item.kind})`).join(', ')}]`
      : text;
    this.quoted = quoted?.text;
    const response = await this.gateway.request('/messages', {
      protocol_version: 1, channel: 'whatsapp', text: note, ...(session ? { session_id: session } : {}),
      ...(quoted?.text ? { quoted: quoted.text } : {}), ...(forwarded ? { forwarded: true } : {}),
    });
    const reply = await this.settle(response);
    // The model may choose to answer a typed message by voice.
    if (id !== undefined) await this.keepVoice(id, response);
    return reply;
  }

  async answerVoice(id) {
    const message = this.pending.get(id);
    this.pending.delete(id);
    const audio = normalizeMessageContent(message?.message)?.audioMessage;
    if (!audio) return HEARD_NOT;
    if (Number(audio.seconds) > 180 || Number(audio.fileLength) > 5 * 1024 * 1024) {
      return 'Mande áudios de até 3 minutos.';
    }
    let wav;
    try { wav = await this.media.toWav(await this.media.download(message)); } catch { return HEARD_NOT; }
    const awaiting = this.store.awaiting(this.owner);
    const forwarded = audio.contextInfo?.isForwarded;
    if (awaiting || forwarded) {
      const spoken = await this.beforeModel(() => this.gateway.request('/voice/transcriptions', wav));
      if (!spoken) return HEARD_NOT;
      if (typeof spoken.text !== 'string') throw new Error('invalid_gateway_response');
      // Someone else is speaking: it goes as a forwarded text, never as the owner's voice.
      if (forwarded) return spoken.text.trim() ? this.answer(spoken.text, [], id, undefined, true) : HEARD_NOT;
      // Approval is typed only: a spoken yes/no never decides, and the preview stays pending.
      if (verbOf(spoken.text) || picksOf(spoken.text)?.verb) {
        return awaiting.length > 1 ? `Para responder às ações, digite. ${BY_NUMBER}`
          : 'Para responder à ação, digite *sim* ou *não*.';
      }
      this.store.awaiting(this.owner, null);
    }
    const session = this.store.session(this.owner);
    const query = session ? `?session_id=${session}` : '';
    this.quoted = undefined;
    const response = await this.beforeModel(() => this.gateway.request('/voice/notes' + query, wav));
    if (!response) return HEARD_NOT;
    const reply = await this.settle(response);
    await this.keepVoice(id, response);
    return reply;
  }

  async keepVoice(id, response) {
    if (response.status === 'completed' && typeof response.audio_base64 === 'string' && response.audio_base64
        // Baileys writes the reply to /tmp to measure it when seconds is missing, so require it.
        && Number.isFinite(response.audio_seconds) && response.audio_seconds > 0
        && response.text.length <= 60_000) {
      try {
        const opus = await this.media.toVoice(Buffer.from(response.audio_base64, 'base64'));
        this.voice.set(id, { audio: opus, seconds: Math.ceil(response.audio_seconds) });
      } catch { /* the text reply goes instead */ }
    }
  }

  // Failures known to happen before any model run get a plain reply about the audio or the file.
  async beforeModel(call) {
    try { return await call(); } catch (error) {
      if ([413, 415, 422].includes(error.status) || (error.status === 503 && HEARING.has(error.code))) {
        return;
      }
      throw error;
    }
  }

  async settle(response) {
    if (!isUuid(response.session_id) || !isUuid(response.run_id) || typeof response.text !== 'string'
        || !['completed', 'needs_approval', 'failed'].includes(response.status)) {
      throw new Error('invalid_gateway_response');
    }
    this.store.session(this.owner, response.session_id);
    this.lastMedia = Array.isArray(response.media) ? response.media : [];
    if (response.status !== 'needs_approval') {
      if (response.text.length > 60_000) return 'A resposta é grande demais. Peça uma resposta mais curta.';
      return whatsappText(response.text || 'Não consegui concluir o pedido.');
    }
    const actions = await this.gateway.request(`/runs/${response.run_id}/actions`);
    if (!Array.isArray(actions) || actions.length === 0) throw new Error('missing_actions');
    const several = actions.length > 1;
    const previews = actions.map((action, index) => {
      if (!isUuid(action.id) || action.session_id !== response.session_id || action.run_id !== response.run_id
          || action.state !== 'pending' || typeof action.fingerprint !== 'string' || !action.fingerprint
          || typeof action.tool !== 'string' || !Number.isFinite(Date.parse(action.expires_at))) {
        throw new Error('invalid_action');
      }
      // Quoted, so free text (a note, an e-mail) cannot pass for another numbered action.
      return several ? `*${index + 1}.* ` + describe(action).replace(/\r\n|[\n\v\f\r\x85\u2028\u2029]/g, '\n> ')
        : describe(action);
    });
    const until = hour(Math.min(...actions.map(action => Date.parse(action.expires_at))));
    const reply = previews.join('\n\n')
      + `\n\n${several ? `São ${actions.length} ações. ${BY_NUMBER}` : 'Responda *sim* ou *não*.'} Vale até ${until}.`;
    // Never offer commands for a preview truncated by the transport.
    if (reply.length > 60_000) return 'A ação é grande demais para revisão pelo WhatsApp. Revise na tela do NeoSon.';
    for (const action of actions) this.store.saveAction(this.owner, action);
    this.store.awaiting(this.owner, actions.map(action => action.id));
    this.newPreview = true;
    return reply;
  }

  // An approval runs only that action: the model still has to do the rest of the request.
  async finish(id, reply) {
    // Never go on with a request made in another conversation.
    if (!this.store.action(this.owner, id)) return reply;
    try {
      const response = await this.gateway.request(`/actions/${id}/finish`,
        this.quoted ? { quoted: this.quoted } : {});
      return response.text === '' ? reply : `${reply}\n\n${await this.settle(response)}`;
    } catch (error) {
      // Not approved, still waiting for another answer, or the conversation has moved on.
      return [404, 409].includes(error.status) ? reply : `${reply}\n\n${NOT_CONTINUED}`;
    }
  }

  async decide(verb, id) {
    const preview = this.store.action(this.owner, id);
    if (!preview) return 'Ação não apresentada nesta conversa. Faça o pedido novamente.';
    const current = await this.gateway.request(`/actions/${preview.id}`);
    if (current.fingerprint !== preview.fingerprint || current.run_id !== preview.run_id
        || current.session_id !== preview.session_id || current.tool !== preview.tool
        || !Number.isFinite(Date.parse(current.expires_at)) || Date.parse(current.expires_at) <= Date.now()) {
      return 'A ação mudou ou expirou. Faça o pedido novamente.';
    }
    if (!['pending', 'approved'].includes(current.state)) return `A ação já está no estado: ${current.state}.`;
    const approve = verb === 'aprovar';
    if (current.state === 'pending' || !approve) {
      const decision = await this.gateway.request(`/actions/${preview.id}/decision`, { approve });
      if (decision.state !== (approve ? 'approved' : 'denied')) throw new Error('invalid_decision');
    }
    if (!approve) return 'Ação recusada.';
    // 409: the gateway restarted with other tools or permissions after showing the preview.
    const result = await this.gateway.request(`/actions/${preview.id}/resume`, {}).catch(error => {
      if (error.status !== 409) throw error;
      return this.gateway.request(`/actions/${preview.id}`);
    });
    if (result.state === 'invalid') return 'A ação mudou ou expirou. Faça o pedido novamente.';
    // A tool that refuses ("that time is past") also completes: only its own words tell.
    if (typeof result.result === 'string' && result.result) return whatsappText(result.result.slice(0, 4000));
    return result.state === 'completed' ? 'Ação executada.'
      : 'Não sei se a ação foi concluída. Confira antes de pedir de novo.';
  }
}
