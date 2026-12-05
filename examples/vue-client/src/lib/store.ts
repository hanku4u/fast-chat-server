// App-wide UI state shared between components.
import { Preset, type Room } from "matrix-js-sdk";
import { computed, ref, shallowRef } from "vue";
import { type AdminServer, admin, type AgentInfo, listAgents } from "./fcs";
import { me, track } from "./session";

export type View = "chat" | "admin";
export type Panel = "none" | "info" | "thread";

export const view = ref<View>("chat");
export const currentRoomId = ref<string | null>(localStorage.getItem("fcs.room"));
export const panel = ref<Panel>("none");
export const threadRootId = ref<string | null>(null);
export const agents = shallowRef<AgentInfo[]>([]);
export const adminInfo = shallowRef<AdminServer | null>(null);
export const dialog = ref<null | "create" | "explore" | "dm" | "profile">(null);
export const toast = ref<{ text: string; error: boolean } | null>(null);

let toastTimer: number | undefined;
export function notify(text: string, error = false): void {
  toast.value = { text, error };
  window.clearTimeout(toastTimer);
  toastTimer = window.setTimeout(() => (toast.value = null), error ? 6000 : 3000);
}

export function openRoom(roomId: string | null): void {
  currentRoomId.value = roomId;
  if (roomId) localStorage.setItem("fcs.room", roomId);
  view.value = "chat";
  if (panel.value === "thread") panel.value = "none";
}

export function openThread(rootId: string): void {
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

/** The signed-in user's own profile (the SDK only knows it from shared rooms). */
export const myProfile = ref<{ displayname?: string; avatar_url?: string }>({});

export async function loadMyProfile(): Promise<void> {
  const c = me();
  myProfile.value = await c.getProfileInfo(c.getUserId()!);
}

export async function loadExtras(): Promise<void> {
  const [agentList, info] = await Promise.allSettled([listAgents(), admin.server(), loadMyProfile()]);
  if (agentList.status === "fulfilled") agents.value = agentList.value;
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
