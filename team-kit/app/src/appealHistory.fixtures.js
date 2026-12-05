const record = (id, status, title, preview) => ({
  id, status, title, preview, message_count: 2, updated_at: '2026-12-05T05:10:00Z',
  messages: [{ role: 'user', text: 'Переписка ' + id, kind: 'message' }],
});

const firstAccount = [
  record('a-09', 'answered', 'Не проходит вызов', 'Тишина вместо гудков'),
  record('a-08', 'open', 'Исходящие вызовы', 'Гудков нет после набора номера'),
  record('a-07', 'answered', 'Оплата', 'Платёж за ноябрь'),
  record('a-06', 'answered', 'Оплата', 'Платёж за октябрь'),
  record('a-05', 'open', 'Лицевой счёт', 'Проверили реквизиты'),
  record('a-04', 'handed_off', 'Очень длинное название обращения о подключении связи за пределами домашнего региона', 'Уточняем условия'),
  record('a-03', 'answered', 'Настройка роутера', ''),
  ...Array.from({ length: 21 }, (_, i) =>
    record('a-other-' + (i + 1), 'open', 'Подключение связи ' + (i + 1), 'Заявка на подключение')),
];
const secondAccount = [
  record('b-02', 'handed_off', 'SIM-карта', 'Замена после утери'),
  record('b-01', 'answered', 'Мобильный интернет', 'Настройки точки доступа'),
];

module.exports = { firstAccount, secondAccount };
