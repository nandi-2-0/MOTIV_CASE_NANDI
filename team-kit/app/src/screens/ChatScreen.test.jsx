import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { runAgent } from '../agent';
import { closeAppeal } from '../stand';
import ChatScreen from './ChatScreen';

jest.mock('../components/FoxJumping', () => () => null);

jest.mock('../agent', () => ({ runAgent: jest.fn() }));
jest.mock('../stand', () => {
  const identity = {};
  return {
    closeAppeal: jest.fn(),
    getSessionIdentity: () => identity,
    getToken: () => 'subscriber-token',
    subscribeSession: () => () => {},
  };
});

test('clear drains the old turn, blocks sending and only resets after the server acknowledges', async () => {
  global.IS_REACT_ACT_ENVIRONMENT = true;
  const host = document.createElement('div');
  document.body.append(host);
  const root = createRoot(host);
  let release;
  const slowReply = new Promise((resolve) => { release = resolve; });
  runAgent.mockImplementationOnce(async function* () {
    yield { type: 'status' };
    await slowReply;
    yield { type: 'message', text: 'Старый ответ', followups: ['Старый вопрос'] };
    yield { type: 'handoff', summary: 'Старое предложение' };
  });
  runAgent.mockImplementationOnce(async function* () {
    yield { type: 'message', text: 'Новый ответ' };
  });
  closeAppeal.mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce({ closed: { id: 'old' } });

  const button = (text) => [...host.querySelectorAll('button')].find((item) => item.textContent === text);
  const enter = (value) => {
    const input = host.querySelector('textarea');
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(input, value);
    input.dispatchEvent(new Event('input', { bubbles: true }));
    return input;
  };
  const send = () => host.querySelector('[aria-label="Отправить"]').click();
  try {
    await act(async () => root.render(<ChatScreen />));
    await act(async () => enter('Сколько стоит услуга?'));
    await act(async () => send());
    await act(async () => {
      const clear = button('Очистить');
      clear.click();
      clear.click();
      enter('Роуминг').dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
    });
    expect(host.querySelector('textarea').disabled).toBe(true);
    expect(runAgent).toHaveBeenCalledTimes(1);
    expect(closeAppeal).not.toHaveBeenCalled();
    expect(host.textContent).toContain('Сколько стоит услуга?');

    await act(async () => release());
    expect(closeAppeal).toHaveBeenCalledTimes(1);
    expect(host.querySelector('[role="alert"]').textContent).toContain('Не удалось закрыть обращение');
    expect(host.textContent).toContain('Сколько стоит услуга?');
    expect(host.textContent).not.toMatch(/Старый ответ|Старый вопрос|Старое предложение/);
    expect(host.querySelector('textarea').disabled).toBe(true);

    await act(async () => button('Повторить очистку').click());
    expect(host.textContent).not.toContain('Сколько стоит услуга?');
    expect(host.querySelector('textarea').disabled).toBe(false);
    await act(async () => enter('Роуминг'));
    await act(async () => send());
    expect(runAgent).toHaveBeenLastCalledWith({ message: 'Роуминг', history: [], token: 'subscriber-token' });
    expect(host.textContent).toContain('Новый ответ');
  } finally {
    act(() => root.unmount());
    host.remove();
    delete global.IS_REACT_ACT_ENVIRONMENT;
  }
});
