<script setup lang="ts">
import type { Room } from "matrix-js-sdk";
import { computed, ref } from "vue";
import ContextMenu, { type MenuItem } from "./ContextMenu.vue";
import UserAvatar from "./UserAvatar.vue";
import {
  adminInfo,
  agents,
  canInvite,
  currentRoomId,
  dialog,
  directChat,
  isDirect,
  leaveRoom,
  markRead,
  myProfile,
  notify,
  openRoom,
  openRoomDialog,
  view,
} from "../lib/store";
import { config, errorText, logout, me, serverOf, track } from "../lib/session";
import {
  addToSpace,
  canManageRooms,
  currentSpace,
  inCurrentView,
  isSpace,
  moveInSpace,
  openSpace,
  removeFromSpace,
  spaceRooms,
  spaces,
} from "../lib/spaces";
import { cycleTheme, themeChoice, themeIcon, themeLabel } from "../lib/theme";
import { lastActivity, unreadCount } from "../lib/timeline";

const c = me();
const filter = ref("");

const myName = computed(() => myProfile.value.displayname || c.getUserId()!);
const myAvatar = computed(() => myProfile.value.avatar_url ?? null);

interface Entry {
  room: Room;
  unread: number;
  remote: boolean;
}

const lists = computed(() => {
  track();
  const needle = filter.value.trim().toLowerCase();
  const space = currentSpace.value;
  const matches = (name: string) => !needle || name.toLowerCase().includes(needle);
  const entry = (room: Room): Entry => ({
    room,
    unread: room.getMyMembership() === "join" ? unreadCount(room, c.getUserId()!) : 0,
    remote: serverOf(room.roomId) !== serverOf(c.getUserId()!),
  });
  const mine = c.getRooms().filter((r) => ["join", "invite"].includes(r.getMyMembership()) && matches(r.name));
  // Invites to spaces show in Home; invites to a space's rooms show in that space.
  const invites = mine
    .filter((r) => r.getMyMembership() === "invite" && (space ? inCurrentView(r) : isSpace(r) || inCurrentView(r)))
    .map(entry);
  if (space) {
    // The space's rooms in its order; rooms not joined yet come from the hierarchy.
    const rooms: Entry[] = [];
    const browse: { roomId: string; name: string; topic?: string; members: number }[] = [];
    for (const child of spaceRooms(space)) {
      const membership = child.room?.getMyMembership();
      if (child.room && membership === "join") {
        if (matches(child.room.name)) rooms.push(entry(child.room));
      } else if (membership !== "invite" && child.summary && child.summary.room_type !== "m.space") {
        const name = child.summary.name ?? child.summary.canonical_alias ?? child.roomId;
        if (matches(name)) browse.push({ roomId: child.roomId, name, topic: child.summary.topic, members: child.summary.num_joined_members });
      }
    }
    return { invites, rooms, browse, direct: [] as Entry[] };
  }
  const joined = mine
    .filter((r) => r.getMyMembership() === "join" && inCurrentView(r))
    .sort((a, b) => lastActivity(b) - lastActivity(a))
    .map(entry);
  return {
    invites,
    rooms: joined.filter((e) => !isDirect(e.room)),
    browse: [],
    direct: joined.filter((e) => isDirect(e.room)),
  };
});

async function joinChild(roomId: string): Promise<void> {
  try {
    await c.joinRoom(roomId, { viaServers: [serverOf(roomId)] });
    openRoom(roomId);
  } catch (e) {
    notify(`Couldn't join: ${errorText(e)}`, true);
  }
}

async function accept(room: Room): Promise<void> {
  try {
    const spaceInvite = isSpace(room);
    await c.joinRoom(room.roomId);
    if (spaceInvite) openSpace(room.roomId);
    else openRoom(room.roomId);
  } catch (e) {
    notify(`Couldn't join: ${errorText(e)}`, true);
  }
}

async function decline(room: Room): Promise<void> {
  try {
    await c.leave(room.roomId);
  } catch (e) {
    notify(`Couldn't decline: ${errorText(e)}`, true);
  }
}

