<script setup lang="ts">
import type { Room } from "matrix-js-sdk";
import { computed, ref } from "vue";
import UserAvatar from "./UserAvatar.vue";
import { adminInfo, agents, currentRoomId, dialog, directChat, isDirect, notify, openRoom, view } from "../lib/store";
import { config, errorText, logout, me, serverOf, track } from "../lib/session";
import { lastActivity, unreadCount } from "../lib/timeline";

const c = me();
const filter = ref("");

const myName = computed(() => {
  track();
  return c.getUser(c.getUserId()!)?.displayName ?? c.getUserId()!;
});
const myAvatar = computed(() => {
  track();
  return c.getUser(c.getUserId()!)?.avatarUrl ?? null;
});

interface Entry {
  room: Room;
  unread: number;
  remote: boolean;
}

const lists = computed(() => {
  track();
  const needle = filter.value.trim().toLowerCase();
  const entries: Entry[] = c
    .getRooms()
    .filter((r) => ["join", "invite"].includes(r.getMyMembership()))
    .filter((r) => !needle || r.name.toLowerCase().includes(needle))
    .sort((a, b) => lastActivity(b) - lastActivity(a))
    .map((room) => ({
      room,
      unread: room.getMyMembership() === "join" ? unreadCount(room, c.getUserId()!) : 0,
      remote: serverOf(room.roomId) !== serverOf(c.getUserId()!),
    }));
  return {
    invites: entries.filter((e) => e.room.getMyMembership() === "invite"),
    rooms: entries.filter((e) => e.room.getMyMembership() === "join" && !isDirect(e.room)),
    direct: entries.filter((e) => e.room.getMyMembership() === "join" && isDirect(e.room)),
  };
});

