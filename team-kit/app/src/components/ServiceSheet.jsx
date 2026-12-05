import React, { useEffect, useState } from 'react';
import { getProfile, checkService, confirmService, phoneUrl } from '../stand';
import ActionFeedback, { rejected } from './ActionFeedback';
import useActionScope from './useActionScope';

const serviceFor = (profile, id) => profile.available_services?.find((item) => Number(item.id) === Number(id));

export default function ServiceSheet({ button, onDone, onClose, onConfirmed }) {
  const [step, setStep] = useState('loading');
  const [item, setItem] = useState(null);
  const [query, setQuery] = useState(null);
  const [code, setCode] = useState('');
  const [feedback, setFeedback] = useState(null);
  const scope = useActionScope();
  const serviceId = button.service_id;

  useEffect(() => {
    let active = true;
    getProfile().then((profile) => {
      if (!active || !scope.current()) return;
      const service = serviceFor(profile, serviceId);
      setItem(service);
      setStep(service ? 'review' : 'finished');
      if (!service) setFeedback({ state: 'error', text: 'Услуга недоступна для самостоятельного изменения.' });
    }).catch((error) => {
      if (!active || !scope.current()) return;
      setStep('finished');
      setFeedback({ state: 'error', text: error.message });
    });
    return () => { active = false; };
  }, [scope, serviceId]);

  const action = button.action === 'auto' ? (item?.is_active ? 'deactivate' : 'activate') : button.action;
  const verb = action === 'deactivate' ? 'Отключить' : 'Подключить';
  const show = (state, text) => setFeedback({ state, text });
  const busy = feedback?.state === 'pending';
  const close = () => {
    if (!scope.current()) return;
    const complete = feedback?.state === 'success';
    const result = step === 'finished' && feedback ? feedback
      : step === 'confirming'
        ? { state: 'uncertain', text: 'Окно закрыто во время подтверждения. Проверьте состояние услуги.' }
        : { state: 'cancelled', text: 'Изменение услуги не было подтверждено.' };
    scope.close();
    if (complete) onDone?.(result);
    else onClose?.(result);
  };

  const send = async () => {
    if (!item || step !== 'review' || !scope.begin()) return;
    show('pending', 'Запрашиваем код из SMS…');
    try {
      const result = await checkService(item.id, action, button.proposal_id);
      if (!scope.current()) return;
      if (typeof result.query_id !== 'string' || !result.query_id) {
        setStep('finished');
        show('uncertain', 'Стенд не подтвердил отправку кода. Запрос не будет повторён автоматически.');
        return;
      }
      setQuery(result.query_id);
      setCode('');
      setStep('code');
      setFeedback(null);
    } catch (error) {
      if (!scope.current()) return;
      const extra = error.body?.required_rub ? ` Нужно ${error.body.required_rub} ₽, на балансе ${error.body.balance_rub} ₽.` : '';
      if (rejected(error)) show('error', error.message + extra);
      else {
        setStep('finished');
        show('uncertain', 'Не удалось подтвердить отправку кода. Запрос не будет повторён автоматически.');
      }
    } finally { scope.end(); }
  };

  const confirm = async () => {
    if (step !== 'code' || code.length !== 6 || !scope.begin()) return;
    setStep('confirming');
    show('pending', 'Подтверждаем изменение услуги…');
    let accepted = false;
    try {
      const result = await confirmService(query, code);
      if (!scope.current()) return;
      if (result.ok === true) {
        accepted = true;
        const profile = await getProfile();
        if (!scope.current()) return;
        const service = serviceFor(profile, item.id);
        if (service?.is_active === (action === 'activate')) {
          show('success', result.message || 'Изменение услуги подтверждено по профилю.');
          onConfirmed?.();
        } else show('uncertain', 'Состояние услуги в профиле ещё не подтвердилось. Проверьте его позже.');
      } else show('uncertain', 'Стенд не подтвердил изменение услуги. Проверьте состояние услуги перед новой попыткой.');
      setStep('finished');
    } catch (error) {
      if (!scope.current()) return;
      if (!accepted && error.code === 10213) {
        setCode('');
        setStep('code');
        show('error', error.message);
      } else {
        setStep('finished');
        show(!accepted && rejected(error) ? 'error' : 'uncertain',
          `${error.message || 'Стенд не ответил.'} Проверьте состояние услуги перед новой попыткой.`);
      }
    } finally { scope.end(); }
  };

  const price = item?.price_rub ? `${item.price_rub} ₽, ${item.period}` : 'бесплатно';
  const codeStep = step === 'code' || step === 'confirming';
  return (
    <div className="sheet-backdrop" onClick={close}>
      <div className="sheet" role="dialog" aria-modal="true" aria-label="Изменение услуги" onClick={(e) => e.stopPropagation()}>
        <div className="sheet-tt">{codeStep ? 'Введите код из SMS' : item ? `${verb} «${item.name}»` : 'Действие с услугой'}</div>
        {step === 'loading' && <ActionFeedback state="pending">Проверяем условия услуги…</ActionFeedback>}
        {step === 'review' && (
          <>
            <div className="sheet-kv"><span>Стоимость</span><b>{action === 'deactivate' ? 'бесплатно' : price}</b></div>
            <div className="sheet-note">{item.conditions}</div>
            <div className="sheet-note">После нажатия придёт SMS с кодом подтверждения.</div>
          </>
        )}
        {codeStep && (
          <>
            <div className="sheet-note">
              Код отправлен на ваш номер.
              {process.env.REACT_APP_MOTIV_DEMO === '1' && (
                <> На стенде SMS приходит в{' '}<a href={phoneUrl()} target="_blank" rel="noopener noreferrer">телефон абонента</a>.</>
              )}
            </div>
            <input className="code-input" value={code} autoFocus inputMode="numeric" maxLength={6} disabled={busy}
              aria-label="Код из SMS" placeholder="••••••" onChange={(e) => setCode(e.target.value.replace(/\D/g, ''))}
              onKeyDown={(e) => { if (e.key === 'Enter' && !e.repeat) confirm(); }} />
          </>
        )}
        <ActionFeedback state={feedback?.state}>{feedback?.text}</ActionFeedback>
        <div className="sheet-btns">
          {step === 'review' && <button className="btn-fill" disabled={busy} onClick={send}>{verb}</button>}
          {codeStep && <button className="btn-fill" disabled={code.length !== 6 || busy} onClick={confirm}>Подтвердить</button>}
          <button className="btn-ghost" onClick={close}>{feedback?.state === 'success' ? 'Готово' : step === 'finished' || step === 'confirming' ? 'Закрыть' : 'Отмена'}</button>
        </div>
      </div>
    </div>
  );
}
