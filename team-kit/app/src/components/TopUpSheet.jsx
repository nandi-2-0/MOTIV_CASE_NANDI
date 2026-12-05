import React, { useEffect, useRef, useState } from 'react';
import { getProfile, createPaymentLink, getToken, STAND_URL, StandError, withToken } from '../stand';
import ActionFeedback, { rejected } from './ActionFeedback';
import useActionScope from './useActionScope';

const PRESETS = [100, 300, 500, 1000];
const money = (x) => Number(x).toLocaleString('ru-RU', { minimumFractionDigits: 0, maximumFractionDigits: 2 });

async function readPaymentStatus(id) {
  // 401 от стенда не сообщает статус платежа. Этот GET не обновляет сессию и не сбрасывает окно.
  const response = await fetch(`${STAND_URL}/payment/status/${encodeURIComponent(id)}`, {
    headers: { Authorization: `Bearer ${getToken()}` },
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw new StandError(response.status, result);
  return result;
}

export default function TopUpSheet({ amount: initial, onDone, onClose, onConfirmed }) {
  const [amount, setAmount] = useState(initial ? String(initial).replace('.', ',') : '');
  const [limit, setLimit] = useState(null);
  const [link, setLink] = useState(null);
  const [feedback, setFeedback] = useState(null);
  const [locked, setLocked] = useState(false);
  const [opened, setOpened] = useState(false);
  const opening = useRef(false);
  const scope = useActionScope();

  useEffect(() => {
    let active = true;
    getProfile().then((p) => { if (active && scope.current()) setLimit(p.payment_limit); }).catch(() => {});
    return () => { active = false; };
  }, [scope]);

  const value = Number(String(amount).replace(',', '.'));
  const valid = Number.isFinite(value) && value >= 1 && Math.abs(value * 100 - Math.round(value * 100)) < 1e-6;
  const busy = feedback?.state === 'pending';
  const show = (state, text) => setFeedback({ state, text });
  const close = () => {
    if (!scope.current()) return;
    const complete = feedback?.state === 'success';
    const result = link || scope.pending() || locked ? { state: 'uncertain', text: 'Окно оплаты закрыто. Зачисление не подтверждено.' }
        : { state: 'cancelled', text: 'Окно оплаты закрыто до получения ссылки.' };
    scope.close();
    if (complete) onDone?.(link);
    else onClose?.(result);
  };

  const create = async () => {
    if (!valid || link || locked || !scope.begin()) return;
    show('pending', 'Готовим ссылку на оплату…');
    try {
      const result = await createPaymentLink(Math.round(value * 100) / 100);
      if (!scope.current()) return;
      const href = withToken(result.url, true);
      if (!href || typeof result.payment_id !== 'string' || !result.payment_id) {
        setLocked(true);
        show('uncertain', 'Стенд не вернул действительную ссылку для оплаты и проверки.');
        return;
      }
      setLink({ ...result, href });
      setFeedback(null);
    } catch (error) {
      if (!scope.current()) return;
      if (rejected(error)) {
        show('error', error.status === 401
          ? 'Стенд отклонил запрос ссылки. Проверьте вход и попробуйте заново.'
          : error.message);
      } else {
        setLocked(true);
        show('uncertain', 'Не удалось получить ответ о ссылке. Запрос не будет повторён автоматически.');
      }
    } finally { scope.end(); }
  };

  const verify = async () => {
    if (!link || feedback?.state === 'success' || !scope.begin()) return;
    show('pending', 'Проверяем зачисление…');
    try {
      const result = await readPaymentStatus(link.payment_id);
      if (!scope.current()) return;
      if (result.paid !== true) {
        show('uncertain', 'Зачисление пока не подтверждено. Можно проверить статус позже.');
        return;
      }
      show('success', 'Зачисление по этой ссылке подтверждено.');
      onConfirmed?.();
    } catch (error) {
      if (!scope.current()) return;
      show('uncertain', error.status === 401
        ? 'Стенд отклонил проверку (401). Зачисление не подтверждено. Не оплачивайте повторно, если платёж уже отправлен.'
        : 'Не удалось проверить зачисление. Можно проверить статус позже.');
    } finally { scope.end(); }
  };

  return (
    <div className="sheet-backdrop" onClick={close}>
      <div className="sheet" role="dialog" aria-modal="true" aria-label="Пополнение баланса" onClick={(e) => e.stopPropagation()}>
        <div className="sheet-tt">{link ? `Оплата ${money(link.amount_rub ?? value)} ₽` : 'Пополнить баланс'}</div>
        {!link ? (
          <>
            <div className="presets">
              {PRESETS.map((preset) => (
                <button key={preset} type="button" className="btn-ghost" disabled={busy || locked}
                  onClick={() => setAmount(String(preset))}>{preset} ₽</button>
              ))}
            </div>
            <input className="code-input" style={{ letterSpacing: 0 }} value={amount} autoFocus inputMode="decimal"
              aria-label="Сумма пополнения" placeholder="Сумма, ₽" disabled={busy || locked}
              onChange={(e) => setAmount(e.target.value.replace(/[^\d.,]/g, ''))}
              onKeyDown={(e) => { if (e.key === 'Enter' && !e.repeat) create(); }} />
            {limit && <div className="sheet-note">Лимит пополнения — {money(limit.limit_rub)} ₽, осталось {money(limit.left_rub)} ₽.</div>}
          </>
        ) : feedback?.state !== 'success' && (
          <>
            <div className="sheet-note">После оплаты на странице стенда вернитесь сюда и проверьте зачисление.</div>
            {!opened && feedback?.state !== 'uncertain' && (
              <a className="btn-fill btn-block" style={{ textAlign: 'center', textDecoration: 'none' }}
                href={link.href} target="_blank" rel="noopener noreferrer" onClick={(event) => {
                  event.preventDefault();
                  if (!scope.current() || scope.pending() || opening.current) return;
                  opening.current = true;
                  window.open(link.href, '_blank', 'noopener,noreferrer');
                  setOpened(true);
                }}>Перейти к оплате</a>
            )}
          </>
        )}
        <ActionFeedback state={feedback?.state}>{feedback?.text}</ActionFeedback>
        <div className="sheet-btns">
          {!link && !locked && <button className="btn-fill" disabled={!valid || busy} onClick={create}>Продолжить</button>}
          {link && feedback?.state !== 'success' && <button className="btn-ghost" disabled={busy} onClick={verify}>Проверить оплату</button>}
          <button className="btn-ghost" onClick={close}>{feedback?.state === 'success' ? 'Готово' : link || locked || busy ? 'Закрыть' : 'Отмена'}</button>
        </div>
      </div>
    </div>
  );
}
