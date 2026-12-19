import { useState, useEffect, useCallback, useRef } from "react";
import i18n from "@/app/lib/i18n";

interface UseAsyncDataResult<T> {
  data: T | null;
  loading: boolean;
  error: string | null;
  refetch: () => void;
  /** When supplied, reports background failures without setting the page error. */
  refresh: (onError?: (message: string) => void) => void;
}

export function useAsyncData<T>(
  fetcher: () => Promise<T>,
  deps: unknown[] = []
): UseAsyncDataResult<T> {
  const [data, setData] = useState<T | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const mountedRef = useRef(true);
  const requestRef = useRef(0);

  const fetch = useCallback(async (showLoading = true, onError?: (message: string) => void) => {
    const request = ++requestRef.current;
    if (showLoading) setLoading(true);
    setError(null);
    try {
      const result = await fetcher();
      if (mountedRef.current && request === requestRef.current) {
        setData(result);
      }
    } catch (err: unknown) {
      if (mountedRef.current && request === requestRef.current) {
        const message =
          err instanceof Error ? err.message : i18n.t("common.unknown");
        if (onError) onError(message);
        else setError(message);
      }
    } finally {
      if (mountedRef.current && request === requestRef.current) {
        setLoading(false);
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);

  useEffect(() => {
    mountedRef.current = true;
    fetch();
    return () => {
      mountedRef.current = false;
      requestRef.current += 1;
    };
  }, [fetch]);

  const refetch = useCallback(() => void fetch(true), [fetch]);
  const refresh = useCallback((onError?: (message: string) => void) => void fetch(false, onError), [fetch]);

  return {
    data,
    loading,
    error,
    refetch,
    refresh,
  };
}
