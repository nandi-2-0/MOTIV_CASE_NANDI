import React, { useState } from 'react';
import useDictation from '../useDictation';
import { searchKb } from '../stand';
import {
  FiSearch,
  FiMic,
  FiList,
  FiWifi,
  FiRepeat,
  FiMessageSquare,
  FiMail,
  FiMap,
  FiPhone,
  FiThumbsUp,
} from 'react-icons/fi';

const SOON_DAYS = 3;
const ACCENT = '#f37021';

export const SUPPORT_QUERIES = {
  services: 'Какие услуги подключены к моему номеру?',
  internet: 'У меня возникли проблемы с мобильным интернетом. Помогите разобраться',
  shortfall: 'Почему мне не хватает средств для списания по тарифу?',
  tariff: 'Хочу сменить тариф',
};

const money = (x) =>
  Number(x).toLocaleString('ru-RU', { minimumFractionDigits: 0, maximumFractionDigits: 2 });

function servicesWord(n) {
  const m10 = n % 10;
  const m100 = n % 100;
  if (m10 === 1 && m100 !== 11) return 'услуга';
  if (m10 >= 2 && m10 <= 4 && (m100 < 12 || m100 > 14)) return 'услуги';
  return 'услуг';
}

function parseRuDate(s) {
  if (!s || typeof s !== 'string') return null;
  const m = s.trim().match(/^(\d{2})\.(\d{2})\.(\d{4})$/);
  if (!m) return null;
  const d = new Date(Number(m[3]), Number(m[2]) - 1, Number(m[1]));
  return Number.isNaN(d.getTime()) ? null : d;
}

function startOfDay(d) {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate());
}

/** Списание «скоро»: ближайшие SOON_DAYS дней или абонплата уже не списана. */
function isChargeSoon(profile, plan) {
  if (profile?.roaming?.status_id === 3) return true;
  const next =
    parseRuDate(plan?.nextChargeDate) ||
    (profile?.roaming?.charge_date ? new Date(profile.roaming.charge_date) : null);
  if (!next || Number.isNaN(next.getTime())) return false;
  const today = startOfDay(new Date());
  const charge = startOfDay(next);
  const diffDays = Math.round((charge - today) / 86400000);
  return diffDays >= 0 && diffDays <= SOON_DAYS;
}

function shortfallInfo(profile) {
  if (!profile) return null;
  const b = profile.billing || {};
  const plan = (b.tariff && b.tariff.tariffPlan) || {};
  const balance = (b.balance || []).reduce((s, x) => s + (Number(x.sum) || 0), 0);
  const abon = Number(profile.roaming?.tariff?.constructor?.abon);
  if (!Number.isFinite(abon) || abon <= 0) return null;
  if (!isChargeSoon(profile, plan)) return null;
  const need = abon - balance;
  if (need <= 0) return null;
  return { need };
}

const iconProps = {
  size: 22,
  color: ACCENT,
  strokeWidth: 1.75,
  style: { flexShrink: 0 },
  'aria-hidden': true,
};

