import type { PostHog } from "posthog-js";

/**
 * Product analytics, funnelled through one module.
 *
 * This is the only file that names posthog-js: every call site goes
 * through {@link track} or {@link captureException}, so what the app
 * reports is a short list that can be read in one place.
 *
 * The key below is a *public* client key by design — it identifies the
 * project to PostHog's ingestion endpoint and grants nothing else, which
 * is why it ships in the bundle rather than living in an env var. Paste
 * the project API key from PostHog → Settings → Project once the project
 * exists; until then every function here is inert.
 */
const POSTHOG_KEY = "phc_ARUDiLT95MZ5fG4WcwEYVSKTY6seWKNCuACdjf9HLkUt";
const POSTHOG_HOST = "https://eu.i.posthog.com";

/**
 * Whether anything is sent at all.
 *
 * A dev run must never reach the project the deployed app reports to —
 * hot reloads and half-finished flows would drown the real signal — so
 * production is a hard precondition rather than a config toggle.
 */
const ENABLED = import.meta.env.PROD && POSTHOG_KEY.length > 0;

/**
 * The SDK is loaded on demand, and it is not small: statically imported
 * it roughly doubles the app's JavaScript, which every reader would pay
 * for on first paint whether or not analytics is even switched on. As a
 * dynamic import it becomes a separate chunk that is fetched only in the
 * builds that will actually use it.
 */
let client: PostHog | null = null;
let loading = false;

/**
 * What was reported while that chunk was still in flight, replayed once
 * it lands. Capped because a blocked or failed load must not turn into a
 * list that grows for the lifetime of the page.
 */
const pending: ((posthog: PostHog) => void)[] = [];
const MAX_PENDING = 50;

function whenReady(action: (posthog: PostHog) => void): void {
  if (client) {
    action(client);
    return;
  }
  if (!loading || pending.length >= MAX_PENDING) return;
  pending.push(action);
}

export function initAnalytics(): void {
  if (!ENABLED || loading) return;
  loading = true;
  void import("posthog-js")
    .then(({ default: posthog }) => {
      posthog.init(POSTHOG_KEY, {
        api_host: POSTHOG_HOST,
        defaults: "2026-06-25",
        // We want the named events in this codebase and nothing else:
        // no click autocapture, no session replay, no global error
        // hooks — the error boundary reports through captureException.
        autocapture: false,
        capture_exceptions: false,
        disable_session_recording: true,
        // Both routes are history transitions under react-router, so
        // this covers pageviews without a router subscription of ours.
        capture_pageview: "history_change",
      });
      client = posthog;
      for (const action of pending.splice(0)) action(posthog);
    })
    .catch(() => {
      // Blocked by an extension, or the chunk never arrived. Nothing
      // here is worth surfacing to a reader.
      pending.length = 0;
    });
}

export function track(event: string, props?: Record<string, unknown>): void {
  whenReady((posthog) => posthog.capture(event, props));
}

export function captureException(err: unknown): void {
  whenReady((posthog) => posthog.captureException(err));
}
