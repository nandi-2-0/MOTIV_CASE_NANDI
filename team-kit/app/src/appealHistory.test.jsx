import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import App from './App';
import { getAppeal, listAppeals } from './stand';
import { firstAccount, secondAccount } from './appealHistory.fixtures';

let mockIdentity;
const mockListeners = new Set();

jest.mock('./agent', () => ({ proactiveHint: async () => null }));

jest.mock('./stand', () => ({
  ...jest.requireActual('./stand'),
  READ_ONLY: true,
  getSessionIdentity: () => mockIdentity,
  getToken: () => 'synthetic-subscriber',
  getProfile: async () => ({}),
  listAppeals: jest.fn(),
  getAppeal: jest.fn(),
  subscribeSession: (callback) => {
    mockListeners.add(callback);
    return () => mockListeners.delete(callback);
  },
}));

let host;
let root;

beforeEach(async () => {
  jest.resetAllMocks();
  global.IS_REACT_ACT_ENVIRONMENT = true;
  mockIdentity = {};
  host = document.createElement('div');
  document.body.append(host);
  root = createRoot(host);
  await act(async () => root.render(<App />));
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  delete global.IS_REACT_ACT_ENVIRONMENT;
});

const click = (element) => act(async () => { element.click(); });
const button = (text) => Array.from(host.querySelectorAll('button'))
  .find((element) => element.textContent.trim() === text);
const search = () => host.querySelector('input[type="search"]');
const status = () => host.querySelector('.appeal-status-filter select');
const cards = () => Array.from(host.querySelectorAll('.appeal-item'));
const back = () => click(host.querySelector('button[aria-label="Назад"]'));
const enterHistory = async () => {
  await click(button('Поддержка'));
  await click(Array.from(host.querySelectorAll('.row-tt')).find((element) => element.textContent === 'Мои обращения'));
};
const changeQuery = (text) => act(async () => {
  const input = search();
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, text);
  input.dispatchEvent(new Event('input', { bubbles: true }));
});
const selectStatus = (value) => act(async () => {
  const select = status();
  select.value = value;
  select.dispatchEvent(new Event('change', { bubbles: true }));
});
const expectRows = (items, ids) => {
  const expected = ids.map((id) => {
    const { title, preview } = items.find((item) => item.id === id);
    return [title, preview];
  });
  const result = cards().map((card) =>
    ['.appeal-item-tt', '.appeal-item-preview'].map((selector) => card.querySelector(selector).textContent));
  expect(result).toEqual(expected);
};

test('local search and status intersect and survive opening the second same-title appeal', async () => {
  listAppeals.mockResolvedValue({ results: firstAccount });
  getAppeal.mockResolvedValue(firstAccount.find((item) => item.id === 'a-06'));
  await enterHistory();
  expect(cards()).toHaveLength(28);
  expect(listAppeals).toHaveBeenCalledTimes(1);

  await changeQuery('Г');
  await changeQuery('ГУ');
  await changeQuery('  ГУДК  ');
  expectRows(firstAccount, ['a-09', 'a-08']);
  await selectStatus('answered');
  expectRows(firstAccount, ['a-09']);
  await changeQuery('ВМЕСТО    гудк');
  expectRows(firstAccount, ['a-09']);
  await changeQuery('счет');
  await selectStatus('all');
  expectRows(firstAccount, ['a-05']);
  await changeQuery('    ');
  expect(cards()).toHaveLength(28);
  await changeQuery('Опла');
  await selectStatus('answered');
  expectRows(firstAccount, ['a-07', 'a-06']);
  expect(listAppeals).toHaveBeenCalledTimes(1);

  await click(cards()[1]);
  expect(getAppeal).toHaveBeenCalledWith('a-06');
  expect(host.textContent).toContain('Переписка a-06');
  await back();
  expect(search().value).toBe('Опла');
  expect(status().value).toBe('answered');
  expectRows(firstAccount, ['a-07', 'a-06']);
  expect(listAppeals).toHaveBeenCalledTimes(2);
});

test('load error, missing matches and empty history have different recovery paths', async () => {
  listAppeals.mockRejectedValueOnce(new Error('Стенд недоступен'))
    .mockResolvedValueOnce({ results: firstAccount })
    .mockResolvedValueOnce({ results: [] });
  await enterHistory();
  expect(host.querySelector('[role="alert"]').textContent).toBe('Стенд недоступен');
  expect(search()).toBeNull();
  expect(button('Сбросить поиск и фильтр')).toBeUndefined();
  await click(button('Повторить'));
  expect(listAppeals).toHaveBeenCalledTimes(2);
  expect(host.querySelector('[role="alert"]')).toBeNull();

  await selectStatus('handed_off');
  await changeQuery('несуществующее слово');
  expect(host.textContent).toContain('Обращения не найдены.');
  expect(button('Повторить')).toBeUndefined();
  await click(button('Сбросить поиск и фильтр'));
  expect(search().value).toBe('');
  expect(status().value).toBe('all');
  expect(cards()).toHaveLength(28);
  await changeQuery('роутера');
  expectRows(firstAccount, ['a-03']);
  await click(host.querySelector('button[aria-label="Очистить поиск"]'));
  expect(search().value).toBe('');
  expect(document.activeElement).toBe(search());
  expect(listAppeals).toHaveBeenCalledTimes(2);

  await back();
  await click(Array.from(host.querySelectorAll('.row-tt')).find((element) => element.textContent === 'Мои обращения'));
  expect(host.textContent).toContain('Пока нет обращений');
  expect(search()).toBeNull();
  expect(button('Сбросить поиск и фильтр')).toBeUndefined();
  expect(button('Повторить')).toBeUndefined();
});

test.each(['success', 'failure'])('account switch ignores a late old %s', async (outcome) => {
  let settleOld;
  const old = new Promise((resolve, reject) => {
    settleOld = outcome === 'success'
      ? () => resolve({ results: firstAccount })
      : () => reject(new Error('Ошибка предыдущего аккаунта'));
  });
  listAppeals.mockResolvedValueOnce({ results: firstAccount })
    .mockReturnValueOnce(old)
    .mockResolvedValueOnce({ results: secondAccount });
  getAppeal.mockResolvedValue(firstAccount[0]);
  await enterHistory();
  await changeQuery('гудк');
  await selectStatus('answered');
  await click(cards()[0]);
  await back();
  expect(host.textContent).toContain('Загружаем историю…');

  await act(async () => {
    mockIdentity = {};
    mockListeners.forEach((listener) => listener());
  });
  expectRows(secondAccount, ['b-02', 'b-01']);
  expect(search().value).toBe('');
  expect(status().value).toBe('all');
  await act(async () => settleOld());
  expectRows(secondAccount, ['b-02', 'b-01']);
  expect(host.querySelector('[role="alert"]')).toBeNull();
  expect(host.textContent).not.toContain('Загружаем историю…');
  expect(listAppeals).toHaveBeenCalledTimes(3);
});
