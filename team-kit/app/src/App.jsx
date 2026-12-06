import React, { Suspense, lazy, useState, useEffect, useCallback, useRef, useSyncExternalStore } from 'react';
import StatusBar from './components/StatusBar';
import TabBar from './components/TabBar';
import AccountMenu from './components/AccountMenu';
import TopUpSheet from './components/TopUpSheet';
import HomeScreen from './screens/HomeScreen';
import TariffScreen from './screens/TariffScreen';
import ExpensesScreen from './screens/ExpensesScreen';
import SupportScreen from './screens/SupportScreen';
import AppealsScreen, { EMPTY_APPEAL_SEARCH } from './screens/AppealsScreen';
import AppealDetail from './screens/AppealDetail';
import ChatScreen from './screens/ChatScreen';
import LoginScreen from './screens/LoginScreen';
import { getSessionIdentity, subscribeSession, getProfile, getToken, READ_ONLY } from './stand';
import { proactiveHint } from './agent';

// react-leaflet — ESM; подключаем карту лениво, чтобы Jest/обычный App не тащили его в общий бандл импортов.
const OfficesScreen = lazy(() => import('./screens/OfficesScreen'));

// Макет приложения Мотива: Главная (данные со стенда), Поддержка, чат с агентом.
export default function App() {
  const sessionIdentity = useSyncExternalStore(subscribeSession, getSessionIdentity);
  const authed = !!sessionIdentity;
  const [screen, setScreen] = useState('home');
  const [prev, setPrev] = useState('home');
  const [seed, setSeed] = useState(null);
  const [resumeAppeal, setResumeAppeal] = useState(null);
  const [openedAppeal, setOpenedAppeal] = useState(null);
  const [appealSearch, setAppealSearch] = useState(null);
  const appealId = openedAppeal?.identity === sessionIdentity ? openedAppeal?.id : null;
  const [profile, setProfile] = useState(null);
  const [profileError, setProfileError] = useState('');
  const [hint, setHint] = useState(null);
  const [hintDismissed, setHintDismissed] = useState(false);
  const [menu, setMenu] = useState(false);
  const [topUp, setTopUp] = useState(false);
  const [highlightServices, setHighlightServices] = useState(false);

  const profileRequest = useRef(0);
  const loadProfile = useCallback(async () => {
    const identity = getSessionIdentity();
    if (!identity) return null;
    const request = ++profileRequest.current;
    const isCurrent = () => identity === getSessionIdentity() && request === profileRequest.current;
    setProfileError('');
    try {
      const next = await getProfile();
      if (!isCurrent()) return null;
      setProfile(next);
      return next;
    } catch (error) {
      if (isCurrent()) {
        setProfileError(error.status ? error.message : 'Не удалось связаться со стендом.');
      }
      return null;
    }
  }, []);

  useEffect(() => {
    setProfile(null);
    setHint(null);
    setHintDismissed(false);
    setAppealSearch(null);
    setOpenedAppeal(null);
    if (!sessionIdentity) {
      setMenu(false);
      setSeed(null);
      setResumeAppeal(null);
      setTopUp(false);
      setScreen('home');
      return;
    }
    loadProfile();
  }, [sessionIdentity, loadProfile]);

  useEffect(() => {
    setHint(null);
    if (!authed || !profile || hintDismissed || profileError) return undefined;
    const token = getToken();
    let active = true;
    proactiveHint({ profile, token }).then((next) => {
      if (active && sessionIdentity === getSessionIdentity() && token === getToken()) setHint(next);
    }).catch(() => {});
    return () => { active = false; };
  }, [authed, sessionIdentity, profile, hintDismissed, profileError]);

  // Вернулись со страницы оплаты (или из «телефона абонента») — подтягиваем свежий профиль.
  useEffect(() => {
    if (!authed) return undefined;
    const onVisible = () => { if (document.visibilityState === 'visible') loadProfile(); };
    document.addEventListener('visibilitychange', onVisible);
    window.addEventListener('focus', onVisible);
    return () => { document.removeEventListener('visibilitychange', onVisible); window.removeEventListener('focus', onVisible); };
  }, [authed, loadProfile]);

  const goChat = (text = null, from = 'home') => {
    setResumeAppeal(null);
    setSeed(text);
    setPrev(from);
    setScreen('chat');
  };
  const goAppeals = () => { setOpenedAppeal(null); setPrev('support'); setScreen('appeals'); };
  const goOffices = () => { setPrev('support'); setScreen('offices'); };
  const goAppeal = (id) => { setOpenedAppeal({ identity: sessionIdentity, id }); setPrev('appeals'); setScreen('appeal'); };
  const goResumeChat = (appeal) => {
    setSeed(null);
    setResumeAppeal(appeal);
    setOpenedAppeal(null);
    // Назад из продолженного чата — в список «Мои обращения», не в карточку.
    setPrev('appeals');
    setScreen('chat');
  };
  const consumeResume = useCallback(() => setResumeAppeal(null), []);
  const consumeSeed = useCallback(() => setSeed(null), []);
  useEffect(() => {
    if (screen !== 'chat' && screen !== 'appeals' && screen !== 'appeal' && screen !== 'offices') return undefined;
    window.history.pushState({ screen }, '');
    const onPop = () => {
      if (screen === 'appeal') setScreen('appeals');
      else setScreen(prev);
    };
    window.addEventListener('popstate', onPop);
    return () => window.removeEventListener('popstate', onPop);
  }, [screen, prev]);

  return (
    <div className="stage">
      <div className="frame">
        <div className="screen">
          <StatusBar />
          {!authed && (READ_ONLY || process.env.REACT_APP_MOTIV_DEMO === '1'
            ? <LoginScreen onLogin={() => { setScreen('home'); }} />
            : <p className="version">Откройте поддержку в приложении Мотива.</p>)}

          {authed && screen === 'home' && (
            <>
              <HomeScreen profile={profile} error={profileError} hint={hint}
                highlightServices={highlightServices}
                onHighlightServicesDone={() => setHighlightServices(false)}
                onHint={(h) => { setHintDismissed(true); goChat(h.message || null, 'home'); }} onOpenMenu={() => setMenu(true)}
                onTopUp={READ_ONLY ? undefined : () => setTopUp(true)} />
              {profileError && <button type="button" className="btn-fill" onClick={loadProfile}>Повторить попытку</button>}
              <TabBar active="home" onNavigate={setScreen} />
            </>
          )}
          {authed && screen === 'tariff' && (
            <>
              <TariffScreen profile={profile} error={profileError} />
              {profileError && <button type="button" className="btn-fill" onClick={loadProfile}>Повторить попытку</button>}
              <TabBar active="tariff" onNavigate={setScreen} />
            </>
          )}
          {authed && screen === 'expenses' && (
            <>
              <ExpensesScreen profile={profile} error={profileError} />
              {profileError && <button type="button" className="btn-fill" onClick={loadProfile}>Повторить попытку</button>}
              <TabBar active="expenses" onNavigate={setScreen} />
            </>
          )}
          {authed && screen === 'support' && (
            <>
              <SupportScreen
                profile={profile}
                onOpenChat={(draftText) => goChat(draftText || null, 'support')}
                onOpenAppeals={goAppeals}
                onOpenOffices={goOffices}
                onTopUp={READ_ONLY ? undefined : () => { setScreen('home'); setTopUp(true); }}
                onSuggestChat={(text) => goChat(text, 'support')}
              />
              <TabBar active="support" onNavigate={setScreen} />
            </>
          )}
          {authed && screen === 'offices' && (
            <Suspense fallback={<div className="appeal-status" role="status">Загружаем карту…</div>}>
              <OfficesScreen onBack={() => setScreen('support')} />
            </Suspense>
          )}
          {authed && (screen === 'appeals' || (screen === 'appeal' && !appealId)) && (
            <AppealsScreen
              sessionIdentity={sessionIdentity}
              search={appealSearch?.identity === sessionIdentity ? appealSearch.value : EMPTY_APPEAL_SEARCH}
              onSearchChange={(value) => setAppealSearch({ identity: sessionIdentity, value })}
              onBack={() => setScreen('support')}
              onOpenAppeal={goAppeal}
            />
          )}
          {authed && screen === 'appeal' && appealId && (
            <AppealDetail
              appealId={appealId}
              onBack={() => { setOpenedAppeal(null); setScreen('appeals'); }}
              onContinueChat={goResumeChat}
            />
          )}
          {authed && screen === 'chat' && (
            <ChatScreen
              seed={seed}
              onConsumeSeed={consumeSeed}
              resumeAppeal={resumeAppeal}
              onConsumeResume={consumeResume}
              onBack={() => setScreen(prev)}
              onProfileChanged={loadProfile}
            />
          )}
          {authed && topUp && <TopUpSheet onClose={() => setTopUp(false)} onDone={() => { setTopUp(false); loadProfile(); }} />}
          {authed && menu && <AccountMenu onClose={() => setMenu(false)} onChanged={loadProfile} onLogout={() => setMenu(false)} />}
        </div>
      </div>
    </div>
  );
}