async function accept(room: Room): Promise<void> {
  try {
    await c.joinRoom(room.roomId);
    openRoom(room.roomId);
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
</script>

<template>
  <aside class="sidebar">
    <div class="brand row">
      <span class="logo">💬</span>
      <div class="brand-text">
        <div class="title">{{ config.brand }}</div>
        <div class="server">{{ serverOf(c.getUserId()!) }}</div>
      </div>
    </div>

    <div class="actions row">
      <input v-model="filter" placeholder="Filter rooms" aria-label="Filter rooms" />
      <button class="icon light" title="Start a chat" @click="dialog = 'dm'">✎</button>
      <button class="icon light" title="Create a room" @click="dialog = 'create'">＋</button>
    </div>
    <button class="explore" @click="dialog = 'explore'">🔭 Explore public rooms</button>

    <nav class="lists">
      <template v-if="lists.invites.length">
        <h3>Invites</h3>
        <div v-for="e in lists.invites" :key="e.room.roomId" class="invite">
          <div class="name">{{ e.room.name }}</div>
          <div class="small">from {{ inviter(e.room) }}<span v-if="e.remote" class="badge">remote</span></div>
          <div class="row">
            <button class="primary" @click="accept(e.room)">Accept</button>
            <button @click="decline(e.room)">Decline</button>
          </div>
        </div>
      </template>

      <h3>Rooms</h3>
      <p v-if="!lists.rooms.length" class="none">No rooms yet.</p>
      <a
        v-for="e in lists.rooms"
        :key="e.room.roomId"
        href="#"
        class="room"
        :class="{ active: e.room.roomId === currentRoomId && view === 'chat', unread: e.unread }"
        @click.prevent="openRoom(e.room.roomId)"
      >
        <UserAvatar :name="e.room.name" :mxc="e.room.getMxcAvatarUrl()" :size="24" />
        <span class="name">{{ e.room.name }}</span>
        <span v-if="e.remote" class="fed" title="Hosted on another server">⇄</span>
        <span v-if="e.unread" class="count">{{ e.unread }}</span>
      </a>

      <h3>Direct messages</h3>
      <p v-if="!lists.direct.length" class="none">No direct chats yet.</p>
      <a
        v-for="e in lists.direct"
        :key="e.room.roomId"
        href="#"
        class="room"
        :class="{ active: e.room.roomId === currentRoomId && view === 'chat', unread: e.unread }"
        @click.prevent="openRoom(e.room.roomId)"
      >
        <UserAvatar :name="e.room.name" :mxc="e.room.getAvatarFallbackMember()?.getMxcAvatarUrl()" :size="24" />
        <span class="name">{{ e.room.name }}</span>
        <span v-if="e.unread" class="count">{{ e.unread }}</span>
      </a>

      <template v-if="agents.length">
        <h3>Agents</h3>
        <a
          v-for="a in agents"
          :key="a.user_id"
          href="#"
          class="room"
          :title="a.description"
          @click.prevent="chatWithAgent(a.user_id)"
        >
          <UserAvatar :name="a.display_name" :mxc="a.avatar_url" :size="24" agent />
          <span class="name">{{ a.display_name }}</span>
          <span class="badge agent">agent</span>
        </a>
      </template>
    </nav>

    <a v-if="adminInfo" href="#" class="admin" :class="{ active: view === 'admin' }" @click.prevent="view = 'admin'">
      🛡 Server admin
    </a>
    <div class="me row">
      <button class="icon light me-button" title="Profile and sessions" @click="dialog = 'profile'">
        <UserAvatar :name="myName" :mxc="myAvatar" :size="28" />
        <span class="me-text">
          <span class="me-name">{{ myName }}</span>
          <span class="me-id">{{ c.getUserId() }}</span>
        </span>
      </button>
      <button class="icon light" title="Sign out" @click="logout()">⏻</button>
    </div>
  </aside>
</template>

<style scoped>
.sidebar { background: var(--sidebar); color: var(--sidebar-text); display: flex; flex-direction: column; min-height: 0; }
.brand { padding: 0.9rem 1rem 0.5rem; }
.logo { font-size: 1.4rem; }
.title { color: #fff; font-weight: 600; }
.server { font-size: 0.78rem; opacity: 0.7; }
.actions { padding: 0.25rem 0.75rem; }
.actions input { flex: 1; min-width: 0; background: #2a3040; border-color: #3a4152; color: #fff; padding: 0.3rem 0.5rem; }
.icon.light { color: var(--sidebar-text); }
.icon.light:hover { background: var(--sidebar-active); color: #fff; }
.explore { margin: 0.4rem 0.75rem; background: #2a3040; border-color: #3a4152; color: var(--sidebar-text); text-align: left; }
.explore:hover { background: var(--sidebar-active) !important; color: #fff; }
.lists { flex: 1; overflow-y: auto; padding: 0 0.5rem 1rem; }
h3 { font-size: 0.72rem; text-transform: uppercase; letter-spacing: 0.06em; margin: 1rem 0.5rem 0.3rem; opacity: 0.6; }
.none { font-size: 0.8rem; opacity: 0.5; margin: 0.25rem 0.5rem; }
.room { display: flex; align-items: center; gap: 0.55rem; padding: 0.35rem 0.5rem; border-radius: 6px; color: inherit; text-decoration: none; }
.room:hover { background: #2a3040; }
.room.active { background: var(--sidebar-active); color: #fff; }
.room.unread .name { color: #fff; font-weight: 600; }
.name { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.count { background: var(--accent); color: #fff; font-size: 0.72rem; border-radius: 999px; padding: 0 0.45rem; }
.fed { font-size: 0.8rem; opacity: 0.7; }
.invite { background: #2a3040; border-radius: 8px; padding: 0.5rem 0.6rem; margin: 0.3rem 0; }
.invite .name { color: #fff; font-weight: 600; }
.invite .row { margin-top: 0.4rem; }
.invite button { padding: 0.2rem 0.6rem; }
.admin { display: block; margin: 0 0.5rem 0.25rem; padding: 0.4rem 0.5rem; border-radius: 6px; color: inherit; text-decoration: none; }
.admin:hover, .admin.active { background: var(--sidebar-active); color: #fff; }
.me { border-top: 1px solid #2f3546; padding: 0.5rem; }
.me-button { flex: 1; display: flex; align-items: center; gap: 0.5rem; text-align: left; min-width: 0; }
.me-text { display: flex; flex-direction: column; min-width: 0; }
.me-name { color: #fff; font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.me-id { font-size: 0.72rem; opacity: 0.7; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.badge { margin-left: 0.3rem; }
</style>
