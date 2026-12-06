import React, { useEffect, useMemo, useState } from 'react';
import { MapContainer, Marker, TileLayer, useMap } from 'react-leaflet';
import L from 'leaflet';
import { FiArrowLeft, FiChevronDown, FiCrosshair, FiMapPin, FiNavigation, FiPhone, FiSearch, FiX } from 'react-icons/fi';
import 'leaflet/dist/leaflet.css';
import {
  DEFAULT_CITY,
  OFFICES,
  cityOptions,
  distanceKm,
  formatDistance,
  normalizeText,
  officeMatches,
  officeStatus,
  phoneHref,
  routeHref,
  streetLine,
  weekLines,
} from '../offices';

const EKATERINBURG = [56.8389, 60.6057];
const PREVIEW = 3;
const GEO_OFF = 'Геолокация выключена. Включите её в браузере или на телефоне, чтобы увидеть себя и ближайший офис.';

function readGeoPermission() {
  if (!navigator.permissions?.query) return Promise.resolve('unknown');
  return navigator.permissions.query({ name: 'geolocation' })
    .then((status) => status.state)
    .catch(() => 'unknown');
}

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

function MapView({ offices, selected, user, meTick, onSelect }) {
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
      map.setView([offices[0].lat, offices[0].lon], 15);
      return;
    }
    map.fitBounds(offices.map((office) => [office.lat, office.lon]), { padding: [28, 28], maxZoom: 13 });
  }, [map, boundsKey, offices]);

  useEffect(() => {
    if (!selected) return;
    map.flyTo([selected.lat, selected.lon], Math.max(map.getZoom(), 15), { duration: 0.4 });
  }, [map, selected]);

  useEffect(() => {
    if (!meTick || !user) return;
    map.flyTo([user.lat, user.lon], 15, { duration: 0.45 });
  }, [map, meTick, user]);

  return (
    <>
      <TileLayer
        attribution='&copy; OpenStreetMap'
        url="https://tile.openstreetmap.org/{z}/{x}/{y}.png"
        referrerPolicy="strict-origin-when-cross-origin"
      />
      {user && <Marker position={[user.lat, user.lon]} icon={userIcon} title="Вы здесь" />}
      {offices.map((office) => (
        <Marker
          key={office.id}
          position={[office.lat, office.lon]}
          icon={pinIcon(selected?.id === office.id)}
          title={streetLine(office)}
          eventHandlers={{ click: () => onSelect(office.id) }}
        />
      ))}
    </>
  );
}

function sortOffices(offices, user) {
  if (!user) {
    return [...offices].sort((a, b) => streetLine(a).localeCompare(streetLine(b), 'ru'));
  }
  return [...offices].sort((a, b) =>
    distanceKm(user.lat, user.lon, a.lat, a.lon) - distanceKm(user.lat, user.lon, b.lat, b.lon),
  );
}

