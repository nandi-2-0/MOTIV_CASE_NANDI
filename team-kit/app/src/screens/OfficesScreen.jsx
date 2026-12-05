import React, { useEffect, useMemo, useState } from 'react';
import { MapContainer, Marker, TileLayer, useMap } from 'react-leaflet';
import L from 'leaflet';
import { FiArrowLeft, FiCrosshair, FiMapPin, FiNavigation, FiPhone, FiSearch, FiX } from 'react-icons/fi';
import 'leaflet/dist/leaflet.css';
import {
  OFFICE_REGIONS,
  OFFICES,
  distanceKm,
  formatDistance,
  normalizeText,
  officeMatches,
  officeStatus,
  phoneHref,
  routeHref,
  weekLines,
} from '../offices';

const EKATERINBURG = [56.8389, 60.6057];

function pinIcon(active) {
  return L.divIcon({
    className: 'office-pin',
    html: `<span class="${active ? 'is-on' : ''}"></span>`,
    iconSize: active ? [22, 22] : [16, 16],
    iconAnchor: active ? [11, 11] : [8, 8],
  });
}

const userIcon = L.divIcon({
  className: 'office-pin office-pin-user',
  html: '<span></span>',
  iconSize: [16, 16],
  iconAnchor: [8, 8],
});

function MapView({ offices, selected, user, onSelect }) {
  const map = useMap();
  const boundsKey = offices.map((office) => office.id).join(',');

  useEffect(() => {
    map.attributionControl?.setPrefix(false);
    const timer = setTimeout(() => map.invalidateSize(), 80);
    return () => clearTimeout(timer);
  }, [map]);

  useEffect(() => {
    if (!offices.length) return;
    if (offices.length === 1) {
      map.setView([offices[0].lat, offices[0].lon], 14);
      return;
    }
    map.fitBounds(offices.map((office) => [office.lat, office.lon]), { padding: [28, 28], maxZoom: 12 });
  }, [map, boundsKey, offices]);

  useEffect(() => {
    if (!selected) return;
    map.flyTo([selected.lat, selected.lon], Math.max(map.getZoom(), 14), { duration: 0.45 });
  }, [map, selected]);

  return (
    <>
      <TileLayer
        attribution='&copy; OpenStreetMap'
        url="https://tile.openstreetmap.org/{z}/{x}/{y}.png"
      />
      {user && <Marker position={[user.lat, user.lon]} icon={userIcon} title="Вы здесь" />}
      {offices.map((office) => (
        <Marker
          key={office.id}
          position={[office.lat, office.lon]}
          icon={pinIcon(selected?.id === office.id)}
          title={office.address}
          eventHandlers={{ click: () => onSelect(office.id) }}
        />
      ))}
    </>
  );
}

function OfficeMap({ offices, selected, user, onSelect }) {
  return (
    <MapContainer
      center={EKATERINBURG}
      zoom={11}
      zoomControl={false}
      className="offices-leaflet"
    >
      <MapView offices={offices} selected={selected} user={user} onSelect={onSelect} />
    </MapContainer>
  );
}

