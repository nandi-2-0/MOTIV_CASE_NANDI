import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { runAgent } from '../agent';
import { closeAppeal, getAppeal } from '../stand';
import ChatScreen from './ChatScreen';
import AppealDetail from './AppealDetail';

jest.mock('../components/FoxJumping', () => () => null);

jest.mock('../agent', () => ({ runAgent: jest.fn() }));
jest.mock('../stand', () => {
  const identity = {};
  return {
    ...jest.requireActual('../stand'),
    getAppeal: jest.fn(),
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

test('the chat opens approved sources and keeps the conversation and action UI intact', async () => {
  global.IS_REACT_ACT_ENVIRONMENT = true;
  const host = document.createElement('div');
  document.body.append(host);
  const root = createRoot(host);
  const android = 'https://support.google.com/android/answer/9059108?hl=ru-RU';
  const apple = 'https://support.apple.com/ru-ru/111785';
  const faq = 'https://motivtelecom.ru/sverdlovsk_oblast/support#faq-category-9';
  const text = `**Справка**\n[Инструкция Android](${android}) и [Инструкция iPhone](${apple}).\n[FAQ МОТИВ](${faq})\n[Сторонняя подпись](https://example.net)`;
  runAgent.mockClear().mockImplementationOnce(async function* () {
    yield { type: 'message', text, buttons: [
      { kind: 'link', url: './guide/allowlist', label: 'Доступные сервисы' },
      { kind: 'link', url: './phone', label: 'Закрытый источник' },
      { kind: 'reply', text: 'Уточнить', label: 'Уточнить' },
    ] };
    yield { type: 'card', title: 'Профиль', rows: [{ label: 'Баланс', value: '133,54 ₽' }],
      followups: ['Когда следующее списание?'] };
  });
  const button = (text) => Array.from(host.querySelectorAll('button')).find((item) => item.textContent === text);
  const expected = [
    ['Инструкция Android', android],
    ['Инструкция iPhone', apple],
    ['FAQ МОТИВ', faq],
    ['Доступные сервисы', 'http://localhost:8080/guide/allowlist'],
  ];
  try {
    await act(async () => root.render(<ChatScreen />));
    const input = host.querySelector('textarea');
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(input, 'Как раздать интернет?');
      input.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await act(async () => host.querySelector('[aria-label="Отправить"]').click());

    const links = Array.from(host.querySelectorAll('a'));
    expect(links.map((link) => [link.textContent, link.href])).toEqual(expected);
    const clicked = jest.fn((event) => {
      event.preventDefault();
      expect(event.currentTarget.href).toBe(android);
    });
    links[0].addEventListener('click', clicked);
    await act(async () => links[0].click());
    expect(clicked).toHaveBeenCalledTimes(1);
    expect(links.every((link) => link.target === '_blank' && link.rel === 'noopener noreferrer')).toBe(true);
    expect(host.textContent).not.toContain('Закрытый источник');
    expect(host.textContent).toContain('Сторонняя подпись');
    expect(host.querySelector('.msg.in strong').textContent).toBe('Справка');
    expect(host.querySelectorAll('.msg.in p')).toHaveLength(4);
    expect(host.querySelector('.kv-row b').textContent).toBe('133,54 ₽');
    expect(button('Уточнить')).toBeDefined();
    await act(async () => button('Когда следующее списание?').click());
    expect(input.value).toBe('Когда следующее списание?');
    expect(runAgent).toHaveBeenCalledTimes(1);

    getAppeal.mockResolvedValue({ title: 'История', messages: [
      { role: 'assistant', kind: 'message', text },
      { role: 'user', kind: 'message', text: `[Из сообщения абонента](${android})` },
    ] });
    await act(async () => root.render(<AppealDetail appealId="recorded" />));
    expect(getAppeal).toHaveBeenCalledWith('recorded');
    const historyLinks = Array.from(host.querySelectorAll('.appeal-bubble-text a'));
    expect(historyLinks.map((link) => [link.textContent, link.href])).toEqual(expected.slice(0, 3));
    expect(host.querySelector('.appeal-bubble-text').textContent).toContain('Справка\nИнструкция Android');
    expect(host.querySelector('.appeal-bubble.out a')).toBeNull();
  } finally {
    act(() => root.unmount());
    host.remove();
    delete global.IS_REACT_ACT_ENVIRONMENT;
  }
});

test('reading earlier messages during a reply survives both the answer and its suggestions', async () => {
  global.IS_REACT_ACT_ENVIRONMENT = true;
  const host = document.createElement('div');
  document.body.append(host);
  const root = createRoot(host);
  let deliver;
  let finish;
  const delayedAnswer = new Promise((resolve) => { deliver = resolve; });
  const delayedEnd = new Promise((resolve) => { finish = resolve; });
  runAgent.mockImplementationOnce(async function* () {
    yield { type: 'status' };
    await delayedAnswer;
    yield { type: 'message', text: 'Новый ответ', followups: ['Что проверить дальше?'] };
    await delayedEnd;
  });

  try {
    await act(async () => root.render(<ChatScreen />));
    const thread = host.querySelector('.chat-body');
    let height = 1800;
    let position = 0;
    Object.defineProperties(thread, {
      clientHeight: { value: 280 },
      scrollHeight: { get: () => height },
      scrollTop: {
        get: () => position,
        set: (value) => { position = Math.min(value, height - thread.clientHeight); },
      },
    });
    const text = host.querySelector('textarea');
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(text, 'Вопрос с ожиданием');
      text.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await act(async () => host.querySelector('[aria-label="Отправить"]').click());
    expect(thread.scrollTop).toBe(1520);
    await act(async () => {
      thread.scrollTop = 580;
      thread.dispatchEvent(new Event('scroll'));
    });

    height += 100;
    await act(async () => deliver());
    expect(thread.textContent).toContain('Новый ответ');
    expect(thread.textContent).not.toContain('Что проверить дальше?');
    expect(thread.scrollTop).toBe(580);
    height += 48;
    await act(async () => finish());
    expect(thread.textContent).toContain('Что проверить дальше?');
    expect(thread.scrollTop).toBe(580);

    const jump = host.querySelector('.chat-jump button');
    expect(jump.textContent.trim()).toBe('К последним сообщениям');
    await act(async () => jump.click());
    expect(thread.scrollTop).toBe(1668);
    expect(host.querySelector('.chat-jump')).toBeNull();
    expect(document.activeElement).toBe(thread);
  } finally {
    act(() => root.unmount());
    host.remove();
    delete global.IS_REACT_ACT_ENVIRONMENT;
  }
});