function inviter(room: Room): string {
  const ev = room.getMember(c.getUserId()!)?.events.member;
  const sender = ev?.getSender() ?? "";
  return room.getMember(sender)?.name ?? sender;
}

async function chatWithAgent(userId: string): Promise<void> {
  try {
    openRoom(await directChat(userId));
  } catch (e) {
    notify(`Couldn't start the chat: ${errorText(e)}`, true);
  }
}

// --- the room menu (right-click, or the ⋯ button) ------------------------------------
const menu = ref<{ x: number; y: number; items: MenuItem[] } | null>(null);

function roomMenu(e: Entry, direct: boolean): MenuItem[] {
  const room = e.room;
  const items: MenuItem[] = [];
  if (e.unread) items.push({ label: "Mark as read", icon: "✓", action: () => markRead(room) });
  if (canInvite(room)) items.push({ label: "Invite people", icon: "＋", action: () => openRoomDialog("invite", room.roomId) });
  if (!direct) items.push({ label: "Room settings", icon: "⚙", action: () => openRoomDialog("settings", room.roomId) });
  const address = room.getCanonicalAlias();
  items.push({
    label: address ? "Copy room address" : "Copy room ID",
    icon: "⧉",
    action: () =>
      navigator.clipboard.writeText(address ?? room.roomId).then(
        () => notify("Copied"),
        () => notify("Couldn't copy", true),
      ),
  });
  const space = currentSpace.value;
  if (space && !direct && canManageRooms(space)) {
    const ids = spaceRooms(space).map((ch) => ch.roomId);
    const at = ids.indexOf(room.roomId);
    const act = (p: Promise<unknown>) => void p.catch((err) => notify(errorText(err), true));
    if (at > 0) items.push({ label: "Move up", icon: "↑", separator: true, action: () => act(moveInSpace(space, room.roomId, -1)) });
    if (at >= 0 && at < ids.length - 1) items.push({ label: "Move down", icon: "↓", separator: at === 0, action: () => act(moveInSpace(space, room.roomId, 1)) });
    items.push({
      label: `Remove from ${space.name}`,
      icon: "⊖",
      separator: at <= 0 && ids.length < 2,
      action: () => act(removeFromSpace(space.roomId, room.roomId).then(() => notify(`Removed ${room.name} from ${space.name}; it's in Home now`))),
    });
  } else if (!space && !direct) {
    spaces.value.filter(canManageRooms).slice(0, 3).forEach((s, i) =>
      items.push({
        label: `Add to ${s.name}`,
        icon: "⊕",
        separator: i === 0,
        action: () => void addToSpace(s.roomId, room.roomId).then(() => notify(`Added ${room.name} to ${s.name}`), (err) => notify(errorText(err), true)),
      }),
    );
  }
  items.push({ label: direct ? "Leave conversation" : "Leave room", icon: "⇥", danger: true, separator: true, action: () => void leaveRoom(room) });
  if (adminInfo.value && !direct) {
    items.push({ label: "Delete room", icon: "🗑", danger: true, action: () => openRoomDialog("settings", room.roomId, "danger") });
  }
  return items;
}

// The space's menu, from its name in the header.
function openSpaceMenu(event: MouseEvent): void {
  const space = currentSpace.value;
  if (!space) return;
  const r = (event.currentTarget as HTMLElement).getBoundingClientRect();
  const items: MenuItem[] = [];
  if (canInvite(space)) items.push({ label: "Invite people", icon: "＋", action: () => openRoomDialog("invite", space.roomId) });
  if (canManageRooms(space)) {
    items.push({ label: "Create a room", icon: "#", action: () => (dialog.value = "create") });
    items.push({ label: "Add existing rooms", icon: "⊕", action: () => openRoomDialog("settings", space.roomId, "rooms") });
  }
  items.push({ label: "Space settings", icon: "⚙", action: () => openRoomDialog("settings", space.roomId) });
  items.push({
    label: "Leave space",
    icon: "⇥",
    danger: true,
    separator: true,
    action: () => void leaveRoom(space).then((left) => left && openSpace(null)),
  });
  menu.value = { x: r.left + 8, y: r.bottom + 4, items };
}

