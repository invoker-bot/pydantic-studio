import { useEffect, useRef, useState } from "react";

import { studioUrl } from "@/api/base";

const HEARTBEAT_INTERVAL_MS = 10_000;

export async function sendHeartbeat(): Promise<void> {
  const response = await fetch(studioUrl("/api/heartbeat"), {
    method: "GET",
    cache: "no-store",
  });
  if (!response.ok) {
    throw new Error(`GET /api/heartbeat failed: HTTP ${response.status}`);
  }
}

export function useHeartbeat(enabled: boolean): {
  consecutiveFailures: number;
  disconnected: boolean;
} {
  const [consecutiveFailures, setConsecutiveFailures] = useState(0);
  const generationRef = useRef(0);

  useEffect(() => {
    if (!enabled) {
      generationRef.current += 1;
      setConsecutiveFailures(0);
      return;
    }

    const generation = generationRef.current + 1;
    generationRef.current = generation;
    let active = true;
    let inFlight = false;

    const heartbeat = () => {
      if (!active || inFlight) return;
      inFlight = true;
      void sendHeartbeat().then(
        () => {
          if (active && generationRef.current === generation) {
            inFlight = false;
            setConsecutiveFailures(0);
          }
        },
        () => {
          if (active && generationRef.current === generation) {
            inFlight = false;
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
