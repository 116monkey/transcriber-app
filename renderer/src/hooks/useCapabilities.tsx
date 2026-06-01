import { useEffect, useState } from 'react';
import { backend } from '../api/backendClient';
import type { Capabilities } from '../types/backend';

export interface UseCapabilitiesResult {
  caps: Capabilities | null;
  error: boolean;
}

/**
 * Single-shot fetch of GET /settings/capabilities on mount.
 *
 * No polling — CapabilityStatusBar owns the live status strip. This hook
 * exists for panels (Settings, ...) that only need read-once values like
 * paths.{models_dir, logs_dir, transcripts_dir}.
 *
 * Loading vs error vs ok:
 *   caps === null && !error → loading
 *   caps === null &&  error → fetch failed (warning was logged)
 *   caps !== null           → loaded
 *
 * StrictMode-safe: the local `cancelled` flag drops the first effect's
 * resolution when the second effect remounts.
 */
export function useCapabilities(): UseCapabilitiesResult {
  const [caps, setCaps] = useState<Capabilities | null>(null);
  const [error, setError] = useState(false);

  useEffect(() => {
    let cancelled = false;
    backend
      .getCapabilities()
      .then(next => {
        if (cancelled) return;
        setCaps(next);
      })
      .catch(e => {
        console.warn('[useCapabilities] getCapabilities failed', e);
        if (cancelled) return;
        setError(true);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  return { caps, error };
}
