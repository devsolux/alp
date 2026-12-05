import { useTranslation } from '@/lib/i18n';
import { Component } from 'react';
import type { ReactNode, ErrorInfo } from 'react';
import { AlertTriangle, RefreshCw, RotateCcw } from 'lucide-react';
import { Button } from '@/components/ui/button';

interface Props {
  children: ReactNode;
}

interface State {
  hasError: boolean;
  error: Error | null;
}

/**
 * What the boundary shows instead of a crashed tree. "Try Again" re-renders
 * the children; "Reload ALP" starts the app over. The error text is
 * selectable so it can be copied into a bug report.
 */
export function ErrorFallback({
  error,
  onRetry,
  onReload = () => window.location.reload(),
}: {
  error: Error | null;
  onRetry: () => void;
  onReload?: () => void;
}) {
  const t = useTranslation();
  const message = error?.message || t('No error message was provided.');
  return (
    <div className="flex h-full items-center justify-center overflow-y-auto bg-canvas p-8">
      <div className="w-full max-w-md text-center">
        <div
          aria-hidden="true"
          className="mx-auto mb-4 flex size-12 items-center justify-center rounded-2xl bg-danger/10 text-danger"
        >
          <AlertTriangle size={24} />
        </div>
        <div role="alert">
          <h1 className="mb-2 text-lg font-semibold text-fg">{t('ALP Ran Into a Problem')}</h1>
          <p className="mb-4 text-sm text-fg-2">
            {t('This view stopped working. Try again, or reload ALP if the problem comes back.')}
          </p>
        </div>
        <p id="error-boundary-details" className="mb-1 text-start text-xs font-medium text-fg-2">{t('Error details')}</p>
        <pre
          role="region"
          aria-labelledby="error-boundary-details"
          tabIndex={0}
          className="mb-5 max-h-40 overflow-auto rounded-lg border border-line bg-fill-1 p-3 text-start font-mono text-xs break-words whitespace-pre-wrap text-fg select-text"
        >
          {message}
        </pre>
        <div className="flex justify-center gap-2">
          <Button size="lg" className="px-4" onClick={onRetry}>
            <RotateCcw aria-hidden="true" />
            {t('Try Again')}
          </Button>
          <Button variant="outline" size="lg" className="px-4" onClick={onReload}>
            <RefreshCw aria-hidden="true" />
            {t('Reload ALP')}
          </Button>
        </div>
      </div>
    </div>
  );
}

export class ErrorBoundary extends Component<Props, State> {
  constructor(props: Props) {
    super(props);
    this.state = { hasError: false, error: null };
  }

  static getDerivedStateFromError(error: Error): State {
    return { hasError: true, error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error('ErrorBoundary caught:', error, info);
  }

  render() {
    if (this.state.hasError) {
      return (
        <ErrorFallback
          error={this.state.error}
          onRetry={() => this.setState({ hasError: false, error: null })}
        />
      );
    }

    return this.props.children;
  }
}
