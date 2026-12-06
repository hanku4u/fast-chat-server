// fast-chat-server's own APIs: the agent catalogue (/_fcs/v1) and the admin API
// (/_fcs/admin/v1). Both live under the client prefix, next to /_matrix/client.
import { config, me } from "./session";

export class ApiError extends Error {
  constructor(
    public status: number,
    public errcode: string | undefined,
    message: string,
  ) {
    super(message);
  }
}

async function call<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(`${config.value.homeserverUrl}${path}`, {
    ...init,
    headers: {
      Authorization: `Bearer ${me().getAccessToken()}`,
      ...(init.body ? { "Content-Type": "application/json" } : {}),
      ...init.headers,
    },
  });
  const body = res.headers.get("content-type")?.includes("json") ? await res.json() : {};
  if (!res.ok) throw new ApiError(res.status, body.errcode, body.error ?? `HTTP ${res.status}`);
  return body as T;
}

function query(params: Record<string, string | number | boolean | undefined | null>): string {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") q.set(k, String(v));
  const s = q.toString();
  return s ? `?${s}` : "";
}

// --- agents ---------------------------------------------------------------------------

export interface AgentInfo {
  user_id: string;
  display_name: string;
  description: string;
  avatar_url?: string | null;
  model?: string;
  triggers: string[];
  commands: string[];
  reply_mode: string;
  tools: { name: string; description?: string; requires_approval: boolean }[];
}

export async function listAgents(): Promise<AgentInfo[]> {
  try {
    return (await call<{ agents: AgentInfo[] }>("/_fcs/v1/agents")).agents;
  } catch (e) {
    // Servers without the agent runtime don't have this endpoint.
    if (e instanceof ApiError && e.status === 404) return [];
    throw e;
  }
}

export interface ServerInfo {
  server_name: string;
  version: string;
  client_base_url: string;
  federation: { mode: string };
  encryption: string;
  sso: { enabled: boolean; provider: string };
  /** Local development: sign in as a temporary user without credentials. */
  dev_login?: boolean;
  /** User name and password sign-in. */
  password_login?: boolean;
  /** Who creates password accounts: admins only, or anyone from the login page. */
  registration?: "admin" | "open";
  password_min_length?: number;
  default_room_version: string;
}

export interface Account {
  user_id: string;
  admin: boolean;
  has_password: boolean;
  identity_providers: string[];
}

/** How the signed-in user signs in (password, GitLab). */
export const account = () => call<Account>("/_fcs/v1/account");

export async function serverInfo(): Promise<ServerInfo | null> {
  try {
    const res = await fetch(`${config.value.homeserverUrl}/_fcs/v1/server`);
    return res.ok ? await res.json() : null;
  } catch {
    return null;
  }
}

// --- admin ----------------------------------------------------------------------------

const ADMIN = "/_fcs/admin/v1";

export interface Page {
  next_from?: number;
}

export interface AdminServer {
  server_name: string;
  version: string;
  database: string;
  bus: string;
  federation: { mode: string; destinations: number; failing_destinations: number };
  users: { total: number; active: number };
  rooms: number;
  events: number;
  media: {
    count: number;
    bytes: number;
    backend: string;
    remote: { count: number; bytes: number; cache_days: number };
  };
}

export interface AdminUser {
  user_id: string;
  display_name: string | null;
  avatar_url: string | null;
  user_type: string | null;
  admin: boolean;
  deactivated: boolean;
  created_ts: number;
}

export interface AdminUserDetails extends AdminUser {
  has_password: boolean;
  devices: { device_id: string; display_name: string | null; last_seen_ts: number | null; last_seen_ip: string | null }[];
  external_ids: { provider: string; subject: string }[];
  rooms: Record<string, string>;
}

export interface AdminRoom {
  room_id: string;
  name: string | null;
  canonical_alias: string | null;
  creator: string;
  room_version: string;
  created_ts: number;
  public: boolean;
  joined_members: number;
  joined_local_members: number;
  blocked: boolean;
}

export interface AdminRoomDetails extends AdminRoom {
  members: Record<string, string>;
  local_aliases: string[];
  block: { by: string; reason: string | null; ts: number } | null;
}

export interface AdminMedia {
  media_id: string;
  mxc: string;
  content_type: string | null;
  upload_name: string | null;
  size: number;
  user_id: string | null;
  created_ts: number;
  quarantined: boolean;
}

