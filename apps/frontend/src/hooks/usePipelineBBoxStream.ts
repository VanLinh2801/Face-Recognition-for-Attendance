"use client";

/* eslint-disable react-hooks/immutability */

import { useCallback, useEffect, useRef, useState } from "react";
import { transformBBox } from "@/lib/overlay-utils";
import type { OverlayRenderBox, BoundingBox, TrackingState } from "@/lib/types";
import type { VideoDimensions } from "@/components/dashboard/webrtc-player";

const WS_URL = process.env.NEXT_PUBLIC_PIPELINE_WS_URL ?? "ws://localhost:8002/ws/bbox";
const MAX_EXTRAP_MS = 150;
const POSITION_LERP = 1;
const SIZE_LERP = 0.75;
const TRACK_EXPIRY_MS = 450;
const IDENTITY_EXPIRY_MS = 30000;
const IDENTITY_STORAGE_KEY = "pipeline_bbox_identities:v1";
const WS_HEARTBEAT_INTERVAL_MS = 15000;

type Sample = {
  x: number;
  y: number;
  w: number;
  h: number;
  vx: number;
  vy: number;
  at: number;
  state?: string;
};
type Track = {
  cur: Sample;
  prev: { x: number; y: number; w: number; h: number } | null;
  conf: number;
  lastSeen: number;
  latency?: {
    seq?: number;
    capturedAtMs?: number;
    captureToDetectorMs?: number;
    captureToWsSendMs?: number;
    wsTransitMs?: number;
    captureToReceiveMs?: number;
  };
};
type Identity = {
  name: string;
  color: string;
  expiresAtMs: number;
};

const identityCache = new Map<string, Identity>();
let identityCacheHydrated = false;

