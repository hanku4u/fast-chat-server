// Spaces: rooms that group other rooms (Matrix's m.space). The rail on the left picks
// one, or Home (direct messages and rooms in no space). A space's rooms are its
// m.space.child state events; the server's /hierarchy lists those the user hasn't
// joined yet, for browsing.
import { EventType, type HierarchyRoom, JoinRule, Preset, type Room, RoomType, Visibility } from "matrix-js-sdk";
import { computed, ref, shallowRef, watch } from "vue";
import { me, serverOf, track } from "./session";
import { currentRoomId, isDirect, panel, view } from "./store";
import { unreadCount } from "./timeline";

const SPACE_CHILD = "m.space.child";
const SPACE_PARENT = "m.space.parent";

/** The selected space; null is Home. */
export const currentSpaceId = ref<string | null>(localStorage.getItem("fcs.space"));
watch(currentSpaceId, (id) => (id ? localStorage.setItem("fcs.space", id) : localStorage.removeItem("fcs.space")));

/** The room last open in each space (and Home, under ""), to return to it. */
const lastRoom: Record<string, string> = JSON.parse(localStorage.getItem("fcs.lastRoom") ?? "{}");
// Follow the open room: opening a space selects it, and opening a room from elsewhere
// (Explore, an invite, a direct message) moves to the space it is in, or Home.
watch(currentRoomId, (id) => {
  const room = id ? me().getRoom(id) : null;
  if (!id || !room) return;
  if (isSpace(room)) {
    if (room.getMyMembership() === "join") openSpace(id);
    return;
  }
  if (!inCurrentView(room)) {
    const parent = parentSpaceOf(room);
    // A room that names the current space as its parent stays here; the space's
    // own link to it is on its way.
    if (parent?.roomId !== currentSpaceId.value) currentSpaceId.value = parent?.roomId ?? null;
  }
  lastRoom[currentSpaceId.value ?? ""] = id;
  localStorage.setItem("fcs.lastRoom", JSON.stringify(lastRoom));
});

export const isSpace = (room: Room) => room.isSpaceRoom();

/** Joined spaces, in the order the user sees them (oldest first, like a server list). */
export const spaces = computed<Room[]>(() => {
  track();
  return me()
    .getRooms()
    .filter((r) => r.getMyMembership() === "join" && isSpace(r))
    .sort((a, b) => (a.getMember(me().getUserId()!)?.events.member?.getTs() ?? 0) - (b.getMember(me().getUserId()!)?.events.member?.getTs() ?? 0));
});

export const currentSpace = computed<Room | null>(() => {
  track();
  if (!currentSpaceId.value) return null;
  const room = me().getRoom(currentSpaceId.value);
  return room && room.getMyMembership() === "join" && isSpace(room) ? room : null;
});

interface Child {
  roomId: string;
  order: string | undefined;
  ts: number;
  suggested: boolean;
}

/** A space's rooms in display order: by `order`, then when they were added. */
export function childrenOf(space: Room): Child[] {
  const valid = (o: unknown): o is string => typeof o === "string" && o.length > 0 && o.length <= 50 && /^[\x20-\x7e]+$/.test(o);
  return space.currentState
    .getStateEvents(SPACE_CHILD)
    .filter((e) => Array.isArray(e.getContent().via) && e.getContent().via.length && e.getStateKey()?.startsWith("!"))
    .map((e) => ({
      roomId: e.getStateKey()!,
      order: valid(e.getContent().order) ? e.getContent().order : undefined,
      ts: e.getTs(),
      suggested: e.getContent().suggested === true,
    }))
    .sort((a, b) => {
      if (a.order !== undefined && b.order === undefined) return -1;
      if (a.order === undefined && b.order !== undefined) return 1;
      if (a.order !== b.order) return (a.order ?? "") < (b.order ?? "") ? -1 : 1;
      return a.ts - b.ts || (a.roomId < b.roomId ? -1 : 1);
    });
}

/** Rooms that belong to one of the user's spaces (Home leaves them out). */
const inSomeSpace = computed(() => {
  track();
  const ids = new Set<string>();
  for (const space of spaces.value) for (const child of childrenOf(space)) ids.add(child.roomId);
  return ids;
});

/** Whether a joined or invited room shows under the selected space (or Home). */
export function inCurrentView(room: Room): boolean {
  if (isSpace(room)) return false;
  const space = currentSpace.value;
  if (!space) return isDirect(room) || !inSomeSpace.value.has(room.roomId);
  return childrenOf(space).some((c) => c.roomId === room.roomId);
}

