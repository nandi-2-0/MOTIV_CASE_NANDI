import React, { useState, useEffect, useLayoutEffect, useRef, useCallback } from 'react';
import { runAgent } from '../agent';
import { getToken, handoff, withToken } from '../stand';
import { IconBack, IconBot, IconSend, IconCopy, IconCheck } from '../icons';
import Hourglass from '../components/Hourglass';
import ServiceSheet from '../components/ServiceSheet';
import TopUpSheet from '../components/TopUpSheet';

// label — что видно на чипе; text — что подставляется в поле (сейчас совпадает)
const SUGGESTED = [
  { label: 'Не работает интернет', text: 'Не работает интернет' },
  { label: 'Почему списались деньги?', text: 'Почему списались деньги?' },
  { label: 'Сколько у меня осталось ГБ?', text: 'Сколько у меня осталось ГБ?' },
];
const now = () => new Date().toLocaleTimeString('ru', { hour: '2-digit', minute: '2-digit' });
let seq = 0;
const nid = () => `${Date.now()}-${seq++}`;

// **жирный** и [текст](https://…) без HTML-инъекций
function renderInline(text, keyBase) {
  const nodes = [];
  const re = /\*\*(.+?)\*\*|`([^`]+)`|\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g;
  let last = 0; let m; let i = 0;
  while ((m = re.exec(text)) !== null) {
    if (m.index > last) nodes.push(text.slice(last, m.index));
    if (m[1] !== undefined) nodes.push(<strong key={`${keyBase}-${i}`}>{m[1]}</strong>);
    else if (m[2] !== undefined) nodes.push(<code key={`${keyBase}-${i}`}>{m[2]}</code>);
    else nodes.push(<a key={`${keyBase}-${i}`} href={withToken(m[4])} target="_blank" rel="noopener noreferrer">{m[3]}</a>);
    last = re.lastIndex; i++;
  }
  if (last < text.length) nodes.push(text.slice(last));
  return nodes;
}
const formatText = (t) => String(t || '').split('\n').map((line, i) => <p key={i}>{renderInline(line, i)}</p>);

// Текст сообщения для истории, которую получает агент.
const asHistoryText = (m) => m.text
  || (m.card ? [m.card.title, ...(m.card.rows || []).map((r) => `${r.label}: ${r.value}`)].filter(Boolean).join('\n') : '');

function resizeDraft(el) {
  if (!el) return;
  el.style.height = 'auto';
  const borderHeight = el.offsetHeight - el.clientHeight;
  el.style.height = `${Math.min(el.scrollHeight + borderHeight, 120)}px`;
}

export default function ChatScreen({ seed, onConsumeSeed, onBack, onProfileChanged }) {
  const [messages, setMessages] = useState([]);
  const [draftMessage, setDraftMessage] = useState('');
  const [listening, setListening] = useState(false);
  const [voiceError, setVoiceError] = useState('');
  const [busy, setBusy] = useState(false);
  const [waiting, setWaiting] = useState(false);    // ждём первое событие от агента
  const [persona, setPersona] = useState('assistant');
  const [topUp, setTopUp] = useState(null);         // кнопка пополнения { kind: 'topup', amount }
  const [sheet, setSheet] = useState(null);         // кнопка услуги, для которой открыт диалог подтверждения
  const [copiedId, setCopiedId] = useState(null);
  const messagesRef = useRef(messages);
  messagesRef.current = messages;
  const draftRef = useRef(draftMessage);
  draftRef.current = draftMessage;
  const chatBodyRef = useRef(null);
  const inputRef = useRef(null);
  const seeded = useRef(false);
  const recognitionRef = useRef(null);
  const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;

  const stopVoice = useCallback(() => {
    const recognition = recognitionRef.current;
    recognitionRef.current = null;
    recognition?.abort();
  }, []);
  useEffect(() => stopVoice, [stopVoice]);

  const toggleVoice = () => {
    if (recognitionRef.current) {
      recognitionRef.current.stop();
      return;
    }
    if (!SpeechRecognition || !window.isSecureContext) return;
    const recognition = new SpeechRecognition();
    recognition.lang = 'ru-RU';
    recognitionRef.current = recognition;
    setVoiceError('');
    recognition.onresult = (event) => {
      if (recognitionRef.current !== recognition) return;
      const transcript = event.results[event.resultIndex][0].transcript.trim();
      if (transcript) setDraftMessage((draft) => [draft.trimEnd(), transcript].filter(Boolean).join(' '));
    };
    recognition.onerror = ({ error }) => {
      if (recognitionRef.current !== recognition) return;
      setVoiceError(error === 'not-allowed' || error === 'service-not-allowed'
        ? 'Разрешите доступ к микрофону в браузере.'
        : 'Не удалось распознать речь. Попробуйте ещё раз.');
    };
    recognition.onend = () => {
      if (recognitionRef.current !== recognition) return;
      recognitionRef.current = null;
      setListening(false);
    };
    try {
      recognition.start();
      setListening(true);
    } catch {
      recognitionRef.current = null;
      setVoiceError('Не удалось запустить микрофон.');
    }
  };

  useLayoutEffect(() => { resizeDraft(inputRef.current); }, [draftMessage]);
  useLayoutEffect(() => {
    const body = chatBodyRef.current;
    body.scrollTop = body.scrollHeight;
  }, [messages, waiting]);

  const push = (m) => setMessages((prev) => [...prev, { id: nid(), time: now(), ...m }]);
  const patch = (id, fn) => setMessages((prev) => prev.map((m) => (m.id === id ? fn(m) : m)));

  const focusDraftEnd = useCallback((text) => {
    requestAnimationFrame(() => {
      const el = inputRef.current;
      if (!el) return;
      el.focus();
      const len = (text ?? el.value).length;
      try { el.setSelectionRange(len, len); } catch (_) { /* textarea ok */ }
      resizeDraft(el);
    });
  }, []);

  /** Только клиентская подстановка в поле. Без отправки агенту. */
  const prefillMessage = useCallback((text) => {
    const next = String(text || '').trim();
    if (!next) return;
    const current = draftRef.current.trim();
    if (current === next) {
      focusDraftEnd(next);
      return;
    }
    if (current && current !== next) {
      const ok = window.confirm('В поле уже есть текст. Заменить его предложенным запросом?');
      if (!ok) return;
    }
    setDraftMessage(next);
    focusDraftEnd(next);
  }, [focusDraftEnd]);

  const doHandoff = async (ev) => {
    const question = ev.question || messagesRef.current.find((m) => m.role === 'user')?.text || '';
    try {
      const r = await handoff({ summary: ev.summary || '', question, checked: ev.checked || null, intent: ev.intent || null });
      setPersona('operator');
      push({ role: 'assistant', system: true, text: `${r.message} Номер обращения: **${r.ticket_id}**.` });
    } catch (e) {
      push({ role: 'assistant', error: true, text: `Не удалось передать оператору: ${e.message}` });
    }
  };

  const sendMessage = useCallback(async (raw) => {
    const text = (raw !== undefined ? raw : draftRef.current).trim();
    if (!text || busy) return;
    setDraftMessage('');
    requestAnimationFrame(() => resizeDraft(inputRef.current));
    const history = messagesRef.current
      .filter((m) => !m.steps && !m.system && (m.role === 'user' || m.role === 'assistant'))
      .map((m) => ({ role: m.role, content: asHistoryText(m) }))
      .filter((m) => m.content);
    push({ role: 'user', text });

    if (persona === 'operator') {
      push({ role: 'assistant', system: true, text: 'Чат в тестовом режиме: здесь вам ответил бы оператор.' });
      return;
    }

    setBusy(true);
    setWaiting(true);
    const token = getToken();
    let stepsId = null;
    const closeSteps = () => { if (stepsId) patch(stepsId, (m) => ({ ...m, done: true })); };
    try {
      for await (const ev of runAgent({ message: text, history, token })) {
        if (token !== getToken()) break;
        setWaiting(false);
        if (!ev || !ev.type) continue;
        if (ev.type === 'status') {
          if (!stepsId) {
            stepsId = nid();
            setMessages((prev) => [...prev, { id: stepsId, role: 'assistant', steps: [ev.label], time: now() }]);
          } else {
            patch(stepsId, (m) => ({ ...m, steps: [...m.steps, ev.label] }));
          }
        } else if (ev.type === 'message') {
          closeSteps();
          push({ role: 'assistant', text: ev.text, buttons: ev.buttons });
        } else if (ev.type === 'card') {
          closeSteps();
          push({ role: 'assistant', card: { title: ev.title, rows: ev.rows || [] }, buttons: ev.buttons });
        } else if (ev.type === 'handoff') {
          closeSteps();
          await doHandoff(ev);
        } else if (ev.type === 'error') {
          closeSteps();
          push({ role: 'assistant', error: true, text: ev.text });
        }
      }
    } catch (e) {
      push({ role: 'assistant', error: true, text: `Агент недоступен: ${e.message}` });
    } finally {
      closeSteps();
      setWaiting(false);
      setBusy(false);
    }
  }, [busy, persona]);

  // seed с Поддержки / главной — только prefill, без автоотправки
  useEffect(() => {
    if (!seed || seeded.current) return;
    seeded.current = true;
    prefillMessage(seed);
    onConsumeSeed?.();
  }, [seed, prefillMessage, onConsumeSeed]);

  const onButton = (b) => {
    if (b.kind === 'reply') sendMessage(b.text || b.label);
    else if (b.kind === 'link' && b.url) window.open(withToken(b.url), '_blank', 'noopener');
    else if (b.kind === 'topup') setTopUp(b);
    else if (b.kind === 'service') setSheet(b);
    else if (b.kind === 'handoff') doHandoff(b);
  };

  const onServiceDone = (r) => {
    setSheet(null);
    push({ role: 'assistant', system: true, text: r ? `✅ ${r.message}` :
      'Проверьте состояние услуги и при необходимости запросите её в чате заново.' });
    onProfileChanged?.();
  };

  const copy = (m) => {
    navigator.clipboard?.writeText(asHistoryText(m)).catch(() => {});
    setCopiedId(m.id);
    setTimeout(() => setCopiedId(null), 1500);
  };

  const clear = () => {
    stopVoice();
    setListening(false);
    setVoiceError('');
    setMessages([]);
    setPersona('assistant');
    setDraftMessage('');
  };

  return (
    <>
      <div className="conv">
        <button className="conv-back" onClick={onBack} aria-label="Назад"><IconBack /></button>
        <div className="conv-av">
          <img src={`${process.env.PUBLIC_URL}/${persona === 'operator' ? 'operator.jpg' : 'assistent.jpg'}`} alt="" />
        </div>
        <div className="conv-meta">
          <div className="conv-name">{persona === 'operator' ? 'Оператор поддержки' : 'Виртуальный ассистент'}</div>
          <div className="conv-status online">● {persona === 'operator' ? 'Оператор в курсе вашего вопроса' : 'Онлайн'}</div>
        </div>
        {messages.length > 0 && <button className="conv-clear" onClick={clear}>Очистить</button>}
      </div>

      <div className="screen-body chat-body" ref={chatBodyRef}>
        {messages.length === 0 && !waiting && (
          <div className="chat-empty">
            <div className="chat-empty-ic"><IconBot /></div>
            <div>
              <div className="chat-empty-tt">Чем помочь?</div>
              <div className="chat-empty-sub">Опишите проблему со связью, интернетом или списанием — разберёмся вместе</div>
            </div>
            <div className="chips">
              {SUGGESTED.map((s) => (
                <button key={s.label} type="button" className="chip" onClick={() => prefillMessage(s.text)}>
                  {s.label}
                </button>
              ))}
            </div>
          </div>
        )}

        {messages.map((m) => {
          if (m.steps) {
            return (
              <div key={m.id} className="diag-steps">
                {m.steps.map((label, i) => {
                  const active = !m.done && i === m.steps.length - 1;
                  return (
                    <div key={i} className={'diag-step' + (active ? '' : ' done')}>
                      {active ? <Hourglass /> : <span className="tick">✓</span>}<span>{label}</span>
                    </div>
                  );
                })}
              </div>
            );
          }
          const isUser = m.role === 'user';
          return (
            <React.Fragment key={m.id}>
              <div className={'msg ' + (isUser ? 'out' : 'in') + (m.error ? ' err' : '') + (m.system ? ' sys' : '')}>
                {m.card ? (
                  <div className="kv-card">
                    {m.card.title && <div className="kv-title">{m.card.title}</div>}
                    {m.card.rows.map((r, i) => (
                      <div key={i} className="kv-row"><span>{r.label}</span><b>{r.value}</b></div>
                    ))}
                  </div>
                ) : formatText(m.text)}
                {m.buttons && m.buttons.length > 0 && (
                  <div className="msg-actions-row">
                    {m.buttons.map((b, i) => (
                      <button key={i} className={'msg-action-btn' + (i > 0 ? ' secondary' : '')}
                        disabled={busy && b.kind !== 'link'} onClick={() => onButton(b)}>
                        {b.label}
                      </button>
                    ))}
                  </div>
                )}
                <span className="t">{m.time}</span>
              </div>
              {!isUser && !m.system && (
                <div className="msg-actions">
                  <button className={'msg-action' + (copiedId === m.id ? ' done' : '')} onClick={() => copy(m)}>
                    {copiedId === m.id ? <IconCheck /> : <IconCopy />}
                    {copiedId === m.id ? 'Скопировано' : 'Копировать'}
                  </button>
                </div>
              )}
            </React.Fragment>
          );
        })}

        {waiting && <div className="typing"><span /><span /><span /></div>}
      </div>

      {voiceError && <p className="voice-error" role="status">{voiceError}</p>}
      <div className="inputbar">
        <textarea
          ref={inputRef}
          rows={1}
          value={draftMessage}
          onChange={(e) => setDraftMessage(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault();
              if (!listening) sendMessage();
            }
          }}
          placeholder="Задайте свой вопрос"
          aria-label="Текст сообщения"
        />
        {SpeechRecognition && window.isSecureContext && (
          <button type="button" className="voice-btn" onClick={toggleVoice} disabled={busy}
            aria-pressed={listening} aria-label={listening ? 'Остановить запись' : 'Голосовой ввод'}>
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
              <rect x="9" y="2" width="6" height="13" rx="3" />
              <path d="M5 10v2a7 7 0 0 0 14 0v-2M12 19v3m-4 0h8" />
            </svg>
          </button>
        )}
        <button className="send-btn" disabled={!draftMessage.trim() || busy || listening} onClick={() => sendMessage()} aria-label="Отправить">
          <IconSend />
        </button>
      </div>

      {topUp && <TopUpSheet amount={topUp.amount} onClose={() => setTopUp(null)}
        onDone={() => { setTopUp(null); push({ role: 'assistant', system: true, text: 'Если вы оплатили на странице оплаты, баланс уже обновился.' }); onProfileChanged?.(); }} />}
      {sheet && <ServiceSheet button={sheet} onDone={onServiceDone} onClose={() => setSheet(null)} />}
    </>
  );
}
