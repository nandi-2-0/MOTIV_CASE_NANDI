const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../src/stand.jsx'), 'utf8')
  .replace(/^export /gm, '') + '\n;globalThis.api = { getSession, getToken, withToken };';
const KEY = 'motiv_stand_session';
const STAND_KEY = 'motiv_stand_url';
const token = 'header.' + Buffer.from(JSON.stringify({ subscriber_number: '9000000001' })).toString('base64url') + '.signature';

function load(href, { saved = {}, storageBlocked = false, historyBlocked = false } = {}) {
  const data = new Map(Object.entries(saved));
  const replacements = [];
  const window = {
    location: new URL(href),
    history: {
      state: { preserved: true },
      replaceState(state, title, url) {
        if (historyBlocked) throw new Error('History unavailable');
        replacements.push({ state, url });
        window.location = new URL(url, window.location);
      },
    },
    get sessionStorage() {
      if (storageBlocked) throw new Error('Storage unavailable');
      return {
        getItem: key => data.get(key) ?? null,
        setItem: (key, value) => data.set(key, value),
        removeItem: key => data.delete(key),
      };
    },
  };
  const context = vm.createContext({
    window, URL, URLSearchParams, process: { env: { REACT_APP_STAND_URL: '/api' } },
    atob: value => Buffer.from(value, 'base64').toString('binary'),
  });
  vm.runInContext(source, context);
  return { api: context.api, window, data, replacements };
}

test('URL token is consumed once, removed from address and never saved', () => {
  const result = load(`https://example.test/app?view=chat&token=${token}#appeal`, {
    saved: { [KEY]: 'stale', [STAND_KEY]: '/api' },
  });
  assert.equal(result.api.getToken(), token);
  assert.equal(result.api.getSession().msisdn, '9000000001');
  assert.equal(result.api.getSession().fromUrl, true);
  assert.equal(result.window.location.href, 'https://example.test/app?view=chat#appeal');
  assert.equal(result.replacements.length, 1);
  assert.equal(result.replacements[0].state.preserved, true);
  assert.equal(result.data.has(KEY), false);
});

test('changing stand does not bypass URL cleanup or discard incoming token', () => {
  const result = load(`https://example.test/?token=${token}`, { saved: { [STAND_KEY]: 'https://old.test', [KEY]: 'stale' } });
  assert.equal(result.api.getToken(), token);
  assert.equal(result.window.location.search, '');
  assert.equal(result.data.has(KEY), false);
  assert.equal(result.data.get(STAND_KEY), '/api');
});

test('blocked storage still permits memory session and URL cleanup', () => {
  const result = load(`https://example.test/?token=${token}`, { storageBlocked: true });
  assert.equal(result.api.getToken(), token);
  assert.equal(result.window.location.search, '');
});

test('empty URL token clears stale session', () => {
  const result = load('https://example.test/?token=&view=chat', { saved: { [KEY]: 'stale' } });
  assert.equal(result.api.getSession(), null);
  assert.equal(result.window.location.search, '?view=chat');
  assert.equal(result.data.has(KEY), false);
});

test('all duplicate URL tokens are removed', () => {
  const result = load(`https://example.test/?token=${token}&token=another`);
  assert.equal(result.api.getToken(), token);
  assert.equal(result.window.location.search, '');
});

test('token is not accepted if browser cannot clean the URL', () => {
  const result = load(`https://example.test/?token=${token}`, { historyBlocked: true });
  assert.equal(result.api.getSession(), null);
});

test('ordinary saved sessions keep working, and stale stand sessions are cleared', () => {
  const saved = { [KEY]: JSON.stringify({ access_token: 'saved-token' }), [STAND_KEY]: '/api' };
  assert.equal(load('https://example.test/', { saved }).api.getToken(), 'saved-token');
  const changed = load('https://example.test/', { saved: { ...saved, [STAND_KEY]: 'https://old.test' } });
  assert.equal(changed.api.getSession(), null);
  assert.equal(changed.data.has(KEY), false);
});

test('payment links keep official credentials on the official payment page only', () => {
  const { api } = load(`https://example.test/?token=${token}`);
  const official = 'https://hackathon.motivtelecom.ru/pay/test-payment#token=upstream-token';
  assert.equal(api.withToken(official, true), official);
  assert.equal(api.withToken('./pay/demo-payment', true), `https://example.test/api/pay/demo-payment#token=${encodeURIComponent(token)}`);
  for (const url of [
    official.replace('hackathon.motivtelecom.ru', 'example.net'),
    official.replace('/pay/', '/phone/'),
    official.replace('#token=', '?token='),
    official + '&extra=value',
    official.replace('https:', 'http:'),
  ]) assert.equal(api.withToken(url, true), null);
  assert.equal(api.withToken(official), null);
});

test('public support links preserve the approved language and FAQ anchor without credentials', () => {
  const { api } = load(`https://example.test/?token=${token}`);
  const android = 'https://support.google.com/android/answer/9059108?hl=ru-RU';
  const apple = 'https://support.apple.com/ru-ru/111785';
  const motiv = 'https://motivtelecom.ru/sverdlovsk_oblast/support#faq-category-9';
  for (const url of [android, apple, motiv]) {
    assert.equal(api.withToken(url), url);
    assert.equal(api.withToken(url, true), null);
  }
  assert.equal(api.withToken('./guide/cooldown'), 'https://example.test/api/guide/cooldown');
  for (const url of [
    android + '&token=private',
    android + '&hl=ru',
    android + '#token=private',
    android.replace('support.google.com', 'support.google.com.example.net'),
    android.replace('https://', 'https://name:password@'),
    android.replace('https:', 'http:'),
    android.replace('/android/answer/9059108', '/android/redirect'),
    apple + '?token=private',
    motiv.replace('#faq-category-9', '#token=private'),
    motiv.replace('/support#', '/pay#'),
    './guide/cooldown?token=private',
    './phone',
    'https://hackathon.motivtelecom.ru/phone#token=upstream-token',
  ]) assert.equal(api.withToken(url), null, url);
});