/** Unread messages in a space's joined rooms. */
export function spaceUnread(space: Room): number {
  const c = me();
  return childrenOf(space).reduce((sum, child) => {
    const room = c.getRoom(child.roomId);
    return sum + (room?.getMyMembership() === "join" ? unreadCount(room, c.getUserId()!) : 0);
  }, 0);
}

/** Unread messages in Home: DMs and rooms in no space. */
export const homeUnread = computed(() => {
  track();
  const c = me();
  return c
    .getRooms()
    .filter((r) => r.getMyMembership() === "join" && !isSpace(r) && (isDirect(r) || !inSomeSpace.value.has(r.roomId)))
    .reduce((sum, r) => sum + unreadCount(r, c.getUserId()!), 0);
});

/** Switch to a space (or Home), reopening the room last open there. */
export function openSpace(spaceId: string | null): void {
  currentSpaceId.value = spaceId;
  view.value = "chat";
  if (panel.value !== "none") panel.value = "none";
  const c = me();
  const remembered = lastRoom[spaceId ?? ""];
  const room = remembered ? c.getRoom(remembered) : null;
  if (room && room.getMyMembership() === "join" && inCurrentView(room)) {
    currentRoomId.value = remembered;
    return;
  }
  // Otherwise the space's first joined room; none opens the space's home page.
  const space = spaceId ? c.getRoom(spaceId) : null;
  const first = space
    ? childrenOf(space).find((child) => c.getRoom(child.roomId)?.getMyMembership() === "join")?.roomId
    : undefined;
  currentRoomId.value = first ?? null;
}

// --- the hierarchy: a space's rooms, joined or not ---------------------------------------

export const hierarchy = shallowRef<{ spaceId: string; rooms: HierarchyRoom[] } | null>(null);
export const hierarchyError = ref("");

export async function loadHierarchy(spaceId: string): Promise<void> {
  try {
    const rooms: HierarchyRoom[] = [];
    let from: string | undefined;
    do {
      const page = await me().getRoomHierarchy(spaceId, 100, 1, false, from);
      rooms.push(...page.rooms);
      from = page.next_batch;
    } while (from && rooms.length < 500);
    if (currentSpaceId.value === spaceId) {
      hierarchy.value = { spaceId, rooms };
      hierarchyError.value = "";
    }
  } catch (e) {
    if (currentSpaceId.value === spaceId) hierarchyError.value = String((e as Error).message ?? e);
  }
}

// Reload when the space changes, or when its rooms or the user's rooms do.
const hierarchyKey = computed(() => {
  track();
  const space = currentSpace.value;
  if (!space) return "";
  const c = me();
  return [space.roomId, ...childrenOf(space).map((ch) => `${ch.roomId}:${c.getRoom(ch.roomId)?.getMyMembership() ?? ""}`)].join("|");
});
let reloadTimer: number | undefined;
watch(hierarchyKey, (key) => {
  if (!key) {
    hierarchy.value = null;
    return;
  }
  window.clearTimeout(reloadTimer);
  reloadTimer = window.setTimeout(() => currentSpaceId.value && void loadHierarchy(currentSpaceId.value), 150);
});

/** A space's rooms with what the hierarchy says about them, in display order. */
export function spaceRooms(space: Room): { roomId: string; summary: HierarchyRoom | undefined; room: Room | null }[] {
  const c = me();
  const known = hierarchy.value?.spaceId === space.roomId ? hierarchy.value.rooms : [];
  return childrenOf(space).map((child) => ({
    roomId: child.roomId,
    summary: known.find((r) => r.room_id === child.roomId),
    room: c.getRoom(child.roomId),
  }));
}

// --- changes ------------------------------------------------------------------------------

const via = () => [serverOf(me().getUserId()!)];

export function canManageRooms(space: Room): boolean {
  return space.currentState.maySendStateEvent(SPACE_CHILD, me().getUserId()!);
}

export async function createSpace(opts: {
  name: string;
  topic?: string;
  isPublic: boolean;
  invite: string[];
  firstRoom?: string;
}): Promise<{ spaceId: string; roomId?: string }> {
  const c = me();
  const { room_id } = await c.createRoom({
    name: opts.name,
    topic: opts.topic,
    preset: opts.isPublic ? Preset.PublicChat : Preset.PrivateChat,
    visibility: opts.isPublic ? Visibility.Public : Visibility.Private,
    invite: opts.invite,
    creation_content: { type: RoomType.Space },
    // A space isn't for chat: only admins post its (rare) events.
    power_level_content_override: { events_default: 100 },
  });
  const roomId = opts.firstRoom ? await createRoomInSpace(room_id, { name: opts.firstRoom, access: "space" }) : undefined;
  return { spaceId: room_id, roomId };
}

