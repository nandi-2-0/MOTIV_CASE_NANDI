// Клиент стенда Мотива: вход (по образцу S-02), профиль, база знаний, действия с услугами.
// Адрес и доступ команды задаются при сборке: REACT_APP_STAND_URL, REACT_APP_CLIENT_ID, REACT_APP_CLIENT_SECRET.
// В локальном Compose стенд часто за /api; в проде — https://hackathon.motivtelecom.ru.
// Токен абонента можно передать в адресе, как в WebView приложения: ?token=<access_token>

const RAW_URL = process.env.REACT_APP_STAND_URL;
export const STAND_URL = (RAW_URL === undefined ? 'http://localhost:8080' : RAW_URL).replace(/\/$/, '');
// Обращения живут на бэкенде агента (/appeals), не на стенде Мотива.
const AGENT_RAW = (process.env.REACT_APP_AGENT_URL || '').replace(/\/$/, '');
export const AGENT_BASE = AGENT_RAW.replace(/\/chat$/i, '');
const CLIENT_ID = process.env.REACT_APP_CLIENT_ID || 'demo';
const CLIENT_SECRET = process.env.REACT_APP_CLIENT_SECRET || 'demo';
const KEY = 'motiv_stand_session';
const STAND_KEY = 'motiv_stand_url';
const DEMO = process.env.REACT_APP_MOTIV_DEMO === '1';
export const READ_ONLY = process.env.REACT_APP_MOTIV_READ_ONLY === '1';

// Basic из ASCII client_id:client_secret (как curl -u). Не использовать btoa на произвольном Unicode.
function basicAuth(id, secret) {
  const raw = `${id}:${secret}`;
  let bin = '';
  for (let i = 0; i < raw.length; i += 1) bin += String.fromCharCode(raw.charCodeAt(i) & 0xff);
  return `Basic ${btoa(bin)}`;
}

// Ошибка стенда: { status, code, message } — тексты можно показывать абоненту.
export class StandError extends Error {
  constructor(status, body) {
    super((body && body.message) || `Ошибка стенда (${status})`);
    this.status = status;
    this.code = body && body.code;
    this.body = body || {};
  }
}

let session = load();

function load() {
  try {
    // Сменили стенд (хакатон ↔ локальный агент) — старая сессия недействительна.
    const savedStand = window.sessionStorage.getItem(STAND_KEY);
    if (savedStand && savedStand !== STAND_URL) {
      window.sessionStorage.removeItem(KEY);
      window.sessionStorage.setItem(STAND_KEY, STAND_URL);
      return null;
    }
    window.sessionStorage.setItem(STAND_KEY, STAND_URL);
    const urlToken = new URLSearchParams(window.location.search).get('token');
    if (urlToken) return { access_token: urlToken, refresh_token: null, msisdn: msisdnFromJwt(urlToken), fromUrl: true };
    const raw = window.sessionStorage.getItem(KEY);
    return raw ? JSON.parse(raw) : null;
  } catch (e) {
    return null;
  }
}

function save(s) {
  session = s;
  try {
    window.sessionStorage.setItem(STAND_KEY, STAND_URL);
    if (s && !s.fromUrl) window.sessionStorage.setItem(KEY, JSON.stringify(s));
    else if (!s) window.sessionStorage.removeItem(KEY);
  } catch (e) { /* хранилище недоступно — живём в памяти */ }
}

function msisdnFromJwt(t) {
  try {
    const p = JSON.parse(decodeURIComponent(escape(atob(t.split('.')[1].replace(/-/g, '+').replace(/_/g, '/')))));
    return p.subscriber_number;
  } catch (e) {
    return null;
  }
}

export const getSession = () => session;
export const getToken = () => (session ? session.access_token : null);

async function tokenRequest(params) {
  const r = await fetch(`${STAND_URL}/oauth/token`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/x-www-form-urlencoded',
      // READ_ONLY (/api → backend) без Basic; иначе client_id:client_secret (demo или команда)
      ...(!READ_ONLY ? { Authorization: basicAuth(CLIENT_ID, CLIENT_SECRET) } : {}),
    },
    body: new URLSearchParams(params).toString(),
  });
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new StandError(r.status, body);
  return body;
}

export async function login(msisdn, password) {
  const t = await tokenRequest({ grant_type: 'password', username: msisdn, password });
  save({ access_token: t.access_token, refresh_token: t.refresh_token, msisdn: msisdnFromJwt(t.access_token) || msisdn });
  return session;
}

