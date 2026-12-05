// Клиент стенда Мотива: вход (по образцу S-02), профиль, база знаний, действия с услугами.
// В Compose /api обслуживает сервер. Доступ команды к официальному стенду хранится на сервере.
// Токен абонента можно передать в адресе, как в WebView приложения: ?token=<access_token>

const RAW_URL = process.env.REACT_APP_STAND_URL;
export const STAND_URL = (RAW_URL === undefined ? 'http://localhost:8080' : RAW_URL).replace(/\/$/, '');
const KEY = 'motiv_stand_session';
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

function load() {
  try {
    const url = new URL(window.location.href);
    if (url.searchParams.has('token')) {
      const urlToken = url.searchParams.get('token');
      url.searchParams.delete('token');
      window.history.replaceState(window.history.state, '', url.pathname + url.search + url.hash);
      try { window.sessionStorage.removeItem(KEY); } catch (e) { /* хранилище недоступно */ }
      return urlToken ? { access_token: urlToken, refresh_token: null, fromUrl: true } : null;
    }
    const raw = window.sessionStorage.getItem(KEY);
    return raw ? JSON.parse(raw) : null;
  } catch (e) {
    return null;
  }
}

function save(s) {
  session = s;
  try {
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

async function refresh() {
  if (!session || !session.refresh_token) throw new StandError(401, { message: 'Сессия истекла, войдите заново' });
  const previous = session;
  const t = await tokenRequest({ grant_type: 'refresh_token', refresh_token: previous.refresh_token });
  if (session !== previous) throw new StandError(401, { message: 'Сессия изменилась' });
  save({ ...previous, access_token: t.access_token, refresh_token: t.refresh_token });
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
  call('/kb/search', { query: { q, limit: READ_ONLY ? Math.min(limit, 5) : limit }, signal: opts.signal });
export const checkService = (serviceId, action, proposalId) =>
  call('/services/check', { method: 'POST', body: { service_id: serviceId, action,
    ...(DEMO ? { proposal_id: proposalId } : {}) } });
export const confirmService = (queryId, code) =>
  call('/services/confirm', { method: 'POST', body: { query_id: queryId, verify_code: code } });
export const handoff = (payload) => call('/handoff', { method: 'POST', body: payload });
export const resetSubscriber = () => call('/reset', { method: 'POST' });
// Ссылка на пополнение на нужную сумму. Платит человек на странице оплаты, не агент.
export const createPaymentLink = (amount) => call('/payment/link', { method: 'POST', body: { amount } });

// Ссылки на оплату открываются с токеном абонента во фрагменте (как «телефон абонента»): приложение добавляет его само,
// поэтому агенту токен в ссылку вставлять не нужно.
export function withToken(url, payment = false) {
  try {
    const base = new URL(STAND_URL ? STAND_URL + '/' : '/', window.location.origin);
    const u = new URL(url, base);
    if (!payment && u.origin === 'https://motivtelecom.ru' && !u.username && !u.password && !u.search && !u.hash) {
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
