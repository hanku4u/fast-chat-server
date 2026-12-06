// Login (GitLab SSO via the homeserver), session storage, token refresh, and the one
// reactive "something changed" counter the components derive their views from.
import * as sdk from "matrix-js-sdk";
import { ref, shallowRef } from "vue";

export interface ClientConfig {
  homeserverUrl: string;
  serverName?: string;
  brand: string;
}

interface StoredSession {
  userId: string;
  deviceId: string;
  accessToken: string;
  refreshToken?: string;
  /** When the access token expires (ms since epoch); absent for non-expiring tokens. */
  expiresAt?: number;
}

export const config = shallowRef<ClientConfig>({
  homeserverUrl: `${location.origin}/chat`,
  brand: "Department chat",
});
export const client = shallowRef<sdk.MatrixClient | null>(null);
export const ready = ref(false);
/** Bumped (at most once per frame) whenever the SDK reports a change. Views that
 * read SDK state call `track()` inside their computed so they recompute. */
export const tick = ref(0);

export function track(): number {
  return tick.value;
}

let pending = false;
export function bump(): void {
  if (pending) return;
  pending = true;
  requestAnimationFrame(() => {
    pending = false;
    tick.value++;
  });
}

/** VITE_HOMESERVER_URL for `npm run dev`; otherwise /config.json from the host app. */
export async function loadConfig(): Promise<void> {
  const fromEnv = import.meta.env.VITE_HOMESERVER_URL;
  if (fromEnv) {
    config.value = { homeserverUrl: fromEnv.replace(/\/$/, ""), brand: "Department chat" };
    return;
  }
  try {
    const res = await fetch("./config.json");
    if (res.ok && res.headers.get("content-type")?.includes("json")) {
      const body = await res.json();
      config.value = {
        homeserverUrl: String(body.homeserver_url).replace(/\/$/, ""),
        serverName: body.server_name,
        brand: body.brand ?? body.server_name ?? "Department chat",
      };
    }
  } catch {
    // Keep the default: the homeserver under /chat on this origin.
  }
}

const storageKey = () => `fcs.session:${config.value.homeserverUrl}`;
const callbackUrl = () => location.origin + location.pathname;

function save(session: StoredSession | null): void {
  if (session) localStorage.setItem(storageKey(), JSON.stringify(session));
  else localStorage.removeItem(storageKey());
}

/** Step 1: send the browser to GitLab, through the homeserver. */
export function startLogin(): void {
  const anon = sdk.createClient({ baseUrl: config.value.homeserverUrl });
  location.href = anon.getSsoLoginUrl(callbackUrl(), "sso", "gitlab");
}

const deviceName = () => `Web client (${navigator.platform || "browser"})`;

/** A Matrix error from a fetch() call, with its errcode. */
export class MatrixHttpError extends Error {
  constructor(
    readonly status: number,
    readonly errcode: string | undefined,
    message: string,
  ) {
    super(message);
  }
}

