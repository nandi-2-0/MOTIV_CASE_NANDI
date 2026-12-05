import React, { useCallback, useEffect, useState } from 'react';
import { FiArrowLeft, FiChevronRight, FiMail } from 'react-icons/fi';
import { listAppeals } from '../stand';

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

export default function AppealsScreen({ onBack, onOpenAppeal }) {
  const [items, setItems] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  const load = useCallback(() => {
    setLoading(true);
    setError('');
    return listAppeals()
      .then((data) => {
        const list = Array.isArray(data?.results) ? data.results : Array.isArray(data) ? data : [];
        setItems(list);
      })
      .catch((e) => {
        setItems([]);
        setError(e.message || 'Не удалось загрузить обращения');
      })
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => { load(); }, [load]);

  return (
    <div className="screen-body appeals-screen">
      <div className="topbar appeal-topbar">
        <button type="button" className="appeal-back" onClick={onBack} aria-label="Назад">
          <FiArrowLeft size={22} strokeWidth={1.8} aria-hidden="true" />
        </button>
        <div className="topbar-title">Мои обращения</div>
      </div>

      {loading && <div className="appeal-status">Загружаем историю…</div>}
      {!loading && error && (
        <div className="appeal-status appeal-status-err">
          {error}
          <button type="button" className="appeal-retry" onClick={load}>Повторить</button>
        </div>
      )}
      {!loading && !error && items.length === 0 && (
        <div className="appeal-empty">
          <div className="appeal-empty-ic" aria-hidden="true">
            <FiMail size={28} strokeWidth={1.6} />
          </div>
          <div className="appeal-empty-tt">Пока нет обращений</div>
          <div className="appeal-empty-sub">
            Напишите ассистенту в чате — диалог появится здесь
          </div>
        </div>
      )}
      {!loading && items.length > 0 && (
        <div className="appeal-list">
          {items.map((item) => (
            <button
              key={item.id}
              type="button"
              className="appeal-item"
              onClick={() => onOpenAppeal?.(item.id)}
            >
              <div className="appeal-item-main">
                <div className="appeal-item-row">
                  <div className="appeal-item-tt">{item.title || 'Обращение'}</div>
                  <span className={`appeal-badge status-${item.status}`}>
                    {STATUS_LABEL[item.status] || item.status}
                  </span>
                </div>
                <div className="appeal-item-preview">{item.preview}</div>
                <div className="appeal-item-meta">
                  <span>{formatWhen(item.updated_at)}</span>
                  {item.message_count != null && (
                    <span>{item.message_count} сообщ.</span>
                  )}
                </div>
              </div>
              <FiChevronRight size={18} color="#8a8a8a" strokeWidth={1.8} aria-hidden="true" />
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
