import React, { useState, useEffect, useCallback } from 'react';
import StatusBar from './components/StatusBar';
import TabBar from './components/TabBar';
import AccountMenu from './components/AccountMenu';
import TopUpSheet from './components/TopUpSheet';
import HomeScreen from './screens/HomeScreen';
import SupportScreen from './screens/SupportScreen';
import AppealsScreen from './screens/AppealsScreen';
import AppealDetail from './screens/AppealDetail';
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
  const [resumeAppeal, setResumeAppeal] = useState(null);
  const [appealId, setAppealId] = useState(null);
  const [profile, setProfile] = useState(null);
  const [profileError, setProfileError] = useState('');
  const [hint, setHint] = useState(null);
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
        if (!getSession() || session?.msisdn !== getSession()?.msisdn) {
          if (!getSession()) setAuthed(false);
          return null;
        }
        if (e.status === 401) { setAuthed(false); return null; }
        setProfileError(e.message);
        return null;
      });
  }, []);

  useEffect(() => {
    if (!authed) return;
    setProfile(null);
    setHint(null);
    loadProfile().then((p) => {
      if (p) {
        const token = getToken();
        proactiveHint({ profile: p, token }).then((next) => {
          if (token === getToken()) setHint(next);
        }).catch(() => {});
      }
    });
  }, [authed, loadProfile]);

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
  const goAppeals = () => { setAppealId(null); setPrev('support'); setScreen('appeals'); };
  const goAppeal = (id) => { setAppealId(id); setPrev('appeals'); setScreen('appeal'); };
  const goResumeChat = (appeal) => {
    setSeed(null);
    setResumeAppeal(appeal);
    setAppealId(null);
    // Назад из продолженного чата — в список «Мои обращения», не в карточку.
    setPrev('appeals');
    setScreen('chat');
  };
  const consumeResume = useCallback(() => setResumeAppeal(null), []);
  const consumeSeed = useCallback(() => setSeed(null), []);
  const logout = () => {
    setAuthed(false);
    setProfile(null);
    setHint(null);
    setSeed(null);
    setResumeAppeal(null);
    setAppealId(null);
    setTopUp(false);
    setScreen('home');
  };

  useEffect(() => {
    if (screen !== 'chat' && screen !== 'appeals' && screen !== 'appeal') return undefined;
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
            ? <LoginScreen onLogin={() => { setScreen('home'); setAuthed(true); }} />
            : <p className="version">Откройте поддержку в приложении Мотива.</p>)}

          {authed && screen === 'home' && (
            <>
              <HomeScreen profile={profile} error={profileError} hint={hint}
                highlightServices={highlightServices}
                onHighlightServicesDone={() => setHighlightServices(false)}
                onHint={(h) => goChat(h.message || null, 'home')} onOpenMenu={() => setMenu(true)}
                onTopUp={READ_ONLY ? undefined : () => setTopUp(true)} />
              <TabBar active="home" onNavigate={setScreen} />
            </>
          )}
          {authed && screen === 'support' && (
            <>
              <SupportScreen
                profile={profile}
                onOpenChat={(draftText) => goChat(draftText || null, 'support')}
                onOpenAppeals={goAppeals}
                onTopUp={READ_ONLY ? undefined : () => { setScreen('home'); setTopUp(true); }}
                onSuggestChat={(text) => goChat(text, 'support')}
              />
              <TabBar active="support" onNavigate={setScreen} />
            </>
          )}
          {authed && screen === 'appeals' && (
            <AppealsScreen
              onBack={() => setScreen('support')}
              onOpenAppeal={goAppeal}
            />
          )}
          {authed && screen === 'appeal' && appealId && (
            <AppealDetail
              appealId={appealId}
              onBack={() => { setAppealId(null); setScreen('appeals'); }}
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
          {topUp && <TopUpSheet onClose={() => setTopUp(false)} onDone={() => { setTopUp(false); loadProfile(); }} />}
          {menu && <AccountMenu onClose={() => setMenu(false)} onChanged={loadProfile} onLogout={() => { setMenu(false); logout(); }} />}
        </div>
      </div>
    </div>
  );
}