export default function OfficesScreen({ onBack }) {
  const cities = useMemo(() => cityOptions(), []);
  const [city, setCity] = useState(DEFAULT_CITY);
  const [pickingCity, setPickingCity] = useState(false);
  const [cityQuery, setCityQuery] = useState('');
  const [query, setQuery] = useState('');
  const [openOnly, setOpenOnly] = useState(false);
  const [selectedId, setSelectedId] = useState(null);
  const [limit, setLimit] = useState(PREVIEW);
  const [user, setUser] = useState(null);
  const [meTick, setMeTick] = useState(0);
  const [geoError, setGeoError] = useState('');
  const [locating, setLocating] = useState(false);

  useEffect(() => {
    if (!geoError) return undefined;
    const timer = setTimeout(() => setGeoError(''), 3000);
    return () => clearTimeout(timer);
  }, [geoError]);
  const now = useMemo(() => new Date(), []);

  const needle = normalizeText(query);
  const inCity = useMemo(
    () => sortOffices(OFFICES.filter((office) => office.city === city), user),
    [city, user],
  );
  const matched = useMemo(
    () => inCity.filter((office) =>
      (!needle || officeMatches(office, needle))
      && (!openOnly || officeStatus(office, now).open),
    ),
    [inCity, needle, openOnly, now],
  );
  const selected = matched.find((office) => office.id === selectedId)
    || inCity.find((office) => office.id === selectedId)
    || null;
  const listed = matched.slice(0, limit);
  const cityNeedle = normalizeText(cityQuery);
  const cityChoices = cities.filter((item) =>
    !cityNeedle || normalizeText(item.name).includes(cityNeedle) || normalizeText(item.region).includes(cityNeedle),
  );

  const chooseCity = (name) => {
    setCity(name);
    setQuery('');
    setSelectedId(null);
    setLimit(PREVIEW);
    setPickingCity(false);
    setCityQuery('');
  };

  const applyPosition = (here, selectNearest) => {
    setUser(here);
    const nearest = [...OFFICES].sort((a, b) =>
      distanceKm(here.lat, here.lon, a.lat, a.lon) - distanceKm(here.lat, here.lon, b.lat, b.lon),
    )[0];
    if (!nearest) return;
    setCity(nearest.city);
    setQuery('');
    setLimit(PREVIEW);
    if (selectNearest) {
      setOpenOnly(false);
      setSelectedId(nearest.id);
    }
  };

  useEffect(() => {
    if (!navigator.geolocation) return undefined;
    let cancelled = false;
    readGeoPermission().then((permission) => {
      if (cancelled || permission === 'denied') return;
      navigator.geolocation.getCurrentPosition(
        (position) => {
          if (cancelled) return;
          const here = { lat: position.coords.latitude, lon: position.coords.longitude };
          applyPosition(here, false);
          setMeTick((value) => value + 1);
        },
        () => {},
        { enableHighAccuracy: false, timeout: 3000, maximumAge: 60000 },
      );
    });
    return () => { cancelled = true; };
  }, []);

  const askPosition = (onHere) => {
    if (!navigator.geolocation) {
      setGeoError(GEO_OFF);
      return;
    }
    readGeoPermission().then((permission) => {
      if (permission === 'denied') {
        setLocating(false);
        setGeoError(GEO_OFF);
        return;
      }
      setLocating(true);
      setGeoError('');
      navigator.geolocation.getCurrentPosition(
        (position) => {
          setLocating(false);
          onHere({ lat: position.coords.latitude, lon: position.coords.longitude });
        },
        () => {
          setLocating(false);
          setGeoError(GEO_OFF);
        },
        { enableHighAccuracy: false, timeout: 3000, maximumAge: 60000 },
      );
    });
  };

  const showMe = () => {
    askPosition((here) => {
      applyPosition(here, false);
      setMeTick((value) => value + 1);
    });
  };

  const showNearest = () => {
    askPosition((here) => applyPosition(here, true));
  };

  return (
    <div className={'offices-screen' + (pickingCity ? ' is-picking' : '')}>
      <div className="topbar appeal-topbar">
        <button type="button" className="appeal-back" onClick={onBack} aria-label="Назад">
          <FiArrowLeft size={22} strokeWidth={1.8} aria-hidden="true" />
        </button>
        <div className="topbar-title">Офисы</div>
      </div>

      <div className="offices-city-row">
        <button type="button" className="offices-city" onClick={() => setPickingCity(true)}>
          {city}
          <FiChevronDown size={16} aria-hidden="true" />
        </button>
        <button
          type="button"
          className={'offices-open' + (openOnly ? ' is-on' : '')}
          aria-pressed={openOnly}
          onClick={() => { setOpenOnly((value) => !value); setSelectedId(null); setLimit(PREVIEW); }}
        >
          <span className="offices-switch" aria-hidden="true" />
          Сейчас открыты
        </button>
      </div>

      <label className="appeal-search offices-search">
        <FiSearch size={18} aria-hidden="true" />
        <input
          type="search"
          value={query}
          onChange={(event) => { setQuery(event.target.value); setSelectedId(null); setLimit(PREVIEW); }}
          placeholder="Улица"
          aria-label="Улица"
          autoComplete="off"
        />
        {query && (
          <button type="button" aria-label="Очистить" onClick={() => setQuery('')}>
            <FiX size={18} />
          </button>
        )}
      </label>

      <div className="offices-map">
        <MapContainer center={EKATERINBURG} zoom={12} zoomControl={false} className="offices-leaflet">
          <MapView offices={matched} selected={selected} user={user} meTick={meTick} onSelect={setSelectedId} />
        </MapContainer>
        <div className="offices-map-actions">
          {geoError && <div className="offices-geo-banner" role="status">{geoError}</div>}
          <button type="button" className="offices-me" onClick={showNearest} disabled={locating}>
            <FiMapPin size={16} aria-hidden="true" />
            Ближайший
          </button>
          <button type="button" className="offices-me" onClick={showMe} disabled={locating}>
            <FiCrosshair size={16} aria-hidden="true" />
            Где я
          </button>
        </div>
      </div>

      <div className="offices-sheet">
        {selected && (
          <OfficeDetail office={selected} user={user} now={now} onClose={() => setSelectedId(null)} />
        )}
        {!selected && matched.length === 0 && (
          <div className="offices-empty">Ничего не нашлось. Смените город или улицу.</div>
        )}
        {!selected && listed.map((office) => (
          <OfficeRow
            key={office.id}
            office={office}
            user={user}
            now={now}
            onOpen={() => setSelectedId(office.id)}
          />
        ))}
        {!selected && matched.length > listed.length && (
          <button type="button" className="offices-more" onClick={() => setLimit((value) => value + 5)}>
            Ещё {matched.length - listed.length}
          </button>
        )}
      </div>

      {pickingCity && (
        <div className="offices-cities">
          <div className="topbar appeal-topbar">
            <button type="button" className="appeal-back" onClick={() => setPickingCity(false)} aria-label="Назад">
              <FiArrowLeft size={22} strokeWidth={1.8} aria-hidden="true" />
            </button>
            <div className="topbar-title">Город</div>
          </div>
          <label className="appeal-search offices-search">
            <FiSearch size={18} aria-hidden="true" />
            <input
              type="search"
              value={cityQuery}
              onChange={(event) => setCityQuery(event.target.value)}
              placeholder="Название города"
              aria-label="Название города"
              autoComplete="off"
            />
          </label>
          <div className="offices-city-list">
            {cityChoices.map((item) => (
              <button
                key={item.name}
                type="button"
                className={'offices-city-item' + (item.name === city ? ' is-on' : '')}
                onClick={() => chooseCity(item.name)}
              >
                <span>{item.name}</span>
                <span>{item.count}</span>
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

function OfficeRow({ office, user, now, onOpen }) {
  const status = officeStatus(office, now);
  const km = user ? distanceKm(user.lat, user.lon, office.lat, office.lon) : null;
  return (
    <button type="button" className="office-row" onClick={onOpen}>
      <span className="office-row-top">
        <span>{streetLine(office)}</span>
        {km != null && <span className="office-row-km">{formatDistance(km)}</span>}
      </span>
      <span className={'office-row-status' + (status.open ? ' is-open' : '')}>{status.label}</span>
    </button>
  );
}

function OfficeDetail({ office, user, now, onClose }) {
  const status = officeStatus(office, now);
  const hours = weekLines(office.hours);
  const km = user ? distanceKm(user.lat, user.lon, office.lat, office.lon) : null;
  return (
    <div className="office-detail">
      <div className="office-row-top">
        <strong>{streetLine(office)}</strong>
        {km != null && <span className="office-row-km">{formatDistance(km)}</span>}
      </div>
      <div className={'office-row-status' + (status.open ? ' is-open' : '')}>{status.label}</div>
      <div className="office-hours">
        {hours.map((line) => (
          <div key={line.label} className="office-hours-row">
            <span>{line.label}</span>
            <span>{line.text}</span>
          </div>
        ))}
      </div>
      <div className="office-actions">
        <a className="office-action" href={phoneHref(office.phone)}>
          <FiPhone size={16} aria-hidden="true" />
          Позвонить
        </a>
        <a className="office-action" href={routeHref(office, user)} target="_blank" rel="noreferrer">
          <FiNavigation size={16} aria-hidden="true" />
          Маршрут
        </a>
      </div>
      <button type="button" className="offices-more" onClick={onClose}>К списку</button>
    </div>
  );
}
