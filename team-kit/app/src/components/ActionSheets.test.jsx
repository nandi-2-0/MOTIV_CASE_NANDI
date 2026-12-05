import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import TopUpSheet from './TopUpSheet';
import ServiceSheet from './ServiceSheet';
import { checkService, confirmService, createPaymentLink, getProfile, getSessionIdentity, withToken } from '../stand';

jest.mock('../stand', () => ({
  ...jest.requireActual('../stand'),
  checkService: jest.fn(), confirmService: jest.fn(), createPaymentLink: jest.fn(),
  getProfile: jest.fn(), getSessionIdentity: jest.fn(), getToken: () => 'subscriber-token', withToken: jest.fn(),
}));

const originalFetch = global.fetch;
let host;
let root;

beforeEach(() => {
  jest.resetAllMocks();
  global.IS_REACT_ACT_ENVIRONMENT = true;
  host = document.createElement('div');
  document.body.append(host);
  root = createRoot(host);
  getSessionIdentity.mockReturnValue({});
  getProfile.mockResolvedValue({ available_services: [{ id: 5, name: 'Роуминг', is_active: false }] });
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  global.fetch = originalFetch;
  delete global.IS_REACT_ACT_ENVIRONMENT;
});

const button = (text) => [...host.querySelectorAll('button')].find((item) => item.textContent === text);
const click = (text) => act(async () => { button(text).click(); });

test('official payment requires paid=true and a verification 401 stays visible without a retry', async () => {
  const confirmed = jest.fn();
  const url = 'https://hackathon.motivtelecom.ru/pay/test-item#token=subscriber-test';
  createPaymentLink.mockResolvedValue({ payment_id: 'test-item', url, amount_rub: 100 });
  withToken.mockReturnValue(url);
  global.fetch = jest.fn()
    .mockResolvedValueOnce({ ok: false, status: 401, json: async () => ({ code: 10121 }) })
    .mockResolvedValueOnce({ ok: true, json: async () => ({ paid: false }) })
    .mockResolvedValueOnce({ ok: true, json: async () => ({ paid: true }) });
  await act(async () => root.render(<TopUpSheet amount={100} onConfirmed={confirmed} />));
  await act(async () => { button('Продолжить').click(); button('Продолжить').click(); });
  expect(createPaymentLink).toHaveBeenCalledTimes(1);
  expect(host.querySelector('a').href).toBe(url);
  await click('Проверить оплату');
  expect(host.textContent).toContain('Стенд отклонил проверку (401)');
  expect(global.fetch).toHaveBeenCalledTimes(1);
  expect(global.fetch.mock.calls[0][1].headers).toEqual({ Authorization: 'Bearer subscriber-token' });
  await click('Проверить оплату');
  expect(confirmed).not.toHaveBeenCalled();
  await click('Проверить оплату');
  expect(confirmed).toHaveBeenCalledTimes(1);
  expect(host.textContent).toContain('Зачисление по этой ссылке подтверждено');
});

test('service confirmation keeps a terminal error in the sheet and does not repeat the write', async () => {
  const done = jest.fn();
  const closed = jest.fn();
  checkService.mockResolvedValue({ query_id: 'service-request' });
  confirmService.mockRejectedValue({ status: 404, code: 10210, message: 'Запрос услуги истёк.' });
  await act(async () => root.render(<ServiceSheet button={{ action: 'activate', service_id: 5 }} onDone={done} onClose={closed} />));
  await click('Подключить');
  const input = host.querySelector('input');
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, '123456');
    input.dispatchEvent(new Event('input', { bubbles: true }));
  });
  await act(async () => { button('Подтвердить').click(); button('Подтвердить').click(); });
  expect(confirmService).toHaveBeenCalledTimes(1);
  expect(host.querySelector('[role=alert]').textContent).toContain('Запрос услуги истёк.');
  expect(done).not.toHaveBeenCalled();
  expect(closed).not.toHaveBeenCalled();
});

test.each(['close', 'switch'])('a paid response after %s cannot confirm or update the profile', async (mode) => {
  const confirmed = jest.fn();
  createPaymentLink.mockResolvedValue({ payment_id: 'late-item', url: '/pay/late-item', amount_rub: 100 });
  withToken.mockReturnValue('/pay/late-item');
  let respond;
  global.fetch = jest.fn(() => new Promise((resolve) => { respond = resolve; }));
  await act(async () => root.render(<TopUpSheet amount={100} onConfirmed={confirmed} />));
  await click('Продолжить');
  await click('Проверить оплату');
  if (mode === 'close') await click('Закрыть');
  else getSessionIdentity.mockReturnValue({});
  await act(async () => respond({ ok: true, json: async () => ({ paid: true }) }));
  expect(confirmed).not.toHaveBeenCalled();
});
test('the service succeeds only after the refreshed profile confirms the change', async () => {
  const confirmed = jest.fn();
  const done = jest.fn();
  checkService.mockResolvedValue({ query_id: 'service-request' });
  confirmService.mockResolvedValue({ ok: true, message: 'Услуга подключена.' });
  getProfile.mockResolvedValueOnce({ available_services: [{ id: 5, name: 'Роуминг', is_active: false }] })
    .mockResolvedValueOnce({ available_services: [{ id: 5, name: 'Роуминг', is_active: true }] });
  await act(async () => root.render(<ServiceSheet button={{ action: 'activate', service_id: 5 }}
    onConfirmed={confirmed} onDone={done} />));
  await click('Подключить');
  const input = host.querySelector('input');
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, '123456');
    input.dispatchEvent(new Event('input', { bubbles: true }));
  });
  await click('Подтвердить');
  expect(getProfile).toHaveBeenCalledTimes(2);
  expect(confirmed).toHaveBeenCalledTimes(1);
  expect(host.querySelector('[role=status]').textContent).toContain('Услуга подключена.');
  await click('Готово');
  expect(done).toHaveBeenCalledWith({ state: 'success', text: 'Услуга подключена.' });
});
