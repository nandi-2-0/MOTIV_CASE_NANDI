import { useState, useEffect, useRef, useCallback } from 'react';

export default function useDictation(onTranscript) {
  const [listening, setListening] = useState(false);
  const [voiceError, setVoiceError] = useState('');
  const recognitionRef = useRef(null);
  const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;

  const supported = Boolean(SpeechRecognition && window.isSecureContext);
  const stopVoice = useCallback(() => {
    const recognition = recognitionRef.current;
    recognitionRef.current = null;
    if (recognition) {
      recognition.onend = null;
      recognition.abort();
    }
    setListening(false);
    setVoiceError('');
  }, []);
  useEffect(() => () => {
    const recognition = recognitionRef.current;
    recognitionRef.current = null;
    recognition?.abort();
  }, []);

  const toggleVoice = () => {
    if (recognitionRef.current) {
      recognitionRef.current.stop();
      return;
    }
    if (!supported) {
      setVoiceError(window.isSecureContext
        ? 'Этот браузер не поддерживает диктовку. Попробуйте Chrome или введите запрос вручную.'
        : 'Для микрофона откройте страницу по HTTPS или через localhost.');
      return;
    }
    let recognition;
    try {
      recognition = new SpeechRecognition();
    } catch {
      setVoiceError('Не удалось запустить микрофон.');
      return;
    }
    recognition.lang = 'ru-RU';
    recognitionRef.current = recognition;
    setVoiceError('');
    recognition.onresult = (event) => {
      if (recognitionRef.current !== recognition) return;
      const transcript = event.results[event.resultIndex][0].transcript.trim();
      if (transcript) onTranscript(transcript);
    };
    recognition.onerror = ({ error }) => {
      if (recognitionRef.current !== recognition) return;
      setVoiceError(error === 'not-allowed' || error === 'service-not-allowed'
        ? 'Разрешите доступ к микрофону в браузере.'
        : 'Не удалось распознать речь. Попробуйте ещё раз.');
    };
    recognition.onend = () => {
      if (recognitionRef.current !== recognition) return;
      recognitionRef.current = null;
      setListening(false);
    };
    try {
      recognition.start();
      setListening(true);
    } catch {
      recognitionRef.current = null;
      setVoiceError('Не удалось запустить микрофон.');
    }
  };

  return { supported, listening, voiceError, stopVoice, toggleVoice };
}
