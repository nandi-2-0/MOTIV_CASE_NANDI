import React, { useEffect, useState } from 'react';
import { FiArrowLeft } from 'react-icons/fi';
import { getAppeal } from '../stand';
import MessageText from '../components/MessageText';

const STATUS_LABEL = {
  open: 'В работе',
  answered: 'Есть ответ',
  handed_off: 'Передано оператору',
};

function formatWhen(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString('ru-RU', {
    day: '2-digit',
    month: 'short',
    hour: '2-digit',
    minute: '2-digit',
  });
}

export default function AppealDetail({ appealId, onBack, onContinueChat }) {
  const [appeal, setAppeal] = useState(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError('');
    getAppeal(appealId)
      .then((data) => {
        if (!cancelled) setAppeal(data);
      })
      .catch((e) => {
        if (!cancelled) {
          setAppeal(null);
          setError(e.message || 'Не удалось загрузить обращение');
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => { cancelled = true; };
  }, [appealId]);

  const canContinue = appeal && appeal.status !== 'handed_off';

  return (
    <div className="screen-body appeal-detail">
      <div className="topbar appeal-topbar">
        <button type="button" className="appeal-back" onClick={onBack} aria-label="Назад">
          <FiArrowLeft size={22} strokeWidth={1.8} aria-hidden="true" />
        </button>
        <div className="topbar-title">Обращение</div>
      </div>

      {loading && <div className="appeal-status">Загружаем…</div>}
      {!loading && error && <div className="appeal-status appeal-status-err">{error}</div>}
      {!loading && appeal && (
        <>
          <div className="appeal-detail-head">
            <div className="appeal-detail-tt">{appeal.title}</div>
            <div className="appeal-detail-meta">
              <span className={`appeal-badge status-${appeal.status}`}>
                {STATUS_LABEL[appeal.status] || appeal.status}
              </span>
              <span className="appeal-detail-date">{formatWhen(appeal.updated_at)}</span>
            </div>
            {appeal.ticket_id && (
              <div className="appeal-ticket">Номер обращения: {appeal.ticket_id}</div>
            )}
            {appeal.status === 'handed_off' && (
              <div className="appeal-handoff-note">
                Диалог передан оператору — продолжить в чате с ассистентом нельзя.
              </div>
            )}
          </div>

          <div className="appeal-thread">
            {(appeal.messages || []).map((m, i) => (
              <div
                key={`${m.created_at}-${i}`}
                className={
                  'appeal-bubble '
                  + (m.role === 'user' ? 'out' : 'in')
                  + (m.kind === 'error' ? ' err' : '')
                  + (m.kind === 'system' ? ' sys' : '')
                }
              >
                <div className="appeal-bubble-text">
                  {m.role === 'assistant' && m.kind === 'message'
                    ? <MessageText text={m.text} preserveWhitespace />
                    : m.text}
                </div>
                <span className="appeal-bubble-t">{formatWhen(m.created_at)}</span>
              </div>
            ))}
          </div>

          {canContinue && (
            <div className="appeal-continue-bar">
              <button
                type="button"
                className="appeal-continue-btn"
                onClick={() => onContinueChat?.(appeal)}
              >
                Продолжить чат
              </button>
            </div>
          )}
        </>
      )}
    </div>
  );
}
