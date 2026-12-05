import React, { useState, useEffect, useLayoutEffect, useRef, useCallback, useSyncExternalStore } from 'react';
import ActionFeedback, { rejected } from '../components/ActionFeedback';
import useActionScope from '../components/useActionScope';
import useDictation from '../useDictation';
import { runAgent } from '../agent';
import { closeAppeal, getSessionIdentity, getToken, handoff, resumeAppealChat, subscribeSession, withToken } from '../stand';
import { IconBack, IconBot, IconSend, IconCopy, IconCheck, IconChevronDown } from '../icons';
import FoxJumping from '../components/FoxJumping';
import ServiceSheet from '../components/ServiceSheet';
import TopUpSheet from '../components/TopUpSheet';
import VoiceRecordingBar from '../components/VoiceRecordingBar';
import MessageText from '../components/MessageText';

// label — что видно на чипе; text — что подставляется в поле (сейчас совпадает)
const SUGGESTED = [
  { label: 'Не работает интернет', text: 'Не работает интернет' },
  { label: 'Почему списались деньги?', text: 'Почему списались деньги?' },
  { label: 'Сколько у меня осталось ГБ?', text: 'Сколько у меня осталось ГБ?' },
];
const LATEST_MESSAGE_DISTANCE = 32;
const now = () => new Date().toLocaleTimeString('ru', { hour: '2-digit', minute: '2-digit' });
let seq = 0;
const nid = () => `${Date.now()}-${seq++}`;

function formatMsgTime(iso) {
  if (!iso) return now();
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return now();
  return d.toLocaleTimeString('ru', { hour: '2-digit', minute: '2-digit' });
}

/** Служебный мусор прогрева (промпт-факты), не показывать в ленте. */
function isResumeNoise(text) {
  const raw = String(text || '').toLowerCase();
  return raw.includes('подтверди готовность')
    || raw.includes('абонент вернулся к этому же диалогу')
    || raw.includes('кратко по истории:');
}

/** Сообщения обращения (Postgres) → лента чата. */
function mapAppealMessages(messages) {
  return (messages || [])
    .filter((m) => m && (m.role === 'user' || m.role === 'assistant') && String(m.text || '').trim())
    .filter((m) => m.kind !== 'resume' && !isResumeNoise(m.text))
    .map((m) => ({
      id: nid(),
      time: formatMsgTime(m.created_at),
      role: m.role === 'user' ? 'user' : 'assistant',
      text: m.text,
      system: m.kind === 'system',
      error: m.kind === 'error',
    }));
}

// Текст сообщения для истории, которую получает агент.
const asHistoryText = (m) => m.text
  || (m.card ? [m.card.title, ...(m.card.rows || []).map((r) => `${r.label}: ${r.value}`)].filter(Boolean).join('\n') : '');

function resizeDraft(el) {
  if (!el) return;
  el.style.height = 'auto';
  const borderHeight = el.offsetHeight - el.clientHeight;
  el.style.height = `${Math.min(el.scrollHeight + borderHeight, 120)}px`;
}

