import { t } from '../i18n/strings';
import { useToasts } from '../state/toast';

export function Toasts() {
  const { toasts, dismiss } = useToasts();
  return (
    <div className="toasts" role="status" aria-live="polite">
      {toasts.map((x) => (
        <div key={x.id} className={`toast ${x.kind}`} role={x.kind === 'error' ? 'alert' : undefined}>
          <span dir="auto">{x.text}</span>
          <button type="button" className="icon-btn" onClick={() => dismiss(x.id)} aria-label={t('toastClose')}>
            ×
          </button>
        </div>
      ))}
    </div>
  );
}
