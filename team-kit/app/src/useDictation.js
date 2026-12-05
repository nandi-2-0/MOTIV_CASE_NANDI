import { useState, useEffect, useRef, useCallback } from 'react';

const RESTART_DELAY = 350;
const FINISH_TIMEOUT = 1500;

function release(session) {
  if (!session) return;
  window.clearTimeout(session.restartTimer);
  window.clearTimeout(session.finishTimer);
  try { session.recognition?.abort(); } catch (_) { /* уже завершено */ }
}

export default function useDictation(onTranscript) {
  const [listening, setListening] = useState(false);
  const [finishing, setFinishing] = useState(false);
  const [voiceError, setVoiceError] = useState('');
  const sessionRef = useRef(null);
  const transcriptRef = useRef(onTranscript);
  transcriptRef.current = onTranscript;
  const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  const supported = Boolean(SpeechRecognition && window.isSecureContext);

  const stopVoice = useCallback(() => {
    const session = sessionRef.current;
    sessionRef.current = null;
    release(session);
    setListening(false);
    setFinishing(false);
    setVoiceError('');
  }, []);

  useEffect(() => () => {
    const session = sessionRef.current;
    sessionRef.current = null;
    release(session);
  }, []);

  const finish = (session, error = '') => {
    if (sessionRef.current !== session) return;
    sessionRef.current = null;
    release(session);
    const transcript = session.parts.join(' ');
    if (transcript) transcriptRef.current(transcript);
    setListening(false);
    setFinishing(false);
    setVoiceError(error);
  };

  const startVoice = () => {
    if (!supported || sessionRef.current) return;
    const session = { parts: [], recognition: null, stopping: false };
    sessionRef.current = session;
    setListening(true);
    setVoiceError('');

    const startSegment = () => {
      if (sessionRef.current !== session || session.stopping) return;
      try {
        const recognition = new SpeechRecognition();
        recognition.lang = 'ru-RU';
        recognition.continuous = true;
        session.recognition = recognition;
        const isCurrent = () => sessionRef.current === session && session.recognition === recognition;

        recognition.onresult = (event) => {
          if (!isCurrent()) return;
          for (let i = event.resultIndex; i < event.results.length; i++) {
            const result = event.results[i];
            const text = result[0]?.transcript.trim();
            if (result.isFinal && text) session.parts.push(text);
          }
        };
        recognition.onerror = ({ error }) => {
          if (!isCurrent() || error === 'no-speech') return;
          if (session.stopping) finish(session);
          else finish(session, error === 'not-allowed' || error === 'service-not-allowed'
            ? 'Разрешите доступ к микрофону в браузере.'
            : 'Диктовка прервалась. Проверьте микрофон и попробуйте ещё раз.');
        };
        recognition.onend = () => {
          if (!isCurrent()) return;
          session.recognition = null;
          if (session.stopping) finish(session);
          else session.restartTimer = window.setTimeout(startSegment, RESTART_DELAY);
        };
        recognition.start();
      } catch {
        finish(session, 'Не удалось запустить микрофон.');
      }
    };
    startSegment();
  };

  const finishVoice = () => {
    const session = sessionRef.current;
    if (!session || session.stopping) return;
    session.stopping = true;
    if (!session.recognition) {
      finish(session);
      return;
    }
    setFinishing(true);
    session.finishTimer = window.setTimeout(() => finish(session), FINISH_TIMEOUT);
    try { session.recognition.stop(); } catch (_) { finish(session); }
  };

  return { supported, listening, finishing, voiceError, startVoice, finishVoice, stopVoice };
}