export default function OfficesScreen({ onBack }) {
  const [query, setQuery] = useState('');
  const [regionId, setRegionId] = useState(66);
  const [openOnly, setOpenOnly] = useState(false);
  const [selectedId, setSelectedId] = useState(null);
  const [user, setUser] = useState(null);
  const [geoError, setGeoError] = useState('');
  const now = useMemo(() => new Date(), []);

  const needle = normalizeText(query);
  const visible = useMemo(() => {
    const next = OFFICES.filter((office) =>
      (regionId === 'all' || office.regionId === regionId)
      && officeMatches(office, needle)
      && (!openOnly || officeStatus(office, now).open),
    );
    if (!user) return next;
    return [...next].sort((a, b) =>
      distanceKm(user.lat, user.lon, a.lat, a.lon) - distanceKm(user.lat, user.lon, b.lat, b.lon),
    );
  }, [needle, regionId, openOnly, user, now]);

  const selected = visible.find((office) => office.id === selectedId) || null;

  useEffect(() => {
    if (!selectedId) return;
    document.getElementById(`office-${selectedId}`)?.scrollIntoView({ block: 'nearest' });
  }, [selectedId]);

  useEffect(() => {
    const selectedChip = document.querySelector('.offices-chips [aria-selected="true"]');
    const row = selectedChip?.parentElement;
    if (!selectedChip || !row) return;
    const left = selectedChip.offsetLeft - (row.clientWidth - selectedChip.offsetWidth) / 2;
    row.scrollTo({ left: Math.max(0, left) });
  }, [regionId]);

  const locate = () => {
    if (!navigator.geolocation) {
      setGeoError('Браузер не отдал геолокацию');
      return;
    }
    setGeoError('');
    navigator.geolocation.getCurrentPosition(
      (position) => {
        const here = { lat: position.coords.latitude, lon: position.coords.longitude };
        setUser(here);
        const nearest = [...OFFICES].sort((a, b) =>
          distanceKm(here.lat, here.lon, a.lat, a.lon) - distanceKm(here.lat, here.lon, b.lat, b.lon),
        )[0];
        if (nearest) {
          setRegionId('all');
          setOpenOnly(false);
          setSelectedId(nearest.id);
        }
      },
      () => setGeoError('Не удалось определить, где вы'),
      { enableHighAccuracy: false, timeout: 8000, maximumAge: 60000 },
    );
  };

  return (
    <div className="offices-screen">
      <div className="topbar appeal-topbar">
        <button type="button" className="appeal-back" onClick={onBack} aria-label="Назад">
          <FiArrowLeft size={22} strokeWidth={1.8} aria-hidden="true" />
        </button>
        <div className="topbar-title">Офисы</div>
      </div>

      <div className="offices-tools">
        <label className="appeal-search">
          <FiSearch size={18} aria-hidden="true" />
          <input
            type="search"
            value={query}
            onChange={(event) => { setQuery(event.target.value); setSelectedId(null); }}
            placeholder="Город, улица или услуга"
            aria-label="Поиск офиса"
            autoComplete="off"
          />
          {query && (
            <button type="button" aria-label="Очистить поиск" onClick={() => setQuery('')}>
              <FiX size={18} />
            </button>
          )}
        </label>
        <div className="offices-chips" role="tablist" aria-label="Регион">
          {OFFICE_REGIONS.map((region) => (
            <button
              key={region.id}
              type="button"
              role="tab"
              aria-selected={regionId === region.id}
              className={'offices-chip' + (regionId === region.id ? ' is-on' : '')}
              onClick={() => { setRegionId(region.id); setSelectedId(null); }}
            >
              {region.title}
            </button>
          ))}
        </div>
        <div className="offices-chips">
          <button
            type="button"
            className={'offices-chip' + (openOnly ? ' is-on' : '')}
            aria-pressed={openOnly}
            onClick={() => { setOpenOnly((value) => !value); setSelectedId(null); }}
          >
            Открыто
          </button>
          <button type="button" className={'offices-chip' + (user ? ' is-on' : '')} onClick={locate}>
            <FiCrosshair size={14} aria-hidden="true" />
            Рядом
          </button>
        </div>
        {geoError && <div className="offices-note" role="status">{geoError}</div>}
      </div>

      <div className="offices-map">
        <OfficeMap offices={visible} selected={selected} user={user} onSelect={setSelectedId} />
      </div>

      <div className="offices-list" aria-label="Список офисов">
        <div className="offices-count">
          {visible.length === OFFICES.length
            ? `${OFFICES.length} офисов Мотив`
            : `${visible.length} из ${OFFICES.length}`}
        </div>
        {visible.length === 0 && (
          <div className="offices-empty">Ничего не нашлось. Сбросьте фильтр или поиск.</div>
        )}
        {visible.map((office) => {
          const status = officeStatus(office, now);
          const active = office.id === selected?.id;
          const km = user ? distanceKm(user.lat, user.lon, office.lat, office.lon) : null;
          return (
            <article id={'office-' + office.id} key={office.id} className={'office-card' + (active ? ' is-on' : '')}>
              <button type="button" className="office-card-main" onClick={() => setSelectedId(active ? null : office.id)}>
                <span className="office-card-top">
                  <span className="office-card-city">{office.city}</span>
                  {km != null && <span className="office-card-km">{formatDistance(km)}</span>}
                </span>
                <span className="office-card-addr">{office.address}</span>
                <span className={'office-card-status' + (status.open ? ' is-open' : '')}>{status.label}</span>
              </button>
              {active && (
                <div className="office-card-more">
                  <div className="office-hours">
                    {weekLines(office.hours).map((line) => (
                      <div key={line.label} className="office-hours-row">
                        <span>{line.label}</span>
                        <span>{line.text}</span>
                      </div>
                    ))}
                  </div>
                  {office.services.length > 0 && (
                    <div className="office-services">
                      {office.services.slice(0, 6).map((service) => (
                        <span key={service}>{service}</span>
                      ))}
                    </div>
                  )}
                  <div className="office-actions">
                    <a className="office-action" href={phoneHref(office.phone)}>
                      <FiPhone size={16} aria-hidden="true" />
                      Позвонить
                    </a>
                    <a className="office-action" href={routeHref(office)} target="_blank" rel="noreferrer">
                      <FiNavigation size={16} aria-hidden="true" />
                      Маршрут
                    </a>
                  </div>
                </div>
              )}
            </article>
          );
        })}
        <p className="offices-source">
          <FiMapPin size={13} aria-hidden="true" />
          Адреса и график с сайта Мотив
        </p>
      </div>
    </div>
  );
}
