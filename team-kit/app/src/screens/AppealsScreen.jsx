import React, { useEffect, useRef, useState } from 'react';
import { FiArrowLeft, FiChevronDown, FiChevronRight, FiMail, FiSearch, FiX } from 'react-icons/fi';
import { listAppeals } from '../stand';

const STATUS_LABEL = {
  open: 'В работе',
  answered: 'Есть ответ',
  handed_off: 'Передано оператору',
};

export const EMPTY_APPEAL_SEARCH = { query: '', status: 'all' };

function normalizeSearch(value = '') {
  return (value ?? '').normalize('NFC').toLocaleLowerCase('ru').replace(/ё/g, 'е').trim().replace(/\s+/g, ' ');
}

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

export default function AppealsScreen({ sessionIdentity, search, onSearchChange, onBack, onOpenAppeal }) {
  const [attempt, setAttempt] = useState(0);
  const [response, setResponse] = useState(null);
  const searchInput = useRef(null);

  useEffect(() => {
    let active = true;
    listAppeals()
      .then((data) => {
        const items = Array.isArray(data?.results) ? data.results : Array.isArray(data) ? data : [];
        if (active) setResponse({ sessionIdentity, attempt, items, error: '' });
      })
      .catch((error) => {
        if (active) {
          setResponse({ sessionIdentity, attempt, items: [], error: error.message || 'Не удалось загрузить обращения' });
        }
      });
    return () => { active = false; };
  }, [sessionIdentity, attempt]);

  const current = response?.sessionIdentity === sessionIdentity && response.attempt === attempt ? response : null;
  const items = current?.items ?? [];
  const query = normalizeSearch(search.query);
  const visible = items.filter((item) =>
    (search.status === 'all' || item.status === search.status) &&
    (!query || normalizeSearch(item.title).includes(query) || normalizeSearch(item.preview).includes(query)),
  );

  const clearQuery = () => {
    onSearchChange({ ...search, query: '' });
    searchInput.current?.focus();
  };

  return (
    <div className="screen-body appeals-screen">
      <div className="topbar appeal-topbar">
        <button type="button" className="appeal-back" onClick={onBack} aria-label="Назад">
          <FiArrowLeft size={22} strokeWidth={1.8} aria-hidden="true" />
        </button>
        <div className="topbar-title">Мои обращения</div>
      </div>

      {!current && <div className="appeal-status" role="status">Загружаем историю…</div>}
      {current?.error && (
        <div className="appeal-status appeal-status-err">
          <div role="alert">{current.error}</div>
          <button type="button" className="appeal-retry" onClick={() => setAttempt((previous) => previous + 1)}>
            Повторить
          </button>
        </div>
      )}
      {current && !current.error && items.length === 0 && (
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
      {items.length > 0 && (
        <div className="appeal-filters">
          <div className="appeal-search">
            <FiSearch size={18} aria-hidden="true" />
            <input ref={searchInput} type="search" aria-label="Поиск по заголовку и превью"
              placeholder="Поиск по обращениям" value={search.query}
              onChange={(event) => onSearchChange({ ...search, query: event.target.value })} />
            {search.query && (
              <button type="button" onClick={clearQuery} aria-label="Очистить поиск">
                <FiX size={20} aria-hidden="true" />
              </button>
            )}
          </div>
          <label className="appeal-status-filter">
            Статус
            <span>
              <select value={search.status}
                onChange={(event) => onSearchChange({ ...search, status: event.target.value })}>
                <option value="all">Все</option>
                {Object.entries(STATUS_LABEL).map(([status, label]) => (
                  <option value={status} key={status}>{label}</option>
                ))}
              </select>
              <FiChevronDown size={16} aria-hidden="true" />
            </span>
          </label>
        </div>
      )}
      {items.length > 0 && visible.length === 0 && (
        <div className="appeal-status">
          <div role="status">Обращения не найдены.</div>
          <button type="button" className="appeal-retry" onClick={() => onSearchChange(EMPTY_APPEAL_SEARCH)}>
            Сбросить поиск и фильтр
          </button>
        </div>
      )}
      {visible.length > 0 && (
        <div className="appeal-list">
          {visible.map((item) => (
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