async function postAnonymous(path: string, body: unknown): Promise<Record<string, unknown>> {
  const res = await fetch(`${config.value.homeserverUrl}/_matrix/client/v3${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new MatrixHttpError(res.status, data.errcode, data.error ?? `HTTP ${res.status}`);
  return data;
}

/** Store the tokens of a /login or /register response and start the client. */
async function signIn(body: Record<string, unknown>): Promise<void> {
  const expiresIn = body.expires_in_ms as number | undefined;
  const session: StoredSession = {
    userId: body.user_id as string,
    deviceId: body.device_id as string,
    accessToken: body.access_token as string,
    refreshToken: body.refresh_token as string | undefined,
    expiresAt: expiresIn ? Date.now() + expiresIn : undefined,
  };
  save(session);
  await start(session);
}

/** Sign in with a user name (or full user ID) and password (the server's auth.password_login). */
export async function passwordLogin(user: string, password: string): Promise<void> {
  await signIn(
    await postAnonymous("/login", {
      type: "m.login.password",
      identifier: { type: "m.id.user", user },
      password,
      refresh_token: true,
      initial_device_display_name: deviceName(),
    }),
  );
}

/** Create an account and sign in (auth.registration = "open"). */
export async function registerAccount(username: string, password: string): Promise<void> {
  await signIn(
    await postAnonymous("/register", {
      auth: { type: "m.login.dummy" },
      username,
      password,
      refresh_token: true,
      initial_device_display_name: deviceName(),
    }),
  );
}

/** Whether a user name is free, or why it isn't (open registration only). */
export async function usernameProblem(username: string): Promise<string | null> {
  const res = await fetch(
    `${config.value.homeserverUrl}/_matrix/client/v3/register/available?username=${encodeURIComponent(username)}`,
  );
  if (res.ok) return null;
  const data = await res.json().catch(() => ({}));
  return data.error ?? `HTTP ${res.status}`;
}

/**
 * For local development (the server's auth.dev_login): register a new temporary user
 * with a random name, with no credentials, and sign in as it.
 */
export async function devLogin(): Promise<void> {
  await signIn(
    await postAnonymous("/register", {
      auth: { type: "m.login.dummy" },
      refresh_token: true,
      initial_device_display_name: deviceName(),
    }),
  );
}

/** Change your password; other sessions are signed out unless keepOthers. */
export async function changePassword(current: string, next: string, keepOthers = false): Promise<void> {
  const c = me();
  await c.setPassword(
    { type: "m.login.password", identifier: { type: "m.id.user", user: c.getUserId()! }, password: current },
    next,
    !keepOthers,
  );
}

/** Step 2: back from GitLab with ?loginToken=..., or a stored session. */
export async function resumeSession(): Promise<boolean> {
  const params = new URLSearchParams(location.search);
  const loginToken = params.get("loginToken");
  let session: StoredSession | null = JSON.parse(localStorage.getItem(storageKey()) ?? "null");
  if (loginToken) {
    history.replaceState(null, "", location.pathname);
    const anon = sdk.createClient({ baseUrl: config.value.homeserverUrl });
    const res = await anon.loginRequest({
      type: "m.login.token",
      token: loginToken,
      refresh_token: true,
      initial_device_display_name: `Web client (${navigator.platform || "browser"})`,
    });
    session = {
      userId: res.user_id,
      deviceId: res.device_id,
      accessToken: res.access_token,
      refreshToken: res.refresh_token,
      expiresAt: res.expires_in_ms ? Date.now() + res.expires_in_ms : undefined,
    };
    save(session);
  }
  if (!session) return false;
  if (session.expiresAt && session.expiresAt < Date.now() + 30_000) {
    session = await refresh(session);
    if (!session) return false;
  }
  await start(session);
  return true;
}

// --- token refresh ---------------------------------------------------------------------
// matrix-js-sdk only refreshes OAuth2 sessions itself, so the spec's /v3/refresh
// (which this server implements, with rotation) is driven from here.

let current: StoredSession | null = null;
let refreshTimer: number | undefined;

async function refresh(session: StoredSession): Promise<StoredSession | null> {
  if (!session.refreshToken) return null;
  const res = await fetch(`${config.value.homeserverUrl}/_matrix/client/v3/refresh`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ refresh_token: session.refreshToken }),
  });
  if (!res.ok) {
    save(null);
    return null;
  }
  const body = await res.json();
  const next: StoredSession = {
    ...session,
    accessToken: body.access_token,
    refreshToken: body.refresh_token ?? session.refreshToken,
    expiresAt: body.expires_in_ms ? Date.now() + body.expires_in_ms : undefined,
  };
  save(next);
  return next;
}

function scheduleRefresh(c: sdk.MatrixClient): void {
  window.clearTimeout(refreshTimer);
  if (!current?.expiresAt || !current.refreshToken) return;
  // Refresh when 80% of the lifetime has passed (and at least 5 s from now).
  const due = Math.max(5_000, (current.expiresAt - Date.now()) * 0.8);
  refreshTimer = window.setTimeout(async () => {
    const next = current && (await refresh(current));
    if (!next) {
      await logout();
      return;
    }
    current = next;
    c.setAccessToken(next.accessToken);
    scheduleRefresh(c);
  }, due);
}

async function start(session: StoredSession): Promise<void> {
  const c = sdk.createClient({
    baseUrl: config.value.homeserverUrl,
    userId: session.userId,
    deviceId: session.deviceId,
    accessToken: session.accessToken,
    timelineSupport: true,
    // No VoIP on this server (no TURN endpoint).
    disableVoip: true,
  });
  current = session;
  scheduleRefresh(c);
  c.on(sdk.HttpApiEvent.SessionLoggedOut, () => {
    save(null);
    location.reload();
  });
  for (const name of [
    sdk.ClientEvent.Sync,
    sdk.ClientEvent.Room,
    sdk.ClientEvent.AccountData,
    sdk.RoomEvent.Timeline,
    sdk.RoomEvent.TimelineReset,
    sdk.RoomEvent.Redaction,
    sdk.RoomEvent.LocalEchoUpdated,
    sdk.RoomEvent.Receipt,
    sdk.RoomEvent.Name,
    sdk.RoomEvent.MyMembership,
    sdk.RoomStateEvent.Events,
    sdk.RoomMemberEvent.Typing,
    sdk.RoomMemberEvent.Membership,
    sdk.RoomMemberEvent.PowerLevel,
    sdk.UserEvent.DisplayName,
    sdk.UserEvent.AvatarUrl,
  ]) {
    c.on(name as sdk.ClientEvent, bump);
  }
  c.once(sdk.ClientEvent.Sync, () => {
    ready.value = true;
  });
  // threadSupport stays off: the server has no /relations or /threads, so thread
  // replies arrive in the main timeline and the UI groups them itself.
  await c.startClient({
    initialSyncLimit: 40,
    threadSupport: false,
    // Unsent messages are kept apart from the timeline, so they can be shown (and
    // retried) at the end.
    pendingEventOrdering: sdk.PendingEventOrdering.Detached,
  });
  client.value = c;
}

export async function logout(everywhere = false): Promise<void> {
  const c = client.value;
  if (c) {
    try {
      if (everywhere) await c.http.authedRequest(sdk.Method.Post, "/logout/all");
      else await c.logout(true);
    } catch {
      // The session may already be gone; sign out locally regardless.
    }
    c.stopClient();
  }
  window.clearTimeout(refreshTimer);
  current = null;
  save(null);
  client.value = null;
  ready.value = false;
}

export function me(): sdk.MatrixClient {
  if (!client.value) throw new Error("not signed in");
  return client.value;
}

export function serverOf(id: string): string {
  return id.slice(id.indexOf(":") + 1);
}

/** Human-readable message for a failed request. */
export function errorText(e: unknown): string {
  if (e instanceof sdk.MatrixError) return e.data?.error ?? e.message;
  return e instanceof Error ? e.message : String(e);
}
