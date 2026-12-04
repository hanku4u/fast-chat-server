// Everything that talks to the homeserver lives here; the components stay plain Vue.
import * as sdk from "matrix-js-sdk";
import { shallowRef } from "vue";

const baseUrl: string = import.meta.env.VITE_HOMESERVER_URL ?? `${location.origin}/chat`;
const SESSION_KEY = "fcs.session";

export interface ChatMessage {
  id: string;
  sender: string;
  senderName: string;
  body: string;
  notice: boolean;
  threadRoot?: string;
  agent?: { run_id: string; status: string; agent: string };
  approval?: { tools: { tool_name: string; args: Record<string, unknown> }[]; approve_key: string; deny_key: string };
}

export const client = shallowRef<sdk.MatrixClient | null>(null);

/** Step 1 of SSO: send the browser to GitLab via the homeserver. */
export function startLogin(): void {
  const tmp = sdk.createClient({ baseUrl });
  location.href = tmp.getSsoLoginUrl(location.origin + location.pathname, "sso");
}

/** Step 2: back from GitLab with ?loginToken=… — exchange it, or restore a saved session. */
export async function resumeSession(): Promise<boolean> {
  const params = new URLSearchParams(location.search);
  const loginToken = params.get("loginToken");
  let saved = JSON.parse(localStorage.getItem(SESSION_KEY) ?? "null");
  if (loginToken) {
    const tmp = sdk.createClient({ baseUrl });
    const res = await tmp.loginRequest({ type: "m.login.token", token: loginToken });
    saved = { userId: res.user_id, accessToken: res.access_token, deviceId: res.device_id };
    localStorage.setItem(SESSION_KEY, JSON.stringify(saved));
    history.replaceState(null, "", location.pathname);
  }
  if (!saved) return false;
  const c = sdk.createClient({ baseUrl, ...saved });
  await c.startClient({ initialSyncLimit: 30 });
  client.value = c;
  return true;
}

export async function logout(): Promise<void> {
  await client.value?.logout(true);
  localStorage.removeItem(SESSION_KEY);
  client.value = null;
}

export function toMessage(event: sdk.MatrixEvent): ChatMessage | null {
  if (event.getType() !== "m.room.message" || event.isRedacted()) return null;
  const content = event.getContent();
  const relates = content["m.relates_to"];
  return {
    id: event.getId()!,
    sender: event.getSender()!,
    senderName: event.sender?.name ?? event.getSender()!,
    body: String(content.body ?? ""),
    notice: content.msgtype === "m.notice",
    threadRoot: relates?.rel_type === "m.thread" ? relates.event_id : undefined,
    agent: content["fcs.agent"],
    approval: content["fcs.agent.approval_request"],
  };
}

export interface AgentInfo {
  user_id: string;
  display_name: string;
  description: string;
  triggers: string[];
  tools: { name: string; requires_approval: boolean }[];
}

/** fast-chat-server extension: the agents this server hosts. */
export async function listAgents(): Promise<AgentInfo[]> {
  const res = await fetch(`${baseUrl}/_fcs/v1/agents`, {
    headers: { Authorization: `Bearer ${client.value!.getAccessToken()}` },
  });
  return (await res.json()).agents;
}

export async function startDirectChat(userId: string): Promise<string> {
  const { room_id } = await client.value!.createRoom({
    invite: [userId],
    is_direct: true,
    preset: sdk.Preset.TrustedPrivateChat,
  });
  return room_id;
}

export async function react(roomId: string, eventId: string, key: string): Promise<void> {
  await client.value!.sendEvent(roomId, sdk.EventType.Reaction, {
    "m.relates_to": { rel_type: sdk.RelationType.Annotation, event_id: eventId, key },
  });
}