function openMenu(event: MouseEvent, e: Entry, direct = false): void {
  const target = event.currentTarget as HTMLElement;
  // From a button: under it. From a right-click: at the pointer.
  const at = event.type === "contextmenu" ? { x: event.clientX, y: event.clientY } : (() => {
    const r = target.getBoundingClientRect();
    return { x: r.left, y: r.bottom + 4 };
  })();
  menu.value = { ...at, items: roomMenu(e, direct) };
}
</script>

<template>
  <aside id="room-list" class="sidebar" aria-label="Rooms and direct messages">
    <button v-if="currentSpace" class="brand space-header" :aria-label="`${currentSpace.name} menu`" @click="openSpaceMenu">
      <span class="title">{{ currentSpace.name }}</span>
      <span class="chevron" aria-hidden="true">⌄</span>
    </button>
    <header v-else class="brand">
      <div class="brand-text">
        <div class="title">{{ config.brand }}</div>
        <div v-if="config.brand !== serverOf(c.getUserId()!)" class="server">{{ serverOf(c.getUserId()!) }}</div>
      </div>
    </header>

    <div class="search">
      <input v-model="filter" :placeholder="currentSpace ? `Find a room in ${currentSpace.name}` : 'Find a room'" aria-label="Filter rooms" />
    </div>

    <nav class="lists">
      <a v-if="currentSpace" href="#" class="item nav" :class="{ active: !currentRoomId && view === 'chat' }" @click.prevent="openRoom(null)">
        <span class="glyph">☰</span><span class="name">Browse rooms</span>
      </a>
      <a v-else href="#" class="item nav" @click.prevent="dialog = 'explore'">
        <span class="glyph">🧭</span><span class="name">Explore rooms</span>
      </a>
      <a v-if="adminInfo && !currentSpace" href="#" class="item nav" :class="{ active: view === 'admin' }" @click.prevent="view = 'admin'">
        <span class="glyph">🛡</span><span class="name">Server admin</span>
      </a>

      <template v-if="lists.invites.length">
        <h3><span>Invites</span></h3>
        <div v-for="e in lists.invites" :key="e.room.roomId" class="invite">
          <div class="invite-name">{{ e.room.name }} <span v-if="isSpace(e.room)" class="badge">space</span></div>
          <div class="small">from {{ inviter(e.room) }} <span v-if="e.remote" class="badge">remote</span></div>
          <div class="row">
            <button class="primary" @click="accept(e.room)">Accept</button>
            <button @click="decline(e.room)">Decline</button>
          </div>
        </div>
      </template>

      <h3>
        <span>Rooms</span>
        <button
          v-if="!currentSpace || canManageRooms(currentSpace)"
          class="icon add"
          aria-label="Create a room"
          title="Create a room"
          @click="dialog = 'create'"
        >＋</button>
      </h3>
      <p v-if="!lists.rooms.length && !lists.browse.length" class="none">
        {{ currentSpace ? "No rooms in this space yet." : "No rooms yet. Create one, or explore public rooms." }}
      </p>
      <div v-for="e in lists.rooms" :key="e.room.roomId" class="entry" @contextmenu.prevent="openMenu($event, e)">
        <a
          href="#"
          class="item"
          :class="{ active: e.room.roomId === currentRoomId && view === 'chat', unread: e.unread }"
          @click.prevent="openRoom(e.room.roomId)"
        >
          <UserAvatar v-if="e.room.getMxcAvatarUrl()" :name="e.room.name" :mxc="e.room.getMxcAvatarUrl()" :size="20" />
          <span v-else class="glyph hash">#</span>
          <span class="name">{{ e.room.name }}</span>
          <span v-if="e.remote" class="fed" title="Hosted on another server">⇄</span>
          <span v-if="e.unread" class="count">{{ e.unread }}</span>
        </a>
        <button class="icon more" :aria-label="`Options for ${e.room.name}`" title="Room options" @click.stop="openMenu($event, e)">⋯</button>
      </div>
      <a
        v-for="b in lists.browse"
        :key="b.roomId"
        href="#"
        class="item not-joined"
        :title="`${b.topic ? b.topic + ' · ' : ''}${b.members} ${b.members === 1 ? 'member' : 'members'}. Click to join.`"
        @click.prevent="joinChild(b.roomId)"
      >
        <span class="glyph hash">#</span>
        <span class="name">{{ b.name }}</span>
        <span class="join-hint">Join</span>
      </a>

      <template v-if="!currentSpace">
      <h3>
        <span>Direct messages</span>
        <button class="icon add" aria-label="Start a chat" title="Start a chat" @click="dialog = 'dm'">＋</button>
      </h3>
      <p v-if="!lists.direct.length" class="none">No direct chats yet.</p>
      <div v-for="e in lists.direct" :key="e.room.roomId" class="entry" @contextmenu.prevent="openMenu($event, e, true)">
        <a
          href="#"
          class="item"
          :class="{ active: e.room.roomId === currentRoomId && view === 'chat', unread: e.unread }"
          @click.prevent="openRoom(e.room.roomId)"
        >
          <UserAvatar :name="e.room.name" :mxc="e.room.getAvatarFallbackMember()?.getMxcAvatarUrl()" :size="28" />
          <span class="name">{{ e.room.name }}</span>
          <span v-if="e.unread" class="count">{{ e.unread }}</span>
        </a>
        <button class="icon more" :aria-label="`Options for ${e.room.name}`" title="Options" @click.stop="openMenu($event, e, true)">⋯</button>
      </div>

      <template v-if="agents.length">
        <h3><span>Agents</span></h3>
        <a
          v-for="a in agents"
          :key="a.user_id"
          href="#"
          class="item"
          :title="a.description"
          @click.prevent="chatWithAgent(a.user_id)"
        >
          <UserAvatar :name="a.display_name" :mxc="a.avatar_url" :size="28" agent />
          <span class="name">{{ a.display_name }}</span>
          <span class="badge agent">agent</span>
        </a>
      </template>
      </template>
    </nav>

    <div class="me">
      <button class="me-button" title="Profile and sessions" @click="dialog = 'profile'">
        <UserAvatar :name="myName" :mxc="myAvatar" :size="32" />
        <span class="me-text">
          <span class="me-name">{{ myName }}</span>
          <span class="me-id">{{ c.getUserId() }}</span>
        </span>
      </button>
      <button class="icon" :title="`${themeLabel(themeChoice)} (click to change)`" :aria-label="themeLabel(themeChoice)" @click="cycleTheme">
        {{ themeIcon(themeChoice) }}
      </button>
      <button class="icon" title="Sign out" aria-label="Sign out" @click="logout()">⏻</button>
    </div>
    <ContextMenu v-if="menu" :x="menu.x" :y="menu.y" :items="menu.items" @close="menu = null" />
  </aside>
