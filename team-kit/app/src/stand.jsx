// Клиент стенда Мотива: вход (по образцу S-02), профиль, база знаний, действия с услугами.
// В Compose /api обслуживает сервер. Доступ команды к официальному стенду хранится на сервере.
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
let sessionIdentity = session ? {} : null;
let pendingRefresh = null;
const sessionListeners = new Set();

export const getSessionIdentity = () => sessionIdentity;
export function subscribeSession(listener) {
  sessionListeners.add(listener);
  return () => sessionListeners.delete(listener);
}

function load() {
  try {
    // Очищаем адрес до обращения к хранилищу и любого раннего возврата.
    const url = new URL(window.location.href);
    if (url.searchParams.has('token')) {
      const urlToken = url.searchParams.get('token');
      url.searchParams.delete('token');
      window.history.replaceState(window.history.state, '', url.pathname + url.search + url.hash);
      try {
        window.sessionStorage.removeItem(KEY);
        window.sessionStorage.setItem(STAND_KEY, STAND_URL);
      } catch (e) { /* хранилище недоступно — токен остаётся в памяти */ }
      return urlToken ? { access_token: urlToken, refresh_token: null, msisdn: msisdnFromJwt(urlToken), fromUrl: true } : null;
    }
    // Сменили стенд (хакатон ↔ локальный агент) — старая сессия недействительна.
    const savedStand = window.sessionStorage.getItem(STAND_KEY);
    if (savedStand && savedStand !== STAND_URL) {
      window.sessionStorage.removeItem(KEY);
      window.sessionStorage.setItem(STAND_KEY, STAND_URL);
      return null;
    }
    window.sessionStorage.setItem(STAND_KEY, STAND_URL);
    const raw = window.sessionStorage.getItem(KEY);
    return raw ? JSON.parse(raw) : null;
  } catch (e) {
    return null;
  }
}

