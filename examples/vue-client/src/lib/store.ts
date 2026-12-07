// App-wide UI state shared between components.
import { Preset, type Room } from "matrix-js-sdk";
import { computed, ref, shallowRef } from "vue";
import { type AdminServer, admin, type AgentInfo, connections, listAgents } from "./fcs";
import { errorText, me, track } from "./session";

export type View = "chat" | "admin";
export type Panel = "none" | "info" | "thread" | "artifact";

export const view = ref<View>("chat");
export const currentRoomId = ref<string | null>(localStorage.getItem("fcs.room"));
export const panel = ref<Panel>("none");
export const threadRootId = ref<string | null>(null);
/** The document (artifact ID) the artifact panel shows, and the version picked
 * (null: the latest, following new versions as they arrive). */
export const artifactView = ref<{ id: string; version: number | null } | null>(null);
export const agents = shallowRef<AgentInfo[]>([]);
/** Whether I have an AI provider that agents on people's providers can use. */
export const providerConfigured = ref(false);
/** The profile dialog section to show when it opens. */
export const profileSection = ref<"ai" | "connections" | null>(null);
/** The service to focus in the Connections section when the profile opens. */
export const connectionFocus = ref<string | null>(null);
/** Company services I have a usable connection to, by id. */
export const connectedServices = ref<Set<string>>(new Set());
/** Names of the services people can connect, by id. */
export const serviceNames = ref<Record<string, string>>({});
export const adminInfo = shallowRef<AdminServer | null>(null);
export const dialog = ref<null | "create" | "createSpace" | "explore" | "dm" | "profile" | "invite" | "settings">(null);
/** The room the invite and settings dialogs act on (not always the open one). */
export const dialogRoomId = ref<string | null>(null);
export const toast = ref<{ text: string; error: boolean } | null>(null);
/** On a phone the room list is a drawer over the conversation; this is whether it is open. */
export const navOpen = ref(false);
export function closeNav(): void {
  navOpen.value = false;
}
export function toggleNav(): void {
  navOpen.value = !navOpen.value;
}

let toastTimer: number | undefined;
export function notify(text: string, error = false): void {
  toast.value = { text, error };
  window.clearTimeout(toastTimer);
  toastTimer = window.setTimeout(() => (toast.value = null), error ? 6000 : 3000);
}

/** While someone edits a document: asks whether to leave it (false: stay). */
export const leaveEditing = shallowRef<(() => boolean) | null>(null);

export function openRoom(roomId: string | null): void {
  if (roomId !== currentRoomId.value && leaveEditing.value && !leaveEditing.value()) return;
  currentRoomId.value = roomId;
  if (roomId) localStorage.setItem("fcs.room", roomId);
  view.value = "chat";
  // On a phone a panel covers the conversation instead of sitting beside it, so
  // a room picked from the drawer should show itself. On a desktop the member
  // list stays open and follows the new room.
  if (panel.value === "thread" || panel.value === "artifact" || window.matchMedia("(max-width: 48rem)").matches) {
    panel.value = "none";
  }
  // On a phone the room list covers the room: picking one puts it away.
  closeNav();
}

/** The artifact panel's width in pixels, set by dragging its edge (null: about
 * half the room). Remembered in this browser. */
const savedWidth = Number(localStorage.getItem("fcs.artifactWidth"));
export const artifactWidth = ref<number | null>(savedWidth > 0 ? savedWidth : null);
export function setArtifactWidth(width: number | null): void {
  artifactWidth.value = width === null ? null : Math.round(width);
  if (width === null) localStorage.removeItem("fcs.artifactWidth");
  else localStorage.setItem("fcs.artifactWidth", String(Math.round(width)));
}

export function openArtifact(id: string, version: number | null = null): void {
  if (artifactView.value?.id !== id && leaveEditing.value && !leaveEditing.value()) return;
  artifactView.value = { id, version };
  panel.value = "artifact";
}

export function openThread(rootId: string): void {
  if (panel.value === "artifact" && leaveEditing.value && !leaveEditing.value()) return;
  threadRootId.value = rootId;
  panel.value = "thread";
}

export const currentRoom = computed<Room | null>(() => {
  track();
  return currentRoomId.value ? (me().getRoom(currentRoomId.value) ?? null) : null;
});

export function isAgent(userId: string): boolean {
  return agents.value.some((a) => a.user_id === userId);
}

/** Agents that run on the AI provider of whoever asks them. */
export function ownProviderAgent(userId: string): AgentInfo | undefined {
  return agents.value.find((a) => a.user_id === userId && a.credentials === "user");
}

/** Open my profile at the AI provider section. */
export function openAiSettings(): void {
  profileSection.value = "ai";
  dialog.value = "profile";
}

/** Open my profile at the Connections section, at one service if given. */
export function openConnections(serviceId?: string): void {
  connectionFocus.value = serviceId ?? null;
  profileSection.value = "connections";
  dialog.value = "profile";
}

/** The company services an agent works with that I haven't connected. */
export function missingConnections(userId: string): { id: string; name: string }[] {
  const agent = agents.value.find((a) => a.user_id === userId);
  return (agent?.connections ?? []).filter((s) => !connectedServices.value.has(s.id));
}

