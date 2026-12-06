import React, { useEffect, useRef, useState } from 'react';
import {
  FiSearch,
  FiMic,
  FiX,
  FiList,
  FiWifi,
  FiRepeat,
  FiMessageSquare,
  FiMail,
  FiMap,
  FiPhone,
  FiThumbsUp,
  FiChevronRight,
} from 'react-icons/fi';
import { searchKb } from '../stand';

const SOON_DAYS = 3;
const ACCENT = '#f37021';
const SEARCH_DEBOUNCE_MS = 280;
const SEARCH_MIN_LEN = 2;
const SEARCH_LIMIT = 5; // стенд/official_read: limit только 1…5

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

/** Согласование «подключенн*» с числом услуг. */
function connectedServicesWord(n) {
  const m10 = n % 10;
  const m100 = n % 100;
  if (m10 === 1 && m100 !== 11) return 'подключенная';
  if (m10 >= 2 && m10 <= 4 && (m100 < 12 || m100 > 14)) return 'подключенные';
  return 'подключенных';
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

function snippet(text, max = 120) {
  const one = String(text || '').replace(/\s+/g, ' ').trim();
  if (one.length <= max) return one;
  return `${one.slice(0, max - 1).trim()}…`;
}

/** Черновик в чат из статьи БЗ: тема по заголовку + место дописать свой вопрос. */
function draftFromArticle(article) {
  const title = String(article?.title || '').trim();
  if (!title) {
    return 'Статья из базы знаний не помогла. Хочу уточнить у агента: ';
  }
  return `Статья «${title}» не ответила на мой вопрос. Хочу уточнить у агента: `;
}

const iconProps = {
  size: 22,
  color: ACCENT,
  strokeWidth: 1.75,
  style: { flexShrink: 0 },
  'aria-hidden': true,
};

function AskAgentButton({ query, onClick }) {
  const q = (query || '').trim();
  if (!q) return null;
  return (
    <button type="button" className="sup-ask-agent" onClick={() => onClick(q)}>
      Спросить у агента: «{q}»
    </button>
  );
}

/** Текст статьи: абзацы и маркеры «- ». */
function formatArticleText(text) {
  const raw = String(text || '').replace(/\r\n/g, '\n').trim();
  if (!raw) return null;
  const blocks = raw.split(/\n{2,}/);
  return blocks.map((block, bi) => {
    const lines = block.split('\n').map((l) => l.trimEnd());
    const isList = lines.length > 0 && lines.every((l) => !l.trim() || /^[-•]\s+/.test(l.trim()));
    if (isList) {
      return (
        <ul key={bi} className="kb-sheet-list">
          {lines.filter((l) => l.trim()).map((line, li) => (
            <li key={li}>{line.trim().replace(/^[-•]\s+/, '')}</li>
          ))}
        </ul>
      );
    }
    return (
      <p key={bi} className="kb-sheet-p">
        {lines.map((line, li) => (
          <React.Fragment key={li}>
            {li > 0 && <br />}
            {/^[-•]\s+/.test(line.trim()) ? (
              <span className="kb-sheet-bullet">{line.trim().replace(/^[-•]\s+/, '')}</span>
            ) : (
              line
            )}
          </React.Fragment>
        ))}
      </p>
    );
  });
}

function ArticleSheet({ article, onClose, onAskAgent }) {
  if (!article) return null;
  return (
    <div className="sheet-backdrop" onClick={onClose}>
      <div className="sheet kb-sheet" onClick={(e) => e.stopPropagation()} role="dialog" aria-modal="true">
        <div className="kb-sheet-handle" aria-hidden="true" />
        <div className="kb-sheet-head">
          <div className="kb-sheet-head-row">
            <div className="kb-sheet-tt">{article.title || 'Статья'}</div>
            <button type="button" className="kb-sheet-close" onClick={onClose} aria-label="Закрыть">
              ×
            </button>
          </div>
          {article.section ? <span className="kb-sheet-badge">{article.section}</span> : null}
        </div>
        <div className="kb-sheet-scroll">
          {formatArticleText(article.text)}
        </div>
        <div className="kb-sheet-btns">
          <button
            type="button"
            className="kb-sheet-ask"
            onClick={() => onAskAgent(draftFromArticle(article))}
          >
            Спросить у ассистента
          </button>
        </div>
      </div>
    </div>
  );
}

export default function SupportScreen({ profile, onOpenChat, onOpenAppeals, onOpenOffices, onTopUp, onSuggestChat }) {
  const shortfall = shortfallInfo(profile);
  const services = (profile?.billing?.services?.service || []).filter((s) => !s.is_blocked);
  const servicesCount = services.length;

  const [query, setQuery] = useState('');
  const [results, setResults] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [article, setArticle] = useState(null);
  const [callSupportOpen, setCallSupportOpen] = useState(false);
  const [listening, setListening] = useState(false);
  const [speechError, setSpeechError] = useState('');
  const abortRef = useRef(null);
  const debounceRef = useRef(null);
  const recognitionRef = useRef(null);
  const voiceDraftRef = useRef('');
  const listeningRef = useRef(false);

  const trimmed = query.trim();
  const searching = trimmed.length >= SEARCH_MIN_LEN;

  const askAgent = (text) => {
    const draft = String(text || '').trim();
    setArticle(null);
    if (onSuggestChat) onSuggestChat(draft);
    else onOpenChat?.(draft || null);
  };

  const finishVoice = () => {
    const recognition = recognitionRef.current;
    recognitionRef.current = null;
    listeningRef.current = false;
    if (recognition) {
      // Снимаем обработчики, чтобы stop/abort не зацикливали состояние
      recognition.onresult = null;
      recognition.onerror = null;
      recognition.onend = null;
      recognition.onstart = null;
      try { recognition.stop(); } catch (_) { /* ignore */ }
      try { recognition.abort(); } catch (_) { /* ignore */ }
    }
    setListening(false);
    const draft = voiceDraftRef.current.trim();
    if (draft) setQuery(draft);
  };

  useEffect(() => () => {
    const recognition = recognitionRef.current;
    recognitionRef.current = null;
    listeningRef.current = false;
    if (!recognition) return;
    recognition.onresult = null;
    recognition.onerror = null;
    recognition.onend = null;
    recognition.onstart = null;
    try { recognition.stop(); } catch (_) { /* ignore */ }
    try { recognition.abort(); } catch (_) { /* ignore */ }
  }, []);

  const toggleVoiceSearch = () => {
    setSpeechError('');
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR) {
      setSpeechError('Голосовой ввод не поддерживается в этом браузере. Откройте Chrome или Edge.');
      return;
    }

    // Повторное нажатие завершает запись (по ref, не по React state)
    if (listeningRef.current || recognitionRef.current) {
      finishVoice();
      return;
    }

    const recognition = new SR();
    recognitionRef.current = recognition;
    voiceDraftRef.current = '';
    recognition.lang = 'ru-RU';
    recognition.interimResults = true;
    recognition.continuous = true;
    recognition.onstart = () => {
      if (recognitionRef.current !== recognition) return;
      listeningRef.current = true;
      setListening(true);
    };
    recognition.onerror = (ev) => {
      if (recognitionRef.current !== recognition) return;
      recognitionRef.current = null;
      listeningRef.current = false;
      setListening(false);
      if (ev.error === 'not-allowed' || ev.error === 'service-not-allowed') {
        setSpeechError('Нет доступа к микрофону. Разрешите его в настройках браузера.');
      } else if (ev.error !== 'aborted' && ev.error !== 'no-speech') {
        setSpeechError('Не удалось распознать речь. Попробуйте ещё раз.');
      }
    };
    recognition.onend = () => {
      if (recognitionRef.current !== recognition) return;
      recognitionRef.current = null;
      listeningRef.current = false;
      setListening(false);
      const draft = voiceDraftRef.current.trim();
      if (draft) setQuery(draft);
    };
    recognition.onresult = (ev) => {
      if (recognitionRef.current !== recognition) return;
      let text = '';
      for (let i = 0; i < ev.results.length; i += 1) {
        text += ev.results[i][0].transcript;
      }
      const next = text.trim();
      voiceDraftRef.current = next;
      setQuery(next);
    };
    try {
      recognition.start();
      listeningRef.current = true;
      setListening(true);
    } catch (_) {
      setSpeechError('Не удалось запустить распознавание речи.');
      listeningRef.current = false;
      setListening(false);
      recognitionRef.current = null;
    }
  };

  useEffect(() => {
    if (debounceRef.current) clearTimeout(debounceRef.current);
    if (abortRef.current) {
      abortRef.current.abort();
      abortRef.current = null;
    }

    if (trimmed.length < SEARCH_MIN_LEN) {
      setResults([]);
      setLoading(false);
      setError('');
      return undefined;
    }

    setLoading(true);
    setError('');
    debounceRef.current = setTimeout(() => {
      const ac = new AbortController();
      abortRef.current = ac;
      searchKb(trimmed, SEARCH_LIMIT, { signal: ac.signal })
        .then((data) => {
          const list = Array.isArray(data?.results) ? data.results : Array.isArray(data) ? data : [];
          setResults(list);
          setError('');
        })
        .catch((e) => {
          if (e?.name === 'AbortError') return;
          setResults([]);
          setError(e.message || 'Не удалось выполнить поиск');
        })
        .finally(() => {
          if (!ac.signal.aborted) setLoading(false);
        });
    }, SEARCH_DEBOUNCE_MS);

    return () => {
      if (debounceRef.current) clearTimeout(debounceRef.current);
      if (abortRef.current) abortRef.current.abort();
    };
  }, [trimmed]);

  return (
    <div className="screen-body">
      <div className="topbar">
        <div className="topbar-title">Поддержка</div>
      </div>

      <div className={`sup-search${listening ? ' is-listening' : ''}`}>
        <FiSearch
          className="sup-search-ic"
          size={20}
          color="#9a9a9a"
          strokeWidth={1.8}
          style={{ flexShrink: 0 }}
          aria-hidden="true"
        />
        <input
          className="sup-search-input"
          type="search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Поиск по вопросам, тарифам и услугам..."
          aria-label="Поиск по базе знаний"
          enterKeyHint="search"
          autoComplete="off"
        />
        {query ? (
          <button
            type="button"
            className="sup-search-clear"
            aria-label="Очистить поиск"
            onClick={() => { setQuery(''); setSpeechError(''); voiceDraftRef.current = ''; }}
          >
            <FiX size={20} strokeWidth={1.8} style={{ flexShrink: 0 }} aria-hidden="true" />
          </button>
        ) : null}
        <button
          type="button"
          className={'sup-search-mic' + (listening ? ' listening' : '')}
          aria-label={listening ? 'Остановить запись' : 'Голосовой поиск'}
          aria-pressed={listening}
          onClick={toggleVoiceSearch}
        >
          <FiMic size={20} strokeWidth={1.8} style={{ flexShrink: 0 }} aria-hidden="true" />
        </button>
      </div>
      {listening && <div className="sup-voice-hint">Слушаю… повторное нажатие завершит ввод</div>}
      {speechError && <div className="sup-voice-err">{speechError}</div>}

      {searching ? (
        <div className="kb-results">
          {loading && <div className="kb-status">Ищем в базе знаний…</div>}
          {!loading && error && (
            <div className="kb-status kb-status-err">
              {error}
              <div className="kb-status-hint">Можно сразу спросить у агента</div>
            </div>
          )}
          {!loading && !error && results.length === 0 && (
            <div className="kb-status">В базе знаний ничего не найдено</div>
          )}
          {!loading && results.length > 0 && (
            <div className="kb-list">
              {results.map((item) => (
                <button
                  key={item.id ?? `${item.article_id}-${item.section}-${item.score}`}
                  type="button"
                  className="kb-item"
                  onClick={() => setArticle(item)}
                >
                  <div className="kb-item-main">
                    <div className="kb-item-tt">{item.title || 'Статья'}</div>
                    {item.section && item.section !== item.title && (
                      <div className="kb-item-sec">{item.section}</div>
                    )}
                    <div className="kb-item-sn">{snippet(item.text)}</div>
                  </div>
                  <FiChevronRight size={18} color="#8a8a8a" strokeWidth={1.8} aria-hidden="true" />
                </button>
              ))}
            </div>
          )}
          <AskAgentButton query={trimmed} onClick={askAgent} />
        </div>
      ) : (
        <>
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
                      <button
                        type="button"
                        className="sup-chip-btn"
                        onClick={(e) => {
                          e.stopPropagation();
                          onTopUp?.();
                        }}
                      >
                        Пополнить
                      </button>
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
                    Проверить {servicesCount} {connectedServicesWord(servicesCount)} {servicesWord(servicesCount)}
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

          <div className="row" style={{ cursor: 'pointer' }} onClick={() => onOpenChat?.(null)}>
            <div className="row-ic">
              <FiMessageSquare {...iconProps} />
            </div>
            <div>
              <div className="row-tt">Чат с ассистентом</div>
              <div className="row-sub">Ответы на вопросы по сервисам и услугам Мотив</div>
            </div>
          </div>

          <div
            className="row"
            style={{ cursor: 'pointer' }}
            role="button"
            tabIndex={0}
            onClick={() => onOpenAppeals?.()}
            onKeyDown={(e) => {
              if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                onOpenAppeals?.();
              }
            }}
          >
            <div className="row-ic">
              <FiMail {...iconProps} />
            </div>
            <div>
              <div className="row-tt">Мои обращения</div>
              <div className="row-sub">История Ваших обращений</div>
            </div>
          </div>

          <div
            className="row"
            style={{ cursor: 'pointer' }}
            role="button"
            tabIndex={0}
            onClick={() => onOpenOffices?.()}
            onKeyDown={(e) => {
              if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                onOpenOffices?.();
              }
            }}
          >
            <div className="row-ic">
              <FiMap {...iconProps} />
            </div>
            <div>
              <div className="row-tt">Офисы на карте</div>
              <div className="row-sub">Ближайший салон на карте</div>
            </div>
          </div>

          <div
            className="row"
            style={{ cursor: 'pointer' }}
            role="button"
            tabIndex={0}
            onClick={() => setCallSupportOpen(true)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                setCallSupportOpen(true);
              }
            }}
          >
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
        </>
      )}

      <ArticleSheet
        article={article}
        onClose={() => setArticle(null)}
        onAskAgent={askAgent}
      />

      {callSupportOpen && (
        <div
          className="support-call-backdrop"
          role="presentation"
          onClick={() => setCallSupportOpen(false)}
        >
          <div
            className="support-call-modal"
            role="dialog"
            aria-modal="true"
            aria-labelledby="support-call-title"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="support-call-tt" id="support-call-title">Позвонить в поддержку</div>
            <div className="support-call-lines">
              <p>
                <a href="tel:111">111</a>
                {' — бесплатно с мобильного «Мотив».'}
              </p>
              <p>
                <a href="tel:88002400000">8 800 240-00-00</a>
                {' — бесплатно с любого телефона в РФ'}
              </p>
            </div>
            <button type="button" className="support-call-close" onClick={() => setCallSupportOpen(false)}>
              Закрыть
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
