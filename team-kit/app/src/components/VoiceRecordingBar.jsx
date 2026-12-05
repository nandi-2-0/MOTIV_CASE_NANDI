import React, { useEffect, useState } from 'react';

const LEVELS = [4, 9, 15, 7, 18, 12, 6, 14, 9, 17, 7, 12, 18, 8, 13, 5, 10, 4];

export default function VoiceRecordingBar({ finishing, onCancel, onStop }) {
  const [seconds, setSeconds] = useState(0);

  useEffect(() => {
    if (finishing) return undefined;
    const started = performance.now();
    const timer = window.setInterval(() => {
      setSeconds(Math.floor((performance.now() - started) / 1000));
    }, 250);
    return () => window.clearInterval(timer);
  }, [finishing]);

  const elapsed = `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;

  return (
    <div className="voice-recording" role="group" aria-label="Голосовой ввод">
      <button type="button" className="voice-recording-control voice-recording-cancel"
        aria-label="Отменить запись" onClick={onCancel}>
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true">
          <path d="M4 7h16M9 7V4h6v3m3 0-1 13H7L6 7m4 3v7m4-7v7" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      </button>
      <div className="voice-recording-meter">
        <span className="voice-recording-dot" role="status" aria-label={finishing ? 'Завершаю запись' : 'Идёт запись'} />
        <span className="voice-recording-wave" aria-hidden="true">
          {LEVELS.map((height, index) => (
            <i key={index} style={{ height, animationDelay: `${-index * 47}ms` }} />
          ))}
        </span>
        <span className="voice-recording-time" role="timer">{elapsed}</span>
      </div>
      <button type="button" className="voice-recording-control voice-recording-stop"
        aria-label="Остановить запись" onClick={onStop} disabled={finishing}>
        <svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
          <rect x="6" y="6" width="12" height="12" rx="2" />
        </svg>
      </button>
    </div>
  );
}