export function usePipelineBBoxStream(dims: VideoDimensions | null, enabled = true) {
  hydrateIdentityCache();

  const [boxes, setBoxes] = useState<OverlayRenderBox[]>([]);
  const [status, setStatus] = useState<"connecting" | "connected" | "disconnected">("disconnected");
  const tracks = useRef<Map<string, Track>>(new Map());
  const identities = useRef<Map<string, Identity>>(identityCache);
  const frame = useRef({ fw: 1920, fh: 1080 });
  const raf = useRef(0);
  const alive = useRef(true);
  const lastLatencyLogAt = useRef(0);
  const reportedMissingLatency = useRef(false);
  const lastSeq = useRef(-1);

  const setIdentity = useCallback((trackId: string, name: string, isUnknown: boolean) => {
    identities.current.set(trackId, {
      name,
      color: isUnknown ? "border-red-500" : "border-emerald-400",
      expiresAtMs: Date.now() + IDENTITY_EXPIRY_MS,
    });
    persistIdentityCache();
  }, []);

  const onMsg = useCallback((ev: MessageEvent) => {
    try {
      const m = JSON.parse(ev.data as string);
      if (m.e !== "d") return;
      if (m.status === "clear") {
        tracks.current.clear();
        setBoxes([]);
        return;
      }
      const seq = typeof m.seq === "number" ? m.seq : undefined;
      if (seq !== undefined && seq <= lastSeq.current) {
        return;
      }
      if (seq !== undefined) {
        lastSeq.current = seq;
      }
      frame.current = { fw: m.fw, fh: m.fh };
      const now = performance.now();
      const receivedAtMs = Date.now();
      const capturedAtMs = typeof m.cap === "number" ? m.cap : undefined;
      const sentAtMs = typeof m.send === "number" ? m.send : undefined;
      const latency = capturedAtMs
        ? {
            seq,
            capturedAtMs,
            captureToDetectorMs: typeof m.det === "number" ? m.det : undefined,
            captureToWsSendMs: sentAtMs ? sentAtMs - capturedAtMs : undefined,
            wsTransitMs: sentAtMs ? receivedAtMs - sentAtMs : undefined,
            captureToReceiveMs: receivedAtMs - capturedAtMs,
          }
        : undefined;
      for (const t of m.tr) {
        const s: Sample = {
          x: t.b[0],
          y: t.b[1],
          w: t.b[2],
          h: t.b[3],
          vx: t.v[0],
          vy: t.v[1],
          at: now,
          state: t.s,
        };
        const ex = tracks.current.get(t.t);
        if (ex) {
          ex.cur = s;
          ex.conf = t.c;
          ex.lastSeen = now;
          ex.latency = latency;
        } else {
          tracks.current.set(t.t, { cur: s, prev: null, conf: t.c, lastSeen: now, latency });
        }
        const ident = identities.current.get(t.t);
        if (ident) {
          ident.expiresAtMs = Date.now() + IDENTITY_EXPIRY_MS;
        }
      }
      for (const k of identities.current.keys()) {
        const ident = identities.current.get(k);
        if (ident && Date.now() > ident.expiresAtMs) {
          identities.current.delete(k);
        }
      }
      persistIdentityCache();
      if (!latency && m.tr?.length && !reportedMissingLatency.current) {
        reportedMissingLatency.current = true;
        console.warn("[BBOX_LATENCY] Missing latency fields. Rebuild/restart the pipeline container so WS payload includes cap/det/send.");
      }
    } catch {
      // ignore parse errors
    }
  }, []);

  const animate = useCallback(() => {
    if (!alive.current) return;
    if (dims) {
      const now = performance.now();
      const { fw, fh } = frame.current;
      const out: OverlayRenderBox[] = [];
      for (const [id, tr] of tracks.current) {
        if (now - tr.lastSeen > TRACK_EXPIRY_MS) {
          tracks.current.delete(id);
          continue;
        }
        const s = tr.cur;
        const dt = Math.min(now - s.at, MAX_EXTRAP_MS) / 1000;
        let px = s.x + s.vx * dt;
        let py = s.y + s.vy * dt;
        px = Math.max(0, Math.min(px, fw - s.w));
        py = Math.max(0, Math.min(py, fh - s.h));
        let fx: number, fy: number, fww: number, fhh: number;
        if (tr.prev) {
          fx = lerp(tr.prev.x, px, POSITION_LERP);
          fy = lerp(tr.prev.y, py, POSITION_LERP);
          fww = lerp(tr.prev.w, s.w, SIZE_LERP);
          fhh = lerp(tr.prev.h, s.h, SIZE_LERP);
        } else {
          fx = px;
          fy = py;
          fww = s.w;
          fhh = s.h;
        }
        tr.prev = { x: fx, y: fy, w: fww, h: fhh };
        const b: BoundingBox = { x: fx, y: fy, width: fww, height: fhh };
        const t = transformBBox(b, fw, fh, dims);
        const ident = identities.current.get(id);
        const trackingState = normalizeTrackingState(s.state);
        out.push({
          track_id: id,
          left: t.left,
          top: t.top,
          width: t.width,
          height: t.height,
          color: ident?.color ?? "border-cyan-400",
          label: ident?.name ?? "",
          tracking_state: trackingState,
          analysis_status: "detected",
          expiresAt: 0,
        });
      }
      setBoxes(out);
      if (now - lastLatencyLogAt.current >= 2000) {
        lastLatencyLogAt.current = now;
        const firstTrack = tracks.current.values().next().value as Track | undefined;
        const latency = firstTrack?.latency;
        if (latency?.captureToReceiveMs !== undefined && latency.capturedAtMs !== undefined) {
          const captureToReceiveMs = latency.captureToReceiveMs;
          const capturedAtMs = latency.capturedAtMs;
          requestAnimationFrame(() => {
            console.log("[BBOX_LATENCY]", {
              seq: latency.seq,
              capture_to_detector_ms: latency.captureToDetectorMs,
              capture_to_ws_send_ms: latency.captureToWsSendMs?.toFixed(1),
              ws_transit_ms: latency.wsTransitMs?.toFixed(1),
              capture_to_fe_receive_ms: captureToReceiveMs.toFixed(1),
              capture_to_render_ms: (Date.now() - capturedAtMs).toFixed(1),
            });
          });
        }
      }
    }
    raf.current = requestAnimationFrame(animate);
  }, [dims]);

  useEffect(() => {
    if (!enabled) return;
    alive.current = true;
    let ws: WebSocket | null = null;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let heartbeatTimer: ReturnType<typeof setInterval> | null = null;

    const stopHeartbeat = () => {
      if (heartbeatTimer) {
        clearInterval(heartbeatTimer);
        heartbeatTimer = null;
      }
    };

    const startHeartbeat = () => {
      stopHeartbeat();
      heartbeatTimer = setInterval(() => {
        if (ws?.readyState === WebSocket.OPEN) {
          ws.send(JSON.stringify({ event_type: "heartbeat" }));
        }
      }, WS_HEARTBEAT_INTERVAL_MS);
    };

    const connect = () => {
      if (!alive.current) return;
      setStatus("connecting");
      const wsUrl = WS_URL;
      console.log("[PIPELINE_WS] Attempting to connect to:", wsUrl);
      ws = new WebSocket(wsUrl);
      ws.onopen = () => {
        if (alive.current) {
          console.log("[PIPELINE_WS] Connected successfully");
          lastSeq.current = -1;
          setStatus("connected");
          startHeartbeat();
        } else {
          ws?.close();
        }
      };
      ws.onmessage = onMsg;
      ws.onclose = (ev) => {
        console.log("[PIPELINE_WS] Closed", { code: ev.code, reason: ev.reason });
        stopHeartbeat();
        if (alive.current) {
          setStatus("disconnected");
          timer = setTimeout(connect, 2000);
        }
      };
      ws.onerror = (ev) => {
        console.error("[PIPELINE_WS] Error", ev);
        setStatus("disconnected");
      };
    };
    connect();
    return () => {
      alive.current = false;
      if (timer) clearTimeout(timer);
      stopHeartbeat();
      ws?.close();
    };
  }, [enabled, onMsg]);

  useEffect(() => {
    alive.current = true;
    raf.current = requestAnimationFrame(animate);
    return () => {
      alive.current = false;
      cancelAnimationFrame(raf.current);
    };
  }, [animate]);

  return { boxes, status, setIdentity };
}