/** Wait (up to a few seconds) until sync has brought a room the user just joined. */
export async function joinedRoom(roomId: string, timeoutMs = 5000): Promise<Room | null> {
  const end = Date.now() + timeoutMs;
  for (;;) {
    const room = me().getRoom(roomId);
    if (room?.getMyMembership() === "join") return room;
    if (Date.now() > end) return null;
    await new Promise((resolve) => window.setTimeout(resolve, 100));
  }
}

export type RoomAccess = "space" | "invite" | "public";

/** Create a room and add it to a space. "space": the space's members may join it. */
export async function createRoomInSpace(
  spaceId: string,
  opts: { name: string; topic?: string; access: RoomAccess; invite?: string[] },
): Promise<string> {
  const c = me();
  const initialState: { type: string; state_key: string; content: Record<string, unknown> }[] = [
    { type: SPACE_PARENT, state_key: spaceId, content: { via: via(), canonical: true } },
  ];
  if (opts.access === "space") {
    initialState.push({
      type: EventType.RoomJoinRules,
      state_key: "",
      content: { join_rule: JoinRule.Restricted, allow: [{ type: "m.room_membership", room_id: spaceId }] },
    });
  }
  const { room_id } = await c.createRoom({
    name: opts.name,
    topic: opts.topic,
    preset: opts.access === "public" ? Preset.PublicChat : Preset.PrivateChat,
    visibility: opts.access === "public" ? Visibility.Public : Visibility.Private,
    invite: opts.invite ?? [],
    initial_state: initialState as never,
  });
  await addToSpace(spaceId, room_id, false);
  return room_id;
}

/** Add an existing room to a space; it also names the space as its parent, if allowed. */
export async function addToSpace(spaceId: string, roomId: string, linkParent = true): Promise<void> {
  const c = me();
  await c.sendStateEvent(spaceId, SPACE_CHILD as never, { via: via() } as never, roomId);
  const room = c.getRoom(roomId);
  if (linkParent && room?.currentState.maySendStateEvent(SPACE_PARENT, c.getUserId()!)) {
    await c.sendStateEvent(roomId, SPACE_PARENT as never, { via: via() } as never, spaceId).catch(() => {});
  }
}

export async function removeFromSpace(spaceId: string, roomId: string): Promise<void> {
  const c = me();
  await c.sendStateEvent(spaceId, SPACE_CHILD as never, {} as never, roomId);
  const room = c.getRoom(roomId);
  if (room?.currentState.getStateEvents(SPACE_PARENT, spaceId) && room.currentState.maySendStateEvent(SPACE_PARENT, c.getUserId()!)) {
    await c.sendStateEvent(roomId, SPACE_PARENT as never, {} as never, spaceId).catch(() => {});
  }
}

/** Move a room up or down: rewrite `order` on the children whose position changes. */
export async function moveInSpace(space: Room, roomId: string, delta: -1 | 1): Promise<void> {
  const c = me();
  const ids = childrenOf(space).map((ch) => ch.roomId);
  const from = ids.indexOf(roomId);
  const to = from + delta;
  if (from < 0 || to < 0 || to >= ids.length) return;
  [ids[from], ids[to]] = [ids[to], ids[from]];
  for (const [i, id] of ids.entries()) {
    const event = space.currentState.getStateEvents(SPACE_CHILD, id);
    const order = String(i).padStart(4, "0");
    if (event?.getContent().order === order) continue;
    await c.sendStateEvent(space.roomId, SPACE_CHILD as never, { ...(event?.getContent() ?? { via: via() }), order } as never, id);
  }
}

/**
 * The space a room belongs to: the first joined space that lists it, or else one the
 * room names as its parent (m.space.parent). The second covers the moment after
 * creating a room in a space, before the space's own link has arrived from sync.
 */
export function parentSpaceOf(room: Room): Room | null {
  track();
  for (const space of spaces.value) if (childrenOf(space).some((ch) => ch.roomId === room.roomId)) return space;
  for (const event of room.currentState.getStateEvents(SPACE_PARENT)) {
    const via = event.getContent().via;
    const space = spaces.value.find((s) => s.roomId === event.getStateKey());
    if (space && Array.isArray(via) && via.length) return space;
  }
  return null;
}
