import React, { useMemo } from 'react';

const money = (x) => Number(x).toLocaleString('ru-RU', {
  minimumFractionDigits: 0,
  maximumFractionDigits: 2,
});

function formatDate(value) {
  if (!value) return '—';
  if (/^\d{2}\.\d{2}\.\d{4}$/.test(value)) return value;
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return String(value);
  return d.toLocaleDateString('ru-RU', { day: '2-digit', month: 'short', year: 'numeric' });
}

function operationAmount(operation) {
  const raw = operation?.price ?? operation?.sum ?? operation?.amount;
  const value = Number(raw);
  return Number.isFinite(value) ? value : null;
}

/** Экран расходов: детализация и пополнения из GET /profile. */
export default function ExpensesScreen({ profile, error }) {
  const operations = useMemo(() => {
    const list = profile?.detalization?.operations;
    return Array.isArray(list) ? [...list].sort((a, b) => String(b.date || '').localeCompare(String(a.date || ''))) : [];
  }, [profile]);

  const payments = useMemo(() => {
    const list = profile?.billing?.payment;
    return Array.isArray(list) ? [...list].sort((a, b) => String(b.date || '').localeCompare(String(a.date || ''))) : [];
  }, [profile]);

  if (error) {
    return (
      <div className="screen-body">
        <div className="topbar"><div className="topbar-title">Расходы</div></div>
        <div className="card form-err">{error}</div>
      </div>
    );
  }
  if (!profile) {
    return (
      <div className="screen-body">
        <div className="topbar"><div className="topbar-title">Расходы</div></div>
        <div className="typing" style={{ margin: 24 }}><span /><span /><span /></div>
      </div>
    );
  }

  const spent = operations.reduce((sum, operation) => {
    const amount = operationAmount(operation);
    return amount != null ? sum + amount : sum;
  }, 0);
  const topped = payments.reduce((sum, payment) => sum + (Number(payment.sum) || 0), 0);

  return (
    <div className="screen-body">
      <div className="topbar"><div className="topbar-title">Расходы</div></div>

      <div className="card">
        <div className="bal-row">
          <div>
            <div className="expenses-label">Списания</div>
            <div className="bal-sum">{money(spent)} <span className="rub">₽</span></div>
          </div>
          <div className="expenses-side">
            <div className="expenses-label">Пополнения</div>
            <div className="expenses-in">+{money(topped)} ₽</div>
          </div>
        </div>
        <div className="bal-sub">По доступной детализации профиля</div>
      </div>

      <div className="card">
        <div className="t-name">Детализация</div>
        {operations.length === 0 ? (
          <div className="bal-sub">Операций пока нет</div>
        ) : (
          <div className="expenses-list">
            {operations.map((operation, index) => {
              const amount = operationAmount(operation);
              return (
                <div key={`${operation.date}-${operation.title}-${index}`} className="expenses-row">
                  <div>
                    <div className="expenses-row-tt">{operation.title || 'Операция'}</div>
                    <div className="expenses-row-sub">{formatDate(operation.date)}</div>
                  </div>
                  <div className="expenses-row-sum">
                    {amount != null ? `−${money(amount)} ₽` : '—'}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>

      {payments.length > 0 && (
        <div className="card">
          <div className="t-name">Поступления</div>
          <div className="expenses-list">
            {payments.map((payment, index) => (
              <div key={`${payment.date}-${payment.sum}-${index}`} className="expenses-row">
                <div>
                  <div className="expenses-row-tt">Пополнение</div>
                  <div className="expenses-row-sub">{formatDate(payment.date)}</div>
                </div>
                <div className="expenses-row-sum is-in">
                  +{money(payment.sum)} ₽
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
      <div style={{ height: 16 }} />
    </div>
  );
}