function lerp(a: number, b: number, t: number) {
  return a + (b - a) * t;
}

function normalizeTrackingState(value: unknown): TrackingState {
  if (value === "new" || value === "tracking" || value === "visual_tracking" || value === "lost") {
    return value;
  }
  return "tracking";
}

function hydrateIdentityCache() {
  if (identityCacheHydrated || typeof window === "undefined") return;
  identityCacheHydrated = true;

  try {
    const raw = window.sessionStorage.getItem(IDENTITY_STORAGE_KEY);
    if (!raw) return;
    const entries = JSON.parse(raw) as Array<[string, Identity]>;
    const now = Date.now();
    for (const [trackId, identity] of entries) {
      if (
        typeof trackId === "string" &&
        typeof identity?.name === "string" &&
        typeof identity?.color === "string" &&
        typeof identity?.expiresAtMs === "number" &&
        identity.expiresAtMs > now
      ) {
        identityCache.set(trackId, identity);
      }
    }
  } catch {
    window.sessionStorage.removeItem(IDENTITY_STORAGE_KEY);
  }
}

function persistIdentityCache() {
  if (typeof window === "undefined") return;

  try {
    const now = Date.now();
    for (const [trackId, identity] of identityCache) {
      if (now > identity.expiresAtMs) {
        identityCache.delete(trackId);
      }
    }
    window.sessionStorage.setItem(IDENTITY_STORAGE_KEY, JSON.stringify(Array.from(identityCache.entries())));
  } catch {
    // Ignore storage failures; realtime overlay should keep running.
  }
}
