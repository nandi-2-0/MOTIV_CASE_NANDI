import offices from './data/offices.json';

export const OFFICES = offices;

export const DEFAULT_CITY = 'Екатеринбург';

const DAY = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс'];

export function normalizeText(value) {
  return String(value || '')
    .normalize('NFC')
    .toLocaleLowerCase('ru')
    .replace(/ё/g, 'е')
    .replace(/\s+/g, ' ')
    .trim();
}

function minutes(hhmm) {
  const [hours, mins] = String(hhmm).split(':').map(Number);
  return hours * 60 + mins;
}

export function officeStatus(office, now = new Date()) {
  const slot = office.hours[(now.getDay() + 6) % 7];
  if (!slot || slot.closed || !slot.open) return { open: false, label: 'Выходной' };
  const current = now.getHours() * 60 + now.getMinutes();
  if (current < minutes(slot.open)) return { open: false, label: `Откроется в ${slot.open}` };
  if (slot.breakStart && current >= minutes(slot.breakStart) && current < minutes(slot.breakEnd)) {
    return { open: false, label: `Перерыв до ${slot.breakEnd}` };
  }
  if (current >= minutes(slot.close)) return { open: false, label: 'Уже закрыт' };
  return { open: true, label: `Открыт до ${slot.close}` };
}

function dayText(slot) {
  if (!slot || slot.closed || !slot.open) return 'выходной';
  const span = `${slot.open}–${slot.close}`;
  if (slot.breakStart) return `${span}, перерыв ${slot.breakStart}–${slot.breakEnd}`;
  return span;
}

export function weekLines(hours) {
  const lines = [];
  let index = 0;
  while (index < DAY.length) {
    const text = dayText(hours[index]);
    let end = index + 1;
    while (end < DAY.length && dayText(hours[end]) === text) end += 1;
    lines.push({
      label: end - 1 === index ? DAY[index] : `${DAY[index]}–${DAY[end - 1]}`,
      text,
    });
    index = end;
  }
  return lines;
}

export function officeMatches(office, query) {
  if (!query) return true;
  const haystack = normalizeText([
    office.city,
    office.address,
    office.regionTitle,
    ...(office.services || []),
  ].join(' '));
  return query.split(' ').every((part) => haystack.includes(part));
}

export function distanceKm(fromLat, fromLon, toLat, toLon) {
  const earth = 6371;
  const dLat = ((toLat - fromLat) * Math.PI) / 180;
  const dLon = ((toLon - fromLon) * Math.PI) / 180;
  const lat1 = (fromLat * Math.PI) / 180;
  const lat2 = (toLat * Math.PI) / 180;
  const a = Math.sin(dLat / 2) ** 2
    + Math.cos(lat1) * Math.cos(lat2) * Math.sin(dLon / 2) ** 2;
  return 2 * earth * Math.asin(Math.min(1, Math.sqrt(a)));
}

export function formatDistance(km) {
  if (km < 1) return `${Math.max(1, Math.round(km * 1000))} м`;
  if (km < 10) return `${km.toFixed(1).replace('.', ',')} км`;
  return `${Math.round(km)} км`;
}

export function streetLine(office) {
  const city = normalizeText(office.city);
  const kept = office.address.split(',').map((part) => part.trim()).filter((part) => {
    const text = normalizeText(part).replace(/^(г|село|пгт|поселок)\s+/, '');
    if (text === city || text.endsWith(` ${city}`)) return false;
    return !/(область|обл\b|округ|автономн|район|\bр-н\b|\bао\b)/.test(text);
  });
  return kept.join(', ') || office.address;
}

export function cityOptions() {
  const counts = new Map();
  for (const office of OFFICES) {
    const item = counts.get(office.city) || { name: office.city, region: office.regionTitle, count: 0 };
    item.count += 1;
    counts.set(office.city, item);
  }
  return [...counts.values()].sort((a, b) => a.name.localeCompare(b.name, 'ru'));
}

export function phoneHref(phone) {
  const digits = String(phone || '').replace(/[^\d+]/g, '');
  return digits ? `tel:${digits}` : '';
}

export function routeHref(office, from) {
  const destination = `${office.lat},${office.lon}`;
  const origin = from ? `${from.lat},${from.lon}~` : '~';
  return `https://yandex.ru/maps/?rtext=${origin}${destination}&rtt=auto`;
}
