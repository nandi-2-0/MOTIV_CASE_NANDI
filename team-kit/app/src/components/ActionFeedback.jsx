import React from 'react';

const labels = {
  pending: 'Ожидание',
  success: 'Подтверждено',
  cancelled: 'Отменено',
  error: 'Ошибка',
  uncertain: 'Результат не подтверждён',
};

export default function ActionFeedback({ state, children }) {
  if (!state) return null;
  return (
    <div className={state === 'error' ? 'form-err' : 'sheet-note'}
      role={state === 'error' ? 'alert' : 'status'}>
      <strong>{labels[state]}.</strong>{' '}{children}
    </div>
  );
}

export function rejected(error) {
  return error?.status >= 400 && error.status < 500 && error.status !== 408;
}
