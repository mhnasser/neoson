import { randomBytes } from 'node:crypto';
import { normalizeMessageContent } from '@whiskeysockets/baileys';

const PHONE = '@s.whatsapp.net';
const LID = '@lid';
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
const hour = iso => new Date(iso).toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' });
const day = iso => new Date(iso).toLocaleDateString('pt-BR', { weekday: 'long', day: '2-digit', month: '2-digit' });
// Single-line fields must not forge extra preview lines.
const line = value => String(value).replace(/\s+/g, ' ');
const DESCRIBE = {
  calendar_create: ['end,start,title', a => `📅 Posso criar este compromisso?\n*${line(a.title)}*\n`
    + `${day(a.start)}, das ${hour(a.start)} às `
    + (day(a.end) === day(a.start) ? hour(a.end) : `${day(a.end)}, ${hour(a.end)}`)],
  email_draft: ['body,recipient,subject', a => '✉️ Posso criar este rascunho? Ele não será enviado.\n'
    + `Para: ${line(a.recipient)}\nAssunto: ${line(a.subject)}\n\n${a.body}`],
};
// Only an exact argument set gets the friendly layout; anything else shows every value as JSON.
const describe = ({ tool, arguments: args }) => {
  const [keys, text] = DESCRIBE[tool] ?? [];
  if (keys === Object.keys(args).sort().join()) return text(args);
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
  const text = content?.conversation ?? content?.extendedTextMessage?.text;
  if (typeof text !== 'string' || !text.trim()) return;
  return { id: key.id, chat, text: text.trim() };
}

export class Gateway {
  constructor(settings, fetcher = fetch) { this.settings = settings; this.fetcher = fetcher; }

  async request(path, body) {
    const response = await this.fetcher(this.settings.url + '/api/v1' + path, {
      method: body === undefined ? 'GET' : 'POST',
      headers: { Authorization: `Bearer ${this.settings.token}`, 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: AbortSignal.timeout(120_000), redirect: 'error',
    });
    if (!response.ok) throw new Error('gateway_request_failed');
    return response.json();
  }
}

export class Bridge {
  constructor({ owner, store, gateway, send, notify = () => {} }) {
    Object.assign(this, { owner, store, gateway, send, notify });
    this.online = false;
    this.running = undefined;
  }

  async accept(event, resolveLid) {
    if (event.type !== 'notify') return;
    for (const message of event.messages) {
      const item = await incoming(message, this.owner, resolveLid);
      if (item) this.store.enqueue(this.owner, item);
    }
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
      try {
        if (item.state === 'queued') {
          this.store.mark(this.owner, item.id, 'working');
          const reply = await this.answer(item.text);
          this.store.ready(this.owner, item.id, reply, '3EB0' + randomBytes(16).toString('hex').toUpperCase());
          item = this.store.next(this.owner);
        }
        if (!this.online) return;
        // Once sending starts, delivery may be uncertain; never send again automatically.
        this.store.mark(this.owner, item.id, 'working');
        await this.send(item.chat, item.reply, item.reply_id);
        this.store.mark(this.owner, item.id, 'sent');
      } catch {
        this.store.mark(this.owner, item.id, 'uncertain');
        this.notify('request_uncertain');
      }
    }
  }

  async answer(text) {
    if (text.length > 8000) return 'Envie até 8.000 caracteres por mensagem.';
    const awaiting = this.store.awaiting(this.owner), verb = SHORT[plain(text)];
    if (awaiting && verb) {
      if (awaiting.length > 1) return 'Há mais de uma ação. Use /aprovar ID ou /negar ID.';
      const reply = await this.decide(verb, awaiting[0]);
      this.store.awaiting(this.owner, null);
      return reply;
    }
    this.store.awaiting(this.owner, null);
    if (/^\/(aprovar|negar)(?:\s|$)/i.test(text)) {
      const command = new RegExp(`^/(aprovar|negar) (${uuid})$`, 'i').exec(text);
      if (!command) return 'Use /aprovar ID ou /negar ID da ação apresentada.';
      return this.decide(command[1].toLowerCase(), command[2].toLowerCase());
    }
    const session = this.store.session(this.owner);
    const response = await this.gateway.request('/messages', {
      protocol_version: 1, text, ...(session ? { session_id: session } : {}),
    });
    if (!isUuid(response.session_id) || !isUuid(response.run_id) || typeof response.text !== 'string'
        || !['completed', 'needs_approval', 'failed'].includes(response.status)) {
      throw new Error('invalid_gateway_response');
    }
    this.store.session(this.owner, response.session_id);
    if (response.status !== 'needs_approval') {
      if (response.text.length > 60_000) return 'A resposta é grande demais. Peça uma resposta mais curta.';
      return (response.text || 'Não consegui concluir o pedido.').replace(/\*\*(.+?)\*\*/g, '*$1*');
    }
    const actions = await this.gateway.request(`/runs/${response.run_id}/actions`);
    if (!Array.isArray(actions) || actions.length === 0) throw new Error('missing_actions');
    const previews = actions.map(action => {
      if (!isUuid(action.id) || action.session_id !== response.session_id || action.run_id !== response.run_id
          || action.state !== 'pending' || typeof action.fingerprint !== 'string' || !action.fingerprint
          || typeof action.tool !== 'string' || !Number.isFinite(Date.parse(action.expires_at))) {
        throw new Error('invalid_action');
      }
      return describe(action) + '\n\n' + (actions.length === 1
        ? `Responda *sim* ou *não*. Vale até ${hour(action.expires_at)}.`
        : `Para autorizar: /aprovar ${action.id}\nPara recusar: /negar ${action.id}\nVale até ${hour(action.expires_at)}.`);
    });
    const reply = previews.join('\n\n');
    // Never offer commands for a preview truncated by the transport.
    if (reply.length > 60_000) return 'A ação é grande demais para revisão pelo WhatsApp. Revise na tela do NeoSon.';
    for (const action of actions) this.store.saveAction(this.owner, action);
    this.store.awaiting(this.owner, actions.map(action => action.id));
    return reply;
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
    const result = await this.gateway.request(`/actions/${preview.id}/resume`, {});
    return result.state === 'completed' ? 'Ação executada.' : `Estado da ação: ${result.state}.`;
  }
}