export default function SupportScreen({ profile, onOpenChat, onTopUp, onSuggestChat }) {
  const shortfall = shortfallInfo(profile);
  const services = (profile?.billing?.services?.service || []).filter((s) => !s.is_blocked);
  const servicesCount = services.length;
  const [query, setQuery] = useState('');
  const [articles, setArticles] = useState(null);
  const [searching, setSearching] = useState(false);
  const [searchError, setSearchError] = useState('');
  const runSearch = async (text) => {
    if (!text || searching) return;
    setSearching(true);
    setSearchError('');
    setArticles(null);
    try {
      const { results = [], supplement } = await searchKb(text);
      setArticles([...(Array.isArray(results) ? results : []), ...(supplement ? [supplement] : [])]);
    } catch (error) {
      setSearchError(error.status === 401
        ? 'Сессия истекла. Войдите заново, чтобы искать по базе знаний.'
        : 'Поиск временно недоступен. Попробуйте ещё раз.');
    } finally {
      setSearching(false);
    }
  };
  const { listening, voiceError, toggleVoice, stopVoice } = useDictation((transcript) => {
    const text = [query.trim(), transcript].filter(Boolean).join(' ').slice(0, 250);
    setQuery(text);
    runSearch(text);
  });

  const submitSearch = (event) => {
    event.preventDefault();
    stopVoice();
    runSearch(query.trim());
  };

  return (
    <div className="screen-body">
      <div className="topbar">
        <div className="topbar-title">Поддержка</div>
      </div>

      <form className="sup-search" onSubmit={submitSearch}>
        <button type="submit" className="sup-search-mic" aria-label="Искать"
          disabled={!query.trim() || searching}>
          <FiSearch
          className="sup-search-ic"
          size={20}
          color="#9a9a9a"
          strokeWidth={1.8}
          style={{ flexShrink: 0 }}
          aria-hidden="true"
          />
        </button>
        <input
          className="sup-search-input"
          type="search"
          enterKeyHint="search"
          maxLength={250}
          placeholder="Поиск по вопросам, тарифам и услугам..."
          value={query}
          disabled={searching}
          onChange={(event) => { stopVoice(); setQuery(event.target.value); setArticles(null); setSearchError(''); }}
          aria-label="Поиск по поддержке"
        />
        <button
          type="button"
          className="sup-search-mic"
          aria-label={listening ? 'Остановить запись' : 'Голосовой поиск'}
          aria-pressed={listening}
          onClick={toggleVoice}
          disabled={searching}
        >
          <FiMic size={20} strokeWidth={1.8} style={{ flexShrink: 0 }} aria-hidden="true" />
        </button>
      </form>

      {(searching || listening || searchError || voiceError) && (
        <p className="voice-error" role="status">
          {searching ? 'Ищем в базе знаний…' : searchError || voiceError || 'Слушаю…'}
        </p>
      )}
      {articles && <section className="sup-search-results" aria-label="Результаты поиска">
        {articles.length === 0 && <p>По этому запросу ничего не найдено.</p>}
        {articles.map((article, index) => (
          <details key={index}>
            <summary>{article.title || 'Статья базы знаний'}</summary>
            {article.text && <p>{article.text}</p>}
            {article.source === 'website' && article.url?.startsWith('https://motivtelecom.ru/') &&
              <a href={article.url} target="_blank" rel="noreferrer">Читать на сайте Мотива</a>}
          </details>
        ))}
        <button type="button" className="chip quick" onClick={() => onSuggestChat?.(query.trim())}>
          Спросить ассистента
        </button>
      </section>}

      <div className="sup-suggest">
        <div className="sup-suggest-tt">Возможно, вы ищете:</div>
        <div className="sup-suggest-row">
          <div className="sup-suggest-track">
            {shortfall && (
              <div
                className="sup-chip sup-chip-topup"
                role="button"
                tabIndex={0}
                onClick={() => onSuggestChat?.(SUPPORT_QUERIES.shortfall)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    onSuggestChat?.(SUPPORT_QUERIES.shortfall);
                  }
                }}
              >
                <div className="sup-chip-text">
                  Не хватает {money(shortfall.need)} ₽ до списания по тарифу
                </div>
                <div className="sup-chip-foot">
                  {onTopUp && <button
                    type="button"
                    className="sup-chip-btn"
                    onClick={(e) => {
                      e.stopPropagation();
                      onTopUp?.();
                    }}
                  >
                    Пополнить
                  </button>}
                  <svg
                    className="sup-chip-wallet"
                    width="36"
                    height="36"
                    viewBox="0 0 48 48"
                    fill="none"
                    style={{ flexShrink: 0 }}
                    aria-hidden="true"
                  >
                    <rect x="4" y="12" width="36" height="26" rx="5" fill="#fff" fillOpacity=".95" />
                    <path d="M4 18h36" stroke="#f37021" strokeWidth="3" />
                    <rect x="28" y="24" width="16" height="12" rx="3" fill="#f37021" />
                    <circle cx="36" cy="30" r="2.2" fill="#fff" />
                  </svg>
                </div>
              </div>
            )}

            <button
              type="button"
              className="sup-chip"
              onClick={() => onSuggestChat?.(SUPPORT_QUERIES.services)}
            >
              <div className="sup-chip-text">
                Проверить {servicesCount} подключенных {servicesWord(servicesCount)}
              </div>
              <FiList className="sup-chip-mark" {...iconProps} />
            </button>

            <button
              type="button"
              className="sup-chip"
              onClick={() => onSuggestChat?.(SUPPORT_QUERIES.internet)}
            >
              <div className="sup-chip-text">Проблемы с интернетом</div>
              <FiWifi className="sup-chip-mark" {...iconProps} />
            </button>

            <button
              type="button"
              className="sup-chip"
              onClick={() => onSuggestChat?.(SUPPORT_QUERIES.tariff)}
            >
              <div className="sup-chip-text">Смена тарифа</div>
              <FiRepeat className="sup-chip-mark" {...iconProps} />
            </button>
          </div>
        </div>
      </div>

      <div className="row" style={{ cursor: 'pointer' }} onClick={onOpenChat}>
        <div className="row-ic">
          <FiMessageSquare {...iconProps} />
        </div>
        <div>
          <div className="row-tt">Чат с ассистентом</div>
          <div className="row-sub">Ответы на вопросы по сервисам и услугам Мотив</div>
        </div>
      </div>

      <div className="row">
        <div className="row-ic">
          <FiMail {...iconProps} />
        </div>
        <div>
          <div className="row-tt">Мои обращения</div>
          <div className="row-sub">История Ваших обращений</div>
        </div>
      </div>

      <div className="row">
        <div className="row-ic">
          <FiMap {...iconProps} />
        </div>
        <div>
          <div className="row-tt">Офисы на карте</div>
          <div className="row-sub">Для самых важных операций</div>
        </div>
      </div>

      <div className="row">
        <div className="row-ic">
          <FiPhone {...iconProps} />
        </div>
        <div>
          <div className="row-tt">Позвонить в поддержку</div>
          <div className="row-sub">Бесплатно при нахождении на территории РФ</div>
        </div>
      </div>

      <div className="row">
        <div className="row-ic">
          <FiThumbsUp {...iconProps} />
        </div>
        <div>
          <div className="row-tt">Поделиться своим мнением</div>
          <div className="row-sub">Помогите нам стать лучше для Вас</div>
        </div>
      </div>

      <div className="version">Тестовый стенд ENIGMA HACK</div>
    </div>
  );
}
