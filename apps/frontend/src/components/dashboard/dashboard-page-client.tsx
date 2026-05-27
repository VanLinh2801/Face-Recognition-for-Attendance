"use client";

import { useCallback, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { CameraView } from "@/components/dashboard/camera-view";
import { LatestEvents } from "@/components/dashboard/latest-events";
import { useRealtimeBusinessEvents } from "@/hooks/useRealtimeBusinessEvents";
import { ApiError, apiFetch } from "@/lib/api-client";
import { getAccessToken } from "@/lib/auth-client";
import {
  buildLocalDayRange,
  mapEventFeedItemToDashboardLatestEvent,
  mapRealtimeBusinessEventToDashboardLatestEvent,
  mergeDashboardLatestEvents,
} from "@/lib/dashboard-data";
import type { DashboardLatestEventItem, EventFeedListResponse, RealtimeBusinessEvent } from "@/lib/types";

const LATEST_EVENTS_PAGE_SIZE = 20;

export function DashboardPageClient() {
  const router = useRouter();
  const [latestEvents, setLatestEvents] = useState<DashboardLatestEventItem[]>([]);
  const [latestEventsLoading, setLatestEventsLoading] = useState(true);
  const [latestEventsError, setLatestEventsError] = useState("");
  const [latestEventsCursor, setLatestEventsCursor] = useState<string | null>(null);

  const token = getAccessToken();

  const loadDashboard = useCallback(async () => {
    const authToken = getAccessToken();
    if (!authToken) {
      router.push("/login");
      return;
    }

    setLatestEventsLoading(true);
    setLatestEventsError("");

    const dayRange = buildLocalDayRange();
    const latestParams = new URLSearchParams({
      type: "all",
      page: "1",
      page_size: String(LATEST_EVENTS_PAGE_SIZE),
      from_at: dayRange.fromAt,
      to_at: dayRange.toAt,
    });

    try {
      const latestEventsResult = await apiFetch<EventFeedListResponse>(`/events?${latestParams.toString()}`, { withAuth: true });
      const items = latestEventsResult.items
        .map(mapEventFeedItemToDashboardLatestEvent)
        .filter((item): item is DashboardLatestEventItem => item !== null);
      setLatestEvents(items);
      setLatestEventsCursor(items[0]?.occurredAt ?? null);
    } catch (err) {
      setLatestEvents([]);
      setLatestEventsError(extractErrorMessage(err, "Failed to load latest events."));
    } finally {
      setLatestEventsLoading(false);
    }
  }, [router]);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      void loadDashboard();
    }, 0);

    return () => window.clearTimeout(timer);
  }, [loadDashboard]);

  const appendRealtimeEvents = useCallback((events: RealtimeBusinessEvent[]) => {
    const items = events
      .map(mapRealtimeBusinessEventToDashboardLatestEvent)
      .filter((item): item is DashboardLatestEventItem => item !== null);
    if (items.length === 0) return;
    setLatestEvents((currentItems) => mergeDashboardLatestEvents(currentItems, items, LATEST_EVENTS_PAGE_SIZE));
  }, []);

  useRealtimeBusinessEvents({
    token,
    enabled: Boolean(token),
    initialSinceTimestamp: latestEventsCursor,
    onLiveEvents: appendRealtimeEvents,
    onCatchupEvents: appendRealtimeEvents,
    onCursorChange: setLatestEventsCursor,
  });

  return (
    <div className="flex h-[calc(100vh-4rem)] min-h-[620px] flex-col lg:flex-row">
      <CameraView />
      <LatestEvents events={latestEvents} loading={latestEventsLoading} error={latestEventsError} />
    </div>
  );
}

function extractErrorMessage(error: unknown, fallback: string) {
  return error instanceof ApiError ? error.message : fallback;
}
