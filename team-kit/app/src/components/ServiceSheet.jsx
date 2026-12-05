import React, { useEffect, useRef, useState } from 'react';
import { getProfile, getToken, checkService, confirmService, phoneUrl } from '../stand';

// Подтверждение действия с услугой: цена и условия → нажатие абонента → SMS-код → готово.
// Это единственное место, где приложение меняет услуги на стенде. Агент сюда не ходит:
// он только присылает кнопку { kind: 'service', service_id, action }.
export default function ServiceSheet({ button, onDone, onClose }) {
  const [step, setStep] = useState('loading'); // loading | confirm | sending | code | confirming
  const [item, setItem] = useState(null);
  const [action, setAction] = useState(button.action);
  const [query, setQuery] = useState(null);
  const [code, setCode] = useState('');
  const [error, setError] = useState('');
  const token = useRef(getToken());
  const pending = useRef(false);

  useEffect(() => {
    getProfile()
      .then((p) => {
        const it = (p.available_services || []).find((s) => s.id === Number(button.service_id));
        if (!it) {
          setError('Эта услуга не подключается и не отключается самостоятельно.');
        } else {
          setItem(it);
          if (button.action === 'auto') setAction(it.is_active ? 'deactivate' : 'activate');
        }
        setStep('confirm');
      })
      .catch((e) => { setError(e.message); setStep('confirm'); });
  }, [button]);

  const verb = action === 'deactivate' ? 'Отключить' : 'Подключить';

  const send = async () => {
    if (pending.current || token.current !== getToken()) return;
    pending.current = true;
    setError('');
    setStep('sending');
    try {
      const r = await checkService(item.id, action, button.proposal_id);
      setQuery(r);
      setCode('');
      setStep('code');
    } catch (e) {
      const extra = e.body && e.body.required_rub ? ` Нужно ${e.body.required_rub} ₽, на балансе ${e.body.balance_rub} ₽.` : '';
      setError(e.message + extra);
      setStep('confirm');
    } finally {
      pending.current = false;
    }
  };

  const confirm = async () => {
    if (pending.current || step !== 'code' || code.length !== 6 || token.current !== getToken()) return;
    pending.current = true;
    setError('');
    setStep('confirming');
    try {
      const r = await confirmService(query.query_id, code.trim());
      if (token.current !== getToken()) return;
      onDone(r, action);
    } catch (e) {
      setError(e.message);
      if (e.code === 10213) {
        setStep('code');
      } else {
        setError('Проверьте состояние услуги и при необходимости запросите её в чате заново.');
        onDone(null);
      }
    } finally {
      pending.current = false;
    }
  };

  const price = item && (item.price_rub ? `${item.price_rub} ₽, ${item.period}` : 'бесплатно');

  return (
    <div className="sheet-backdrop" onClick={onClose}>
      <div className="sheet" onClick={(e) => e.stopPropagation()}>
        {step === 'loading' && <div className="typing"><span /><span /><span /></div>}

        {(step === 'confirm' || step === 'sending') && (
          <>
            <div className="sheet-tt">{item ? `${verb} «${item.name}»?` : 'Действие с услугой'}</div>
            {item && (
              <>
                <div className="sheet-kv"><span>Стоимость</span><b>{action === 'deactivate' ? 'бесплатно' : price}</b></div>
                <div className="sheet-note">{item.conditions}</div>
                <div className="sheet-note">Мы отправим SMS с кодом подтверждения на ваш номер.</div>
              </>
            )}
            {error && <div className="form-err">{error}</div>}
            <div className="sheet-btns">
              {item && (
                <button className="btn-fill" disabled={step === 'sending'} onClick={send}>
                  {step === 'sending' ? 'Отправляем код…' : verb}
                </button>
              )}
              <button className="btn-ghost" onClick={onClose}>Отмена</button>
            </div>
          </>
        )}

        {(step === 'code' || step === 'confirming') && (
          <>
            <div className="sheet-tt">Введите код из SMS</div>
            <div className="sheet-note">
              Код отправлен на ваш номер.
              {process.env.REACT_APP_MOTIV_DEMO === '1' && (
                <> На стенде SMS приходят в{' '}
                  <a href={phoneUrl()} target="_blank" rel="noopener noreferrer">телефон абонента</a>.
                </>
              )}
            </div>
            <input className="code-input" value={code} autoFocus inputMode="numeric" maxLength={6}
              placeholder="••••••" onChange={(e) => setCode(e.target.value.replace(/\D/g, ''))}
              onKeyDown={(e) => e.key === 'Enter' && code.length === 6 && confirm()} />
            {error && <div className="form-err">{error}</div>}
            <div className="sheet-btns">
              <button className="btn-fill" disabled={code.length !== 6 || step === 'confirming'} onClick={confirm}>
                {step === 'confirming' ? 'Проверяем…' : 'Подтвердить'}
              </button>
              <button className="btn-ghost" onClick={onClose}>Отмена</button>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
