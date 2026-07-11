import { useEffect, useRef, useState } from "react";

import { csrfHeaders, studioUrl } from "@/api/base";

const HEARTBEAT_INTERVAL_MS = 10_000;
const HEARTBEAT_REQUEST_TIMEOUT_MS = 10_000;

export async function sendHeartbeat(): Promise<void> {
  const controller = new AbortController();
  const timeoutId = window.setTimeout(
    () => controller.abort(),
    HEARTBEAT_REQUEST_TIMEOUT_MS,
  );
  try {
    const response = await fetch(studioUrl("/api/heartbeat"), {
      method: "GET",
      headers: csrfHeaders(),
      cache: "no-store",
      signal: controller.signal,
    });
    if (!response.ok) {
      throw new Error(`GET /api/heartbeat failed: HTTP ${response.status}`);
    }
  } finally {
    window.clearTimeout(timeoutId);
  }
}

export function useHeartbeat(enabled: boolean): {
  consecutiveFailures: number;
  disconnected: boolean;
} {
  const [consecutiveFailures, setConsecutiveFailures] = useState(0);
  const generationRef = useRef(0);
  const inFlightRef = useRef<Promise<void> | null>(null);

  useEffect(() => {
    if (!enabled) {
      generationRef.current += 1;
      setConsecutiveFailures(0);
      return;
    }

    const generation = generationRef.current + 1;
    generationRef.current = generation;
    let active = true;

    const heartbeat = () => {
      if (!active || inFlightRef.current !== null) return;
      const request = sendHeartbeat();
      inFlightRef.current = request;
      const releaseRequest = () => {
        if (inFlightRef.current === request) inFlightRef.current = null;
      };
      void request.then(
        () => {
          releaseRequest();
          if (active && generationRef.current === generation) {
            setConsecutiveFailures(0);
          }
        },
        () => {
          releaseRequest();
          if (active && generationRef.current === generation) {
            setConsecutiveFailures((failures) => failures + 1);
          }
        },
      );
    };
    const handleVisibilityChange = () => {
      if (document.visibilityState === "visible") heartbeat();
    };

    heartbeat();
    const intervalId = window.setInterval(heartbeat, HEARTBEAT_INTERVAL_MS);
    document.addEventListener("visibilitychange", handleVisibilityChange);
    return () => {
      active = false;
      generationRef.current += 1;
      window.clearInterval(intervalId);
      document.removeEventListener("visibilitychange", handleVisibilityChange);
    };
  }, [enabled]);

  return {
    consecutiveFailures,
    disconnected: consecutiveFailures >= 2,
  };
}