export default function ChatScreen({ seed, onConsumeSeed, resumeAppeal, onConsumeResume, onBack, onProfileChanged }) {
  const [messages, setMessages] = useState([]);
  const [draftMessage, setDraftMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [waiting, setWaiting] = useState(false);    // ждём первое событие от агента
  const [persona, setPersona] = useState('assistant');
  const [topUp, setTopUp] = useState(null);         // кнопка пополнения { kind: 'topup', amount }
  const [sheet, setSheet] = useState(null);         // кнопка услуги, для которой открыт диалог подтверждения
  const [copiedId, setCopiedId] = useState(null);
  const [followups, setFollowups] = useState(null);
  const [handoffOffer, setHandoffOffer] = useState(null);
  const [handoffPending, setHandoffPending] = useState(false);
  const [closeState, setCloseState] = useState(null);
  const [showJump, setShowJump] = useState(false);
  const closing = useRef(false);
  const activeTurn = useRef(null);
  const actionScope = useActionScope();
  const actionEpoch = useRef(0);
  const sessionIdentity = useSyncExternalStore(subscribeSession, getSessionIdentity);
  const followupTurn = useRef(0);
  const messagesRef = useRef(messages);
  messagesRef.current = messages;
  const draftRef = useRef(draftMessage);
  draftRef.current = draftMessage;
  const chatBodyRef = useRef(null);
  const followLatest = useRef(true);
  const previousContent = useRef({ messageId: null, followups: null, handoffOffer: null });
  const inputRef = useRef(null);
  const seeded = useRef(false);
  const { supported, listening, finishing, voiceError, startVoice, finishVoice, stopVoice } = useDictation((transcript) => {
    setDraftMessage((draft) => [draft.trimEnd(), transcript].filter(Boolean).join(' '));
  });

  useLayoutEffect(() => { resizeDraft(inputRef.current); }, [draftMessage]);
  useLayoutEffect(() => {
    const latest = messages[messages.length - 1];
    const previous = previousContent.current;
    const updatedBelow = (latest?.role === 'assistant' && latest.id !== previous.messageId)
      || (followups && followups !== previous.followups)
      || (handoffOffer && handoffOffer !== previous.handoffOffer);
    previousContent.current = { messageId: latest?.id, followups, handoffOffer };

    if (followLatest.current) {
      const body = chatBodyRef.current;
      body.scrollTop = body.scrollHeight;
      setShowJump(false);
    } else if (updatedBelow) {
      setShowJump(true);
    }
  }, [messages, waiting, busy, followups, handoffOffer, handoffPending, closeState]);

  const trackScroll = (event) => {
    const { scrollHeight, scrollTop, clientHeight } = event.currentTarget;
    followLatest.current = scrollHeight - clientHeight - scrollTop <= LATEST_MESSAGE_DISTANCE;
    if (followLatest.current) setShowJump(false);
  };

  const jumpToLatest = () => {
    const body = chatBodyRef.current;
    followLatest.current = true;
    body.scrollTop = body.scrollHeight;
    body.focus({ preventScroll: true });
    setShowJump(false);
  };

  const push = (m) => {
    const id = nid();
    setMessages((prev) => [...prev, { id, time: now(), ...m }]);
    return id;
  };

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

  const publishActionResult = (result, nextQuestion) => {
    followupTurn.current += 1;
    const answerId = push({ role: 'assistant', system: true, actionFeedback: result });
    setFollowups(nextQuestion ? {
      identity: getSessionIdentity(), answerId, questions: [nextQuestion],
    } : null);
  };

  const offerHandoff = useCallback((event) => {
    if (!actionScope.current() || actionScope.pending()) return;
    followupTurn.current += 1;
    setFollowups(null);
    setHandoffOffer({ event, identity: getSessionIdentity() });
  }, [actionScope]);

  const cancelHandoff = () => {
    if (!actionScope.current() || actionScope.pending()) return;
    setHandoffOffer(null);
    publishActionResult({ state: 'cancelled', text: 'Обращение оператору не отправлено.' });
  };

  const confirmHandoff = async () => {
    if (!handoffOffer || handoffOffer.identity !== getSessionIdentity() || !actionScope.begin()) return;
    const epoch = actionEpoch.current;
    const current = () => actionScope.current() && epoch === actionEpoch.current;
    const { event } = handoffOffer;
    const question = event.question || [...messagesRef.current].reverse().find((m) => m.role === 'user')?.text || '';
    setHandoffPending(true);
    try {
      const result = await handoff({ summary: event.summary || '', question, checked: event.checked || null, intent: event.intent || null });
      if (!current()) return;
      const ticket = result.ticket_id;
      if ((typeof ticket === 'string' && ticket.trim()) || (Number.isSafeInteger(ticket) && ticket > 0)) {
        setPersona('operator');
        publishActionResult({ state: 'success', text: `Обращение передано оператору. Номер обращения: ${ticket}.` },
          'Как проверить статус обращения?');
        onProfileChanged?.();
      } else {
        publishActionResult({ state: 'uncertain', text: 'Стенд не вернул номер обращения. Проверьте историю перед повторной передачей.' });
      }
    } catch (error) {
      if (!current()) return;
      publishActionResult(rejected(error)
        ? { state: 'error', text: error.message }
        : { state: 'uncertain', text: 'Не удалось подтвердить передачу. Проверьте историю перед повторной попыткой.' });
    } finally {
      actionScope.end();
      if (current()) {
        setHandoffOffer(null);
        setHandoffPending(false);
      }
    }
  };

  const trackTurn = useCallback(() => {
    let resolve;
    const done = new Promise((finish) => { resolve = finish; });
    activeTurn.current = done;
    return () => {
      if (activeTurn.current === done) activeTurn.current = null;
      resolve();
    };
  }, []);

  const sendMessage = useCallback(async (raw) => {
    const text = (raw !== undefined ? raw : draftRef.current).trim();
    if (!text || activeTurn.current || closing.current || closeState || listening || actionScope.pending()) return;
    followLatest.current = true;
    setHandoffOffer(null);
    const turn = ++followupTurn.current;
    setFollowups(null);
    setDraftMessage('');
    requestAnimationFrame(() => resizeDraft(inputRef.current));
    const history = messagesRef.current
      .filter((m) => m.role === 'user' && !m.system)
      .slice(-8)
      .map((m) => ({ role: m.role, content: asHistoryText(m).slice(0, 1000) }))
      .filter((m) => m.content);
    push({ role: 'user', text });

    if (persona === 'operator') {
      push({ role: 'assistant', system: true, text: 'Чат в тестовом режиме: здесь вам ответил бы оператор.' });
      return;
    }

    setBusy(true);
    setWaiting(true);
    const token = getToken();
    const identity = getSessionIdentity();
    const epoch = actionEpoch.current;
    const current = () => actionScope.current() && epoch === actionEpoch.current;
    const finish = trackTurn();
    let questions = [];
    let answerId;
    let completed = true;
    try {
      for await (const ev of runAgent({ message: text, history, token })) {
        if (token !== getToken() || identity !== getSessionIdentity()) {
          completed = false;
          break;
        }
        if (!current() || !ev || !ev.type || ev.type === 'status') continue;
        setWaiting(false);
        if (ev.type === 'message' || ev.type === 'card') {
          questions = Array.isArray(ev.followups)
            ? ev.followups.filter((question) => typeof question === 'string' && question.trim()).slice(0, 3)
            : [];
        }
        if (ev.type === 'message') {
          answerId = push({ role: 'assistant', text: ev.text, buttons: ev.buttons });
        } else if (ev.type === 'card') {
          answerId = push({ role: 'assistant', card: { title: ev.title, rows: ev.rows || [] }, buttons: ev.buttons });
        } else if (ev.type === 'handoff') {
          offerHandoff(ev);
        } else if (ev.type === 'error') {
          completed = false;
          push({ role: 'assistant', error: true, text: ev.text });
        }
      }
      if (current() && completed && answerId && questions.length && identity === getSessionIdentity()
          && token === getToken() && turn === followupTurn.current) {
        setFollowups({ identity, answerId, questions });
      }
    } catch (e) {
      if (current()) push({ role: 'assistant', error: true, text: `Агент недоступен: ${e.message}` });
    } finally {
      finish();
      if (current()) {
        setWaiting(false);
        setBusy(false);
      }
    }
  }, [closeState, listening, persona, actionScope, offerHandoff, trackTurn]);

  // seed с Поддержки / главной — только prefill, без автоотправки
  useEffect(() => {
    if (!seed || seeded.current || resumeAppeal) return;
    seeded.current = true;
    prefillMessage(seed);
    onConsumeSeed?.();
  }, [seed, resumeAppeal, prefillMessage, onConsumeSeed]);

  // Продолжение из «Мои обращения»: история + маркер UI + лиса, пока агент изучает контекст.
  useEffect(() => {
    if (!resumeAppeal?.id) return undefined;
    followupTurn.current += 1;
    setFollowups(null);
    const appeal = resumeAppeal;
    const history = mapAppealMessages(appeal.messages);
    setMessages([
      ...history,
      {
        id: nid(),
        time: now(),
        role: 'assistant',
        system: true,
        text: 'Продолжить чат',
        resumeMarker: true,
      },
    ]);
    setPersona('assistant');

    let cancelled = false;
    const epoch = actionEpoch.current;
    const current = () => !cancelled && actionScope.current() && epoch === actionEpoch.current;
    const finish = trackTurn();
    (async () => {
      setBusy(true);
      setWaiting(true);
      const token = getToken();
      try {
        for await (const ev of resumeAppealChat(appeal.id, token)) {
          if (cancelled || token !== getToken()) break;
          if (!current() || !ev || !ev.type || ev.type === 'status') continue;
          setWaiting(false);
          if (ev.type === 'message') {
            setMessages((prev) => [...prev, { id: nid(), time: now(), role: 'assistant', text: ev.text, buttons: ev.buttons }]);
          } else if (ev.type === 'error') {
            setMessages((prev) => [...prev, { id: nid(), time: now(), role: 'assistant', error: true, text: ev.text }]);
          }
        }
      } catch (e) {
        if (current()) {
          setMessages((prev) => [...prev, {
            id: nid(),
            time: now(),
            role: 'assistant',
            error: true,
            text: `Не удалось продолжить обращение: ${e.message}`,
          }]);
        }
      } finally {
        finish();
        if (current()) {
          setWaiting(false);
          setBusy(false);
          onConsumeResume?.();
        }
      }
    })();

    return () => { cancelled = true; };
  }, [resumeAppeal, onConsumeResume, actionScope, trackTurn]);

  const onButton = (b) => {
    if (closing.current || closeState) return;
    if (b.kind === 'reply') sendMessage(b.text || b.label);
    else if (b.kind === 'topup') setTopUp(b);
    else if (b.kind === 'service') setSheet(b);
    else if (b.kind === 'handoff' && persona !== 'operator') offerHandoff(b);
  };

  const finishSheet = (setOpen, result, nextQuestion) => {
    if (!actionScope.current()) return;
    setOpen(null);
    if (!result) return;
    publishActionResult(result, nextQuestion);
  };

  const copy = (m) => {
    navigator.clipboard?.writeText(asHistoryText(m)).catch(() => {});
    setCopiedId(m.id);
    setTimeout(() => setCopiedId(null), 1500);
  };

  const finishAppeal = async (leave = false) => {
    if (closing.current || actionScope.pending() || !actionScope.current()) return;
    if (leave && !messagesRef.current.length && !activeTurn.current && !closeState) {
      stopVoice();
      onBack();
      return;
    }

    closing.current = true;
    setCloseState('closing');
    actionEpoch.current += 1;
    followupTurn.current += 1;
    setWaiting(false);
    setFollowups(null);
    setHandoffOffer(null);
    setTopUp(null);
    setSheet(null);
    stopVoice();
    try {
      // Дочитываем старый поток, чтобы сервер успел записать его в прежнее обращение.
      await activeTurn.current;
      if (!actionScope.current()) return;
      await closeAppeal();
      if (!actionScope.current()) return;
      onConsumeResume?.();
      if (leave) {
        actionScope.close();
        onBack();
        return;
      }
      followLatest.current = true;
      setMessages([]);
      setDraftMessage('');
      setPersona('assistant');
      setCloseState(null);
    } catch (error) {
      if (actionScope.current()) setCloseState('failed');
    } finally {
      closing.current = false;
      if (actionScope.current()) setBusy(false);
    }
  };

  return (
    <>
      <div className="conv">
        <button className="conv-back" onClick={() => finishAppeal(true)} disabled={closeState === 'closing' || handoffPending} aria-label="Назад"><IconBack /></button>
        <div className="conv-av">
          <img src={`${process.env.PUBLIC_URL}/${persona === 'operator' ? 'operator.jpg' : 'assistent.jpg'}`} alt="" />
        </div>
        <div className="conv-meta">
          <div className="conv-name">{persona === 'operator' ? 'Оператор поддержки' : 'Виртуальный ассистент'}</div>
          <div className="conv-status online">● {persona === 'operator' ? 'Оператор в курсе вашего вопроса' : 'Онлайн'}</div>
        </div>
        {(messages.length > 0 || closeState) && (
          <button type="button" className="conv-clear" onClick={() => finishAppeal()}
            disabled={closeState === 'closing' || handoffPending}>
            {closeState === 'closing' ? 'Закрываем…' : closeState === 'failed' ? 'Повторить очистку' : 'Очистить'}
          </button>
        )}
      </div>

      <div className="screen-body chat-body" ref={chatBodyRef} onScroll={trackScroll}
        role="region" aria-label="Переписка" tabIndex={-1}>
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
          if (m.steps) return null;
          const isUser = m.role === 'user';
          const actions = (m.buttons || []).flatMap((button) => {
            if (button.kind !== 'link') return [button];
            const href = withToken(button.url);
            return href ? [{ ...button, href }] : [];
          });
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
                ) : m.actionFeedback ? (
                  <ActionFeedback state={m.actionFeedback.state}>{m.actionFeedback.text}</ActionFeedback>
                ) : <MessageText text={m.text} />}
                {actions.length > 0 && (
                  <div className="msg-actions-row">
                    {actions.map((b, i) => {
                      const className = 'msg-action-btn' + (i > 0 ? ' secondary' : '');
                      return b.kind === 'link' ? (
                        <a key={i} className={className} href={b.href} target="_blank" rel="noopener noreferrer">
                          {b.label}
                        </a>
                      ) : (
                        <button key={i} className={className} disabled={busy || handoffPending} onClick={() => onButton(b)}>
                          {b.label}
                        </button>
                      );
                    })}
                  </div>
                )}
                <span className="t">{m.time}</span>
              </div>
              {!busy && !resumeAppeal && followups?.answerId === m.id && followups.identity === sessionIdentity && (
                <div className="chat-followups" role="group" aria-label="Что спросить дальше">
                  {followups.questions.map((question) => (
                    <button key={question} type="button" className="msg-action-btn secondary chat-followup"
                      onClick={() => prefillMessage(question)}>
                      {question}
                    </button>
                  ))}
                </div>
              )}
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

        {handoffOffer?.identity === sessionIdentity && (
          <div className="msg in">
            {handoffPending ? (
              <ActionFeedback state="pending">Передаём обращение оператору…</ActionFeedback>
            ) : (
              <>
                Передать обращение оператору?
                <div className="msg-actions-row">
                  <button type="button" className="msg-action-btn" onClick={confirmHandoff}>Передать оператору</button>
                  <button type="button" className="msg-action-btn secondary" onClick={cancelHandoff}>Отмена</button>
                </div>
              </>
            )}
          </div>
        )}
        {waiting && <FoxJumping />}
        {closeState === 'closing' && <p className="version" role="status">Закрываем обращение…</p>}
        {closeState === 'failed' && (
          <p className="version" role="alert">Не удалось закрыть обращение. Повторите очистку, чтобы начать новый разговор.</p>
        )}
      </div>

      {showJump && (
        <div className="chat-jump">
          <button type="button" onClick={jumpToLatest}>
            К последним сообщениям <IconChevronDown aria-hidden="true" />
          </button>
        </div>
      )}
      {voiceError && <p className="voice-error" role="status">{voiceError}</p>}
      {listening ? (
        <VoiceRecordingBar finishing={finishing} onCancel={stopVoice} onStop={finishVoice} />
      ) : (
        <div className="inputbar">
          <textarea
            ref={inputRef}
            rows={1}
            maxLength={4000}
            value={draftMessage}
            disabled={Boolean(closeState)}
            onChange={(e) => setDraftMessage(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault();
                sendMessage();
              }
            }}
            placeholder="Задайте свой вопрос"
            aria-label="Текст сообщения"
          />
          {supported && (
            <button type="button" className="voice-btn" onClick={startVoice} disabled={busy || Boolean(closeState)}
              aria-label="Голосовой ввод">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
                <rect x="9" y="2" width="6" height="13" rx="3" />
                <path d="M5 10v2a7 7 0 0 0 14 0v-2M12 19v3m-4 0h8" />
              </svg>
            </button>
          )}
          <button className="send-btn" disabled={!draftMessage.trim() || busy || handoffPending || Boolean(closeState)} onClick={() => sendMessage()} aria-label="Отправить">
            <IconSend />
          </button>
        </div>
      )}

      {topUp && <TopUpSheet amount={topUp.amount} onConfirmed={onProfileChanged}
        onClose={(result) => finishSheet(setTopUp, result)}
        onDone={() => finishSheet(setTopUp, { state: 'success', text: 'Зачисление по этой ссылке подтверждено.' },
          'Какой у меня баланс?')} />}
      {sheet && <ServiceSheet button={sheet} onConfirmed={onProfileChanged}
        onClose={(result) => finishSheet(setSheet, result)}
        onDone={(result) => finishSheet(setSheet, result, 'Какие услуги подключены к моему номеру?')} />}
    </>
  );
}