export function logout() {
  const token = getToken();
  save(null);
  if ((DEMO || READ_ONLY) && token) {
    fetch(`${STAND_URL}/session/logout`, { method: 'POST', headers: { Authorization: `Bearer ${token}` } })
      .catch(() => {});
  }
  if (new URLSearchParams(window.location.search).get('token')) window.location.search = '';
}

async function refresh() {
  if (!session || !session.refresh_token) {
    save(null);
    throw new StandError(401, { message: 'Сессия истекла, войдите заново' });
  }
  const previous = session;
  try {
    const t = await tokenRequest({ grant_type: 'refresh_token', refresh_token: previous.refresh_token });
    if (session !== previous) throw new StandError(401, { message: 'Сессия изменилась' });
    save({ ...previous, access_token: t.access_token, refresh_token: t.refresh_token });
  } catch (e) {
    // Чужой/протухший refresh (например, после смены STAND_URL) — только повторный вход.
    save(null);
    throw new StandError(401, { message: (e && e.message) || 'Сессия истекла, войдите заново' });
  }
}

async function call(path, { method = 'GET', body, query, signal } = {}, retried = false) {
  if (!session) throw new StandError(401, { message: 'Нужно войти' });
  const previous = session;
  const qs = query ? '?' + new URLSearchParams(query).toString() : '';
  const r = await fetch(`${STAND_URL}${path}${qs}`, {
    method,
    signal,
    headers: { Authorization: `Bearer ${previous.access_token}`, ...(body ? { 'Content-Type': 'application/json' } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await r.json().catch(() => ({}));
  if (session !== previous) throw new StandError(401, { message: 'Сессия изменилась' });
  if (r.status === 401 && data.code === 10121 && method === 'GET' && !retried) {
    await refresh();
    return call(path, { method, body, query, signal }, true);
  }
  if (!r.ok) throw new StandError(r.status, data);
  return data;
}

// --- методы стенда ---
export const getProfile = () => call('/profile');
/** GET /kb/search?q=&limit= — opts.signal для отмены при debounce. */
export const searchKb = (q, limit = 5, opts = {}) =>
  call('/kb/search', { query: { q, limit }, signal: opts.signal });
export const checkService = (serviceId, action, proposalId) =>
  call('/services/check', { method: 'POST', body: { service_id: serviceId, action,
    ...(DEMO ? { proposal_id: proposalId } : {}) } });
export const confirmService = (queryId, code) =>
  call('/services/confirm', { method: 'POST', body: { query_id: queryId, verify_code: code } });
export const handoff = (payload) => call('/handoff', { method: 'POST', body: payload });
export const resetSubscriber = () => call('/reset', { method: 'POST' });
// Ссылка на пополнение на нужную сумму. Платит человек на странице оплаты, не агент.
export const createPaymentLink = (amount) => call('/payment/link', { method: 'POST', body: { amount } });

/** Запросы к API агента (история обращений), не к STAND_URL. */
async function agentCall(path) {
  if (!session) throw new StandError(401, { message: 'Нужно войти' });
  const base = AGENT_BASE;
  if (!base) {
    throw new StandError(503, { message: 'Не задан REACT_APP_AGENT_URL — обращения доступны через агента' });
  }
  const previous = session;
  const r = await fetch(`${base}${path}`, {
    headers: { Authorization: `Bearer ${previous.access_token}`, Accept: 'application/json' },
  });
  const data = await r.json().catch(() => ({}));
  if (session !== previous) throw new StandError(401, { message: 'Сессия изменилась' });
  if (!r.ok) throw new StandError(r.status, data.detail ? { message: String(data.detail) } : data);
  return data;
}

/** GET /appeals на агенте — список обращений текущего абонента. */
export const listAppeals = () => agentCall('/appeals');
/** GET /appeals/:id на агенте. */
export const getAppeal = (id) => agentCall(`/appeals/${encodeURIComponent(id)}`);

// Ссылки на оплату открываются с токеном абонента во фрагменте (как «телефон абонента»): приложение добавляет его само,
// поэтому агенту токен в ссылку вставлять не нужно.
export function withToken(url) {
  try {
    const base = new URL(STAND_URL ? STAND_URL + '/' : '/', window.location.origin);
    const u = new URL(url, base);
    if (u.origin === base.origin && u.pathname.startsWith(base.pathname + 'pay/') && !u.hash) {
      u.hash = `token=${encodeURIComponent(getToken() || '')}`;
    }
    return u.toString();
  } catch (e) {
    return url;
  }
}

// «Телефон абонента» со входящими SMS — открывается человеком в отдельном окне.
export const phoneUrl = () => `${STAND_URL}/phone#token=${encodeURIComponent(getToken() || '')}`;