</template>

<style scoped>
.sidebar { background: var(--sidebar); color: var(--sidebar-text); display: flex; flex-direction: column; min-height: 0; }
.brand { height: 48px; display: flex; align-items: center; padding: 0 1rem; box-shadow: 0 1px 0 rgba(0, 0, 0, 0.2); flex-shrink: 0; }
.brand-text { min-width: 0; }
.title { color: var(--sidebar-strong); font-weight: 700; font-size: 0.95rem; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.server { font-size: 0.72rem; }
.space-header { width: 100%; border: none; border-radius: 0; background: none; justify-content: space-between; gap: 0.5rem; text-align: left; }
.space-header:hover:not(:disabled) { background: var(--sidebar-hover); }
.chevron { color: var(--sidebar-strong); font-size: 1.1rem; line-height: 1; margin-top: -0.3rem; }
.not-joined { opacity: 0.6; }
.not-joined:hover { opacity: 1; }
.join-hint { display: none; font-size: 0.72rem; font-weight: 600; color: var(--accent-text); }
.not-joined:hover .join-hint { display: inline; }
.search { padding: 0.6rem 0.6rem 0.2rem; }
.search input { width: 100%; padding: 0.3rem 0.5rem; font-size: 0.85rem; background: var(--bg); }
.lists { flex: 1; overflow-y: auto; padding: 0.4rem 0.5rem 1rem; }
h3 {
  display: flex; align-items: center; justify-content: space-between;
  font-size: 0.72rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.02em;
  color: var(--sidebar-text); margin: 1.1rem 0.25rem 0.25rem 0.5rem;
}
h3:hover { color: var(--sidebar-strong); }
.add { font-size: 1rem; padding: 0 0.25rem; color: var(--sidebar-text); }
.none { font-size: 0.8rem; margin: 0.25rem 0.5rem; opacity: 0.8; }
.entry { position: relative; }
.item {
  display: flex; align-items: center; gap: 0.55rem; padding: 0.35rem 0.5rem; margin: 1px 0;
  border-radius: 4px; color: var(--sidebar-text); text-decoration: none; position: relative;
}
.entry .item { padding-right: 2rem; }
.item:hover { background: var(--sidebar-hover); color: var(--text); }
.item.active { background: var(--sidebar-active); color: var(--sidebar-strong); }
.item.unread { color: var(--sidebar-strong); font-weight: 600; }
.item.unread::before { content: ""; position: absolute; left: -0.5rem; width: 4px; height: 8px; border-radius: 0 4px 4px 0; background: var(--sidebar-strong); }
.item.nav { font-weight: 500; }
.glyph { width: 20px; text-align: center; flex-shrink: 0; }
.hash { font-size: 1.2rem; font-weight: 400; opacity: 0.7; }
.name { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.count { background: var(--danger); color: #fff; font-size: 0.7rem; font-weight: 700; border-radius: 999px; padding: 0 0.4rem; min-width: 1rem; text-align: center; }
.fed { font-size: 0.8rem; opacity: 0.7; }
.more { position: absolute; right: 0.25rem; top: 50%; transform: translateY(-50%); display: none; color: var(--sidebar-text); }
.entry:hover .more, .more:focus-visible { display: block; }
.entry:hover .count { display: none; }
.invite { background: var(--sidebar-hover); border-radius: 6px; padding: 0.55rem 0.6rem; margin: 0.3rem 0; }
.invite-name { color: var(--sidebar-strong); font-weight: 600; }
.invite .row { margin-top: 0.45rem; }
.invite button { padding: 0.25rem 0.7rem; }
.badge { margin-left: 0.2rem; }
.me { display: flex; align-items: center; gap: 0.15rem; background: var(--user-panel); padding: 0.4rem 0.5rem; }
.me-button { flex: 1; display: flex; align-items: center; gap: 0.55rem; text-align: left; min-width: 0; background: none; padding: 0.2rem 0.3rem; }
.me-button:hover:not(:disabled) { background: var(--sidebar-hover); }
.me-text { display: flex; flex-direction: column; min-width: 0; }
.me-name { color: var(--sidebar-strong); font-weight: 600; font-size: 0.85rem; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.me-id { font-size: 0.72rem; color: var(--sidebar-text); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.me .icon { font-size: 1rem; padding: 0.4rem; }

/* Phones: the list is a drawer (positioned by ChatLayout), so items get the
   room a finger needs and the ⋯ buttons are always visible instead of hover-only. */
@media (max-width: 48rem) {
  .brand { height: 52px; }
  .search { padding: 0.5rem 0.6rem 0.2rem; }
  .search input { font-size: 1rem; padding: 0.45rem 0.55rem; }
  .item { padding: 0.5rem 0.6rem; }
  .entry .item { padding-right: 2.4rem; }
  .more { display: block; padding: 0.4rem 0.5rem; }
  .entry:hover .count { display: inline-block; }
  .invite button { padding: 0.4rem 0.8rem; }
  .me { padding: 0.4rem 0.5rem max(0.4rem, env(safe-area-inset-bottom)); }
  .me .icon { min-width: 2.25rem; min-height: 2.25rem; }
}
</style>