function save(s, { refreshed = false } = {}) {
  session = s;
  try {
    window.sessionStorage.setItem(STAND_KEY, STAND_URL);
    if (s && !s.fromUrl) window.sessionStorage.setItem(KEY, JSON.stringify(s));
    else if (!s) window.sessionStorage.removeItem(KEY);
  } catch (e) { /* хранилище недоступно — живём в памяти */ }
  if (!refreshed) {
    sessionIdentity = s ? {} : null;
    sessionListeners.forEach((listener) => listener());
  }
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
      ...(DEMO && !READ_ONLY ? { Authorization: 'Basic ' + btoa('demo:demo') } : {}),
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

function sessionChanged() {
  return new StandError(401, { message: 'Сессия изменилась' });
}

async function refresh(identity) {
  if (identity !== sessionIdentity) throw sessionChanged();
  if (pendingRefresh?.identity === identity) return pendingRefresh.promise;

  const previous = session;
  if (!previous?.refresh_token) {
    save(null);
    throw new StandError(401, { message: 'Сессия истекла, войдите заново' });
  }
  const task = { identity, promise: null };
  task.promise = (async () => {
    try {
      const t = await tokenRequest({ grant_type: 'refresh_token', refresh_token: previous.refresh_token });
      if (identity !== sessionIdentity) throw sessionChanged();
      if (!t.access_token) throw new StandError(502, { message: 'Стенд не вернул токен сессии' });
      save({ ...previous, access_token: t.access_token, refresh_token: t.refresh_token ?? previous.refresh_token },
        { refreshed: true });
    } catch (error) {
      if (identity !== sessionIdentity) throw sessionChanged();
      const rejected = (error.status === 400 && error.code === 10110)
        || ([400, 401].includes(error.status) && error.body?.error === 'invalid_grant')
        || (error.status === 401 && error.code === 10121);
      if (rejected) save(null);
      throw error;
    } finally {
      if (pendingRefresh === task) pendingRefresh = null;
    }
  })();
  pendingRefresh = task;
  return task.promise;
}

async function call(path, { method = 'GET', body, query, signal } = {}, retried = false) {
  if (!session) throw new StandError(401, { message: 'Нужно войти' });
  const previous = session;
  const identity = sessionIdentity;
  const qs = query ? '?' + new URLSearchParams(query).toString() : '';
  const r = await fetch(`${STAND_URL}${path}${qs}`, {
    method,
    signal,
    headers: { Authorization: `Bearer ${previous.access_token}`, ...(body ? { 'Content-Type': 'application/json' } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await r.json().catch(() => ({}));
  if (sessionIdentity !== identity) throw sessionChanged();
  if (r.status === 401 && data.code === 10121 && method === 'GET' && !retried) {
    if (session === previous) await refresh(identity);
    if (sessionIdentity !== identity) throw sessionChanged();
    return call(path, { method, body, query, signal }, true);
  }
  if (!r.ok) throw new StandError(r.status, data);
  return data;
}

// --- методы стенда ---
export const getProfile = () => call('/profile');
/** GET /kb/search?q=&limit= — opts.signal для отмены при debounce. */
export const searchKb = (q, limit = 5, opts = {}) =>
  call('/kb/search', { query: { q, limit: READ_ONLY ? Math.min(limit, 5) : limit }, signal: opts.signal });
export const checkService = (serviceId, action, proposalId) =>
  call('/services/check', { method: 'POST', body: { service_id: serviceId, action,
    ...(proposalId ? { proposal_id: proposalId } : {}) } });
export const confirmService = (queryId, code) =>
  call('/services/confirm', { method: 'POST', body: { query_id: queryId, verify_code: code } });
export const handoff = (payload) => call('/handoff', { method: 'POST', body: payload });
export const resetSubscriber = () => call('/reset', { method: 'POST' });
// Ссылка на пополнение на нужную сумму. Платит человек на странице оплаты, не агент.
export const createPaymentLink = (amount) => call('/payment/link', { method: 'POST', body: { amount } });
export const getPaymentStatus = (id) => call('/payment/status/' + encodeURIComponent(id));

/** Запросы к API агента (история обращений), не к STAND_URL. */
async function agentCall(path, { method = 'GET' } = {}) {
  if (!session) throw new StandError(401, { message: 'Нужно войти' });
  const base = AGENT_BASE;
  if (!base) {
    throw new StandError(503, { message: 'Не задан REACT_APP_AGENT_URL — обращения доступны через агента' });
  }
  const previous = session;
  const r = await fetch(`${base}${path}`, {
    method,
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
/** POST /appeals/close — закрыть текущий чат как отдельное обращение. */
export async function closeAppeal() {
  const data = await agentCall('/appeals/close', { method: 'POST' });
  if (!data || !Object.prototype.hasOwnProperty.call(data, 'closed')) {
    throw new StandError(502, { message: 'Сервер не подтвердил закрытие обращения' });
  }
  return data;
}

/**
 * POST /appeals/:id/resume — продолжить обращение (SSE как /chat).
 * История берётся из Postgres на агенте; клиентский marker в БД не пишется.
 */
export async function* resumeAppealChat(appealId, token) {
  if (!AGENT_BASE) {
    throw new StandError(503, { message: 'Не задан REACT_APP_AGENT_URL — обращения доступны через агента' });
  }
  const r = await fetch(`${AGENT_BASE}/appeals/${encodeURIComponent(appealId)}/resume`, {
    method: 'POST',
    headers: {
      Authorization: `Bearer ${token}`,
      Accept: 'text/event-stream, application/json',
    },
  });
  if (!r.ok) {
    const data = await r.json().catch(() => ({}));
    throw new StandError(r.status, data.detail ? { message: String(data.detail) } : data);
  }
  const ctype = r.headers.get('content-type') || '';
  if (!ctype.includes('text/event-stream') || !r.body) {
    const data = await r.json();
    for (const ev of data.events || []) yield ev;
    return;
  }
  const reader = r.body.getReader();
  const decoder = new TextDecoder();
  let buf = '';
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    const parts = buf.split('\n\n');
    buf = parts.pop();
    for (const chunk of parts) {
      const data = chunk.split('\n').filter((l) => l.startsWith('data:')).map((l) => l.slice(5).trim()).join('\n');
      if (!data || data === '[DONE]') continue;
      try { yield JSON.parse(data); } catch (e) { /* пропускаем битую строку */ }
    }
  }
}

function isPublicSupportUrl(url) {
  if (url.username || url.password) return false;
  if (url.origin === 'https://motivtelecom.ru') {
    return !url.search && (!url.hash || (
      /^\/[a-z_]+\/support\/?$/.test(url.pathname) && /^#faq-category-\d+$/.test(url.hash)
    ));
  }
  if (url.origin === 'https://support.google.com') {
    return /^\/android\/answer\/\d+\/?$/.test(url.pathname) && !url.hash &&
      (!url.search || /^\?hl=ru(?:-RU)?$/.test(url.search));
  }
  if (url.origin === 'https://support.apple.com') {
    return /^\/[a-z]{2}-[a-z]{2}\/\d{6}\/?$/.test(url.pathname) && !url.search && !url.hash;
  }
  return false;
}

// Ссылки на оплату открываются с токеном абонента во фрагменте (как «телефон абонента»): приложение добавляет его само,
// поэтому агенту токен в ссылку вставлять не нужно.
export function withToken(url, payment = false) {
  if (typeof url !== 'string' || !url.trim()) return null;
  try {
    const base = new URL(STAND_URL ? STAND_URL + '/' : '/', window.location.origin);
    const u = new URL(url, base);
    if (payment && u.origin === 'https://hackathon.motivtelecom.ru'
        && !u.username && !u.password && !u.search && /^\/pay\/[A-Za-z0-9_-]+$/.test(u.pathname)) {
      const fragment = new URLSearchParams(u.hash.slice(1));
      return fragment.size === 1 && fragment.get('token') ? u.toString() : null;
    }
    if (!payment && isPublicSupportUrl(u)) {
      return u.toString();
    }
    if (u.origin !== base.origin || u.username || u.password || u.search || u.hash) return null;
    const path = u.pathname.slice(base.pathname.length);
    if (!u.pathname.startsWith(base.pathname)) return null;
    if (payment && /^pay\/[A-Za-z0-9_-]+$/.test(path) && getToken()) {
      u.hash = `token=${encodeURIComponent(getToken())}`;
      return u.toString();
    }
    return !payment && ['guide/allowlist', 'guide/cooldown'].includes(path) ? u.toString() : null;
  } catch (e) {
    return null;
  }
}

// «Телефон абонента» со входящими SMS — открывается человеком в отдельном окне.
export const phoneUrl = () => `${STAND_URL}/phone#token=${encodeURIComponent(getToken() || '')}`;
