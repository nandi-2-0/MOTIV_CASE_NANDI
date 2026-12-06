import React from 'react';

const money = (x) => Number(x).toLocaleString('ru-RU', { minimumFractionDigits: 0, maximumFractionDigits: 2 });

function formatDate(value) {
  if (!value) return '—';
  if (/^\d{2}\.\d{2}\.\d{4}$/.test(value)) return value;
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return String(value);
  return d.toLocaleDateString('ru-RU', { day: '2-digit', month: '2-digit', year: 'numeric' });
}

function Usage({ value, unit, nominal }) {
  const ratio = nominal ? Math.max(0, Math.min(1, Number(value) / Number(nominal))) : 1;
  return (
    <div className="usage">
      <div className="ring">
        <svg viewBox="0 0 100 100">
          <circle cx="50" cy="50" r="42" fill="none" stroke="#3a3a3a" strokeWidth="7" />
          <circle
            cx="50" cy="50" r="42" fill="none" stroke="#f37021" strokeWidth="7"
            strokeLinecap="round" strokeDasharray="263.9" strokeDashoffset={263.9 * (1 - ratio)}
            transform="rotate(-90 50 50)"
          />
        </svg>
        <div className="ring-val"><b>{value}</b><span>{unit}</span></div>
      </div>
      <div className="usage-cap">{nominal ? `из ${nominal} ${unit}` : 'безлимит'}</div>
    </div>
  );
}

/** Экран тарифа: план, пакеты и подключенные услуги из GET /profile. */
export default function TariffScreen({ profile, error }) {
  if (error) {
    return (
      <div className="screen-body">
        <div className="topbar"><div className="topbar-title">Тариф</div></div>
        <div className="card form-err">{error}</div>
      </div>
    );
  }
  if (!profile) {
    return (
      <div className="screen-body">
        <div className="topbar"><div className="topbar-title">Тариф</div></div>
        <div className="typing" style={{ margin: 24 }}><span /><span /><span /></div>
      </div>
    );
  }

  const billing = profile.billing || {};
  const plan = (billing.tariff && billing.tariff.tariffPlan) || {};
  const abon = profile.roaming?.tariff?.constructor?.abon;
  const packs = billing.resourcePack || [];
  const pick = (unit) => packs.find((pack) => pack.unit_name === unit);
  const services = (billing.services?.service || []).filter((service) => !service.is_blocked);

  return (
    <div className="screen-body">
      <div className="topbar"><div className="topbar-title">Тариф</div></div>

      <div className="card">
        <div className="t-name">Тариф «{plan.name || '—'}»</div>
        <div className="bal-sub">
          Абонплата {abon != null && abon !== '' ? `${money(abon)} ₽` : '—'}
          {plan.nextChargeDate ? ` · следующее списание ${plan.nextChargeDate}` : ''}
        </div>
        {plan.lastChargeDate && (
          <div className="t-note">Последнее списание {plan.lastChargeDate}</div>
        )}
        <div className="usages">
          {[['Гб', 'Гб'], ['Мин', 'Мин'], ['SMS', 'Смс']].map(([unit, label]) => {
            const pack = pick(unit);
            return (
              <Usage
                key={unit}
                value={pack ? pack.volume : '—'}
                unit={label}
                nominal={pack ? pack.nominal : null}
              />
            );
          })}
        </div>
      </div>

      <div className="card">
        <div className="t-name">Подключённые услуги</div>
        {services.length === 0 ? (
          <div className="bal-sub">Пока нет активных услуг</div>
        ) : (
          <div className="tariff-list">
            {services.map((service) => (
              <div key={service.id || service.fullName} className="tariff-row">
                <div>
                  <div className="tariff-row-tt">{service.fullName || service.name || 'Услуга'}</div>
                  {service.startDate && (
                    <div className="tariff-row-sub">с {formatDate(service.startDate)}</div>
                  )}
                </div>
                <span className="tariff-row-badge">Активна</span>
              </div>
            ))}
          </div>
        )}
      </div>
      <div style={{ height: 16 }} />
    </div>
  );
}
