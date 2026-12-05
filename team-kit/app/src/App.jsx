import React, { useState, useEffect, useCallback } from 'react';
import StatusBar from './components/StatusBar';
import TabBar from './components/TabBar';
import AccountMenu from './components/AccountMenu';
import TopUpSheet from './components/TopUpSheet';
import HomeScreen from './screens/HomeScreen';
import SupportScreen from './screens/SupportScreen';
import ChatScreen from './screens/ChatScreen';
import LoginScreen from './screens/LoginScreen';
import { getSession, getProfile, getToken, READ_ONLY } from './stand';
import { proactiveHint } from './agent';

// Макет приложения Мотива: Главная (данные со стенда), Поддержка, чат с агентом.
export default function App() {
  const [authed, setAuthed] = useState(() => !!getSession());
  const [screen, setScreen] = useState('home');
  const [prev, setPrev] = useState('home');
  const [seed, setSeed] = useState(null);
  const [profile, setProfile] = useState(null);
  const [profileError, setProfileError] = useState('');
  const [hint, setHint] = useState(null);
  const [hintDismissed, setHintDismissed] = useState(false);
  const [menu, setMenu] = useState(false);
  const [topUp, setTopUp] = useState(false);
  const [highlightServices, setHighlightServices] = useState(false);

  const loadProfile = useCallback(() => {
    const session = getSession();
    setProfileError('');
    return getProfile()
      .then((p) => {
        if (session?.msisdn !== getSession()?.msisdn || !getSession()) return null;
        setProfile(p);
        return p;
      })
      .catch((e) => {
        if (!getSession() || session?.msisdn !== getSession()?.msisdn) return null;
        if (e.status === 401) { setAuthed(false); return null; }
        setProfileError(e.message);
        return null;
      });
  }, []);

  useEffect(() => {
    if (!authed) return;
    setProfile(null);
    setHint(null);
    setHintDismissed(false);
    loadProfile();
  }, [authed, loadProfile]);

  useEffect(() => {
    setHint(null);
    if (!authed || !profile || hintDismissed || profileError) return undefined;
    const token = getToken();
    let active = true;
    proactiveHint({ profile, token }).then((next) => {
      if (active && token === getToken()) setHint(next);
    }).catch(() => {});
    return () => { active = false; };
  }, [authed, profile, hintDismissed, profileError]);

  // Вернулись со страницы оплаты (или из «телефона абонента») — подтягиваем свежий профиль.
  useEffect(() => {
    if (!authed) return undefined;
    const onVisible = () => { if (document.visibilityState === 'visible') loadProfile(); };
    document.addEventListener('visibilitychange', onVisible);
    window.addEventListener('focus', onVisible);
    return () => { document.removeEventListener('visibilitychange', onVisible); window.removeEventListener('focus', onVisible); };
  }, [authed, loadProfile]);

  const goChat = (text = null, from = 'home') => { setSeed(text); setPrev(from); setScreen('chat'); };
  const logout = () => {
    setAuthed(false);
    setProfile(null);
    setHint(null);
    setSeed(null);
    setTopUp(false);
    setScreen('home');
  };

  useEffect(() => {
    if (screen !== 'chat') return undefined;
    window.history.pushState({ screen }, '');
    const onPop = () => setScreen(prev);
    window.addEventListener('popstate', onPop);
    return () => window.removeEventListener('popstate', onPop);
  }, [screen, prev]);

  return (
    <div className="stage">
      <div className="frame">
        <div className="screen">
          <StatusBar />
          {!authed && <LoginScreen onLogin={() => { setScreen('home'); setAuthed(true); }} />}

          {authed && screen === 'home' && (
            <>
              <HomeScreen profile={profile} error={profileError} hint={hint}
                highlightServices={highlightServices}
                onHighlightServicesDone={() => setHighlightServices(false)}
                onHint={(h) => { setHintDismissed(true); goChat(h.message || null, 'home'); }} onOpenMenu={() => setMenu(true)}
                onTopUp={READ_ONLY ? undefined : () => setTopUp(true)} />
              <TabBar active="home" onNavigate={setScreen} />
            </>
          )}
          {authed && screen === 'support' && (
            <>
              <SupportScreen
                profile={profile}
                onOpenChat={(draftText) => goChat(draftText || null, 'support')}
                onTopUp={READ_ONLY ? undefined : () => { setScreen('home'); setTopUp(true); }}
                onSuggestChat={(text) => goChat(text, 'support')}
              />
              <TabBar active="support" onNavigate={setScreen} />
            </>
          )}
          {authed && screen === 'chat' && (
            <ChatScreen seed={seed} onConsumeSeed={() => setSeed(null)} onBack={() => setScreen(prev)}
              onProfileChanged={loadProfile} />
          )}
          {topUp && <TopUpSheet onClose={() => setTopUp(false)} onDone={() => { setTopUp(false); loadProfile(); }} />}
          {menu && <AccountMenu onClose={() => setMenu(false)} onChanged={loadProfile} onLogout={() => { setMenu(false); logout(); }} />}
        </div>
      </div>
    </div>
  );
}