/** A copy of another server's media kept on this server. */
export interface AdminRemoteMedia {
  origin: string;
  media_id: string;
  mxc: string;
  content_type: string;
  upload_name: string | null;
  size: number;
  fetched_ts: number;
  last_access_ts: number;
  quarantined: boolean;
}

export interface Destination {
  destination: string;
  last_stream: number;
  stream_lag: number;
  failures: number;
  retry_after_ts: number | null;
  backing_off: boolean;
}

export interface AuditEntry {
  ts: number;
  admin: string;
  action: string;
  target: string;
  detail: Record<string, unknown>;
}

const enc = encodeURIComponent;
const post = <T>(path: string, body: unknown = {}) =>
  call<T>(`${ADMIN}${path}`, { method: "POST", body: JSON.stringify(body) });

export const admin = {
  /** Resolves to null when the user is not a server admin. */
  async server(): Promise<AdminServer | null> {
    try {
      return await call<AdminServer>(`${ADMIN}/server`);
    } catch (e) {
      if (e instanceof ApiError && e.status === 403) return null;
      throw e;
    }
  },
  users: (p: { search?: string; deactivated?: boolean; from?: number; limit?: number }) =>
    call<{ users: AdminUser[] } & Page>(`${ADMIN}/users${query(p)}`),
  user: (userId: string) => call<AdminUserDetails>(`${ADMIN}/users/${enc(userId)}`),
  deactivate: (userId: string, leaveRooms: boolean) =>
    post<{ left_rooms: string[] }>(`/users/${enc(userId)}/deactivate`, { leave_rooms: leaveRooms }),
  reactivate: (userId: string) => post(`/users/${enc(userId)}/reactivate`),
  createUser: (u: { username: string; password: string; display_name?: string; admin: boolean }) =>
    post<AdminUser>("/users", u),
  setPassword: (userId: string, password: string, logoutDevices: boolean) =>
    post(`/users/${enc(userId)}/password`, { password, logout_devices: logoutDevices }),
  setAdmin: (userId: string, on: boolean) => post(`/users/${enc(userId)}/admin`, { admin: on }),
  logoutUser: (userId: string) => post<{ revoked_tokens: number }>(`/users/${enc(userId)}/logout`),
  rooms: (p: { search?: string; from?: number; limit?: number }) =>
    call<{ rooms: AdminRoom[] } & Page>(`${ADMIN}/rooms${query(p)}`),
  room: (roomId: string) => call<AdminRoomDetails>(`${ADMIN}/rooms/${enc(roomId)}`),
  shutdown: (roomId: string, reason: string) =>
    post<{ removed_members: string[]; removed_aliases: string[] }>(`/rooms/${enc(roomId)}/shutdown`, {
      reason: reason || undefined,
    }),
  unblock: (roomId: string) => post(`/rooms/${enc(roomId)}/unblock`),
  media: (p: { user_id?: string; quarantined?: boolean; from?: number; limit?: number }) =>
    call<{ media: AdminMedia[] } & Page>(`${ADMIN}/media${query(p)}`),
  quarantine: (mediaId: string, on: boolean) =>
    post(`/media/${enc(mediaId)}/${on ? "quarantine" : "unquarantine"}`),
  deleteMedia: (mediaId: string) => call(`${ADMIN}/media/${enc(mediaId)}`, { method: "DELETE" }),
  remoteMedia: (p: { origin?: string; quarantined?: boolean; from?: number; limit?: number }) =>
    call<{ media: AdminRemoteMedia[] } & Page>(`${ADMIN}/media/remote${query(p)}`),
  quarantineRemote: (origin: string, mediaId: string, on: boolean) =>
    post(`/media/remote/${enc(origin)}/${enc(mediaId)}/${on ? "quarantine" : "unquarantine"}`),
  deleteRemote: (origin: string, mediaId: string) =>
    call(`${ADMIN}/media/remote/${enc(origin)}/${enc(mediaId)}`, { method: "DELETE" }),
  purgeRemote: (olderThanDays: number) =>
    post<{ removed: number; bytes: number }>("/media/remote/purge", { older_than_days: olderThanDays }),
  destinations: () => call<{ mode: string; destinations: Destination[] }>(`${ADMIN}/federation/destinations`),
  retry: (destination: string) => post(`/federation/destinations/${enc(destination)}/retry`),
  audit: (p: { target?: string; from?: number; limit?: number }) =>
    call<{ entries: AuditEntry[] } & Page>(`${ADMIN}/audit${query(p)}`),
};

export function formatTs(ts: number | null | undefined): string {
  if (!ts) return "—";
  return new Date(ts).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}
