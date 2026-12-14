import { useEffect, useState } from 'react';

/** A dark screen with the time and a short line. Used when there is nothing to show. */
export function ClockScreen({ message }: { message?: string }) {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const timer = setInterval(() => setNow(new Date()), 15_000);
    return () => clearInterval(timer);
  }, []);
  return (
    <div className="clock-screen" data-testid="saver-clock">
      <div className="clock-time" aria-hidden="true">
        {now.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}
      </div>
      {message && (
        <p role="status" data-testid="saver-message" dir="auto">
          {message}
        </p>
      )}
    </div>
  );
}