export async function loadConnections(): Promise<void> {
  const account = await connections.get();
  const services = account?.available ? account.services : [];
  connectedServices.value = new Set(services.filter((s) => s.connection?.usable).map((s) => s.id));
  serviceNames.value = Object.fromEntries(services.map((s) => [s.id, s.name]));
}

export async function loadAgents(): Promise<void> {
  const catalogue = await listAgents();
  agents.value = catalogue.agents;
  providerConfigured.value = catalogue.provider_configured;
}

/** The signed-in user's own profile (the SDK only knows it from shared rooms). */
export const myProfile = ref<{ displayname?: string; avatar_url?: string }>({});

export async function loadMyProfile(): Promise<void> {
  const c = me();
  myProfile.value = await c.getProfileInfo(c.getUserId()!);
}

export async function loadExtras(): Promise<void> {
  const [, info] = await Promise.allSettled([loadAgents(), admin.server(), loadMyProfile(), loadConnections()]);
  if (info.status === "fulfilled") adminInfo.value = info.value;
}

/** A direct chat: reuse an existing 1:1 room with the user, or create one. */
export async function directChat(userId: string): Promise<string> {
  const c = me();
  const existing = c.getRooms().find((room) => {
    if (room.getMyMembership() !== "join") return false;
    const others = room.getMembers().filter(
      (m) => m.userId !== c.getUserId() && ["join", "invite"].includes(m.membership ?? ""),
    );
    return others.length === 1 && others[0].userId === userId && !room.currentState.getStateEvents("m.room.name", "");
  });
  if (existing) return existing.roomId;
  const { room_id } = await c.createRoom({
    invite: [userId],
    is_direct: true,
    preset: Preset.TrustedPrivateChat,
  });
  // Record it in m.direct, as other clients expect.
  const direct = { ...(c.getAccountData("m.direct" as never)?.getContent() ?? {}) } as Record<string, string[]>;
  direct[userId] = [...(direct[userId] ?? []), room_id];
  await c.setAccountData("m.direct" as never, direct as never);
  return room_id;
}

export function isDirect(room: Room): boolean {
  const c = me();
  const direct = (c.getAccountData("m.direct" as never)?.getContent() ?? {}) as Record<string, string[]>;
  if (Object.values(direct).some((ids) => ids.includes(room.roomId))) return true;
  const invite = room.getMember(c.getUserId()!)?.events.member?.getContent();
  return !!invite?.is_direct;
}

export function powerLevel(room: Room, userId: string): number {
  return room.getMember(userId)?.powerLevel ?? 0;
}

export function canSendState(room: Room, type: string): boolean {
  const c = me();
  return room.currentState.maySendStateEvent(type, c.getUserId()!);
}

// --- room actions shared by the header, the room menu and the settings dialog ----------

/** The settings tab to open at (the room menu's "Delete room" opens the danger zone). */
export type SettingsTab = "overview" | "rooms" | "danger";
export const settingsTab = ref<SettingsTab>("overview");

export function openRoomDialog(kind: "invite" | "settings", roomId: string, tab: SettingsTab = "overview"): void {
  dialogRoomId.value = roomId;
  settingsTab.value = tab;
  dialog.value = kind;
}

/** A receipt for the latest event from someone else, which clears the unread count. */
export function markRead(room: Room): void {
  const c = me();
  const events = room.getLiveTimeline().getEvents();
  const last = [...events].reverse().find((e) => e.getId()?.startsWith("$") && e.getSender() !== c.getUserId());
  if (!last || room.getEventReadUpTo(c.getUserId()!) === last.getId()) return;
  c.sendReadReceipt(last).catch(() => {});
}

export async function leaveRoom(room: Room): Promise<boolean> {
  if (!confirm(`Leave ${room.name}?`)) return false;
  try {
    await me().leave(room.roomId);
    if (currentRoomId.value === room.roomId) {
      panel.value = "none";
      openRoom(null);
    }
    notify(`Left ${room.name}`);
    return true;
  } catch (e) {
    notify(errorText(e), true);
    return false;
  }
}

/**
 * Delete a room, for server admins. Matrix has no true delete: the server's admin
 * shutdown removes every local member, its addresses and directory entry, and
 * blocks it, so nobody on this server can join again.
 */
export async function deleteRoom(room: Room, reason: string): Promise<boolean> {
  try {
    await admin.shutdown(room.roomId, reason);
    if (currentRoomId.value === room.roomId) {
      panel.value = "none";
      openRoom(null);
    }
    notify(`Deleted ${room.name}`);
    return true;
  } catch (e) {
    notify(errorText(e), true);
    return false;
  }
}

export function roomRole(level: number): string {
  if (level >= 100) return "Admin";
  if (level >= 50) return "Moderator";
  return "";
}

export function canInvite(room: Room): boolean {
  const levels = room.currentState.getStateEvents("m.room.power_levels", "")?.getContent() ?? {};
  return powerLevel(room, me().getUserId()!) >= (typeof levels.invite === "number" ? levels.invite : 0);
}
