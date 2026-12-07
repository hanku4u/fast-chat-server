<script setup lang="ts">
// The column of spaces on the far left: Home (direct messages and rooms in no space),
// each joined space, and buttons to create or find one.
import type { Room } from "matrix-js-sdk";
import { ref } from "vue";
import ContextMenu, { type MenuItem } from "./ContextMenu.vue";
import UserAvatar from "./UserAvatar.vue";
import { canManageRooms, currentSpaceId, homeUnread, openSpace, spaces, spaceUnread } from "../lib/spaces";
import { canInvite, dialog, leaveRoom, notify, openRoomDialog } from "../lib/store";

const menu = ref<{ x: number; y: number; items: MenuItem[] } | null>(null);

function spaceMenu(space: Room): MenuItem[] {
  const items: MenuItem[] = [];
  if (canInvite(space)) items.push({ label: "Invite people", icon: "＋", action: () => openRoomDialog("invite", space.roomId) });
  items.push({ label: "Space settings", icon: "⚙", action: () => openRoomDialog("settings", space.roomId) });
  if (canManageRooms(space)) items.push({ label: "Manage rooms", icon: "☰", action: () => openRoomDialog("settings", space.roomId, "rooms") });
  items.push({
    label: "Copy space ID",
    icon: "⧉",
    action: () => navigator.clipboard.writeText(space.roomId).then(() => notify("Copied"), () => notify("Couldn't copy", true)),
  });
  items.push({
    label: "Leave space",
    icon: "⇥",
    danger: true,
    separator: true,
    action: () => void leaveRoom(space).then((left) => left && currentSpaceId.value === space.roomId && openSpace(null)),
  });
  return items;
}

function openMenu(event: MouseEvent, space: Room): void {
  menu.value = { x: event.clientX, y: event.clientY, items: spaceMenu(space) };
}

const badge = (n: number) => (n > 99 ? "99+" : String(n));
</script>

<template>
  <nav class="rail" aria-label="Spaces">
    <div class="slot" :class="{ active: currentSpaceId === null }">
      <span class="pill" />
      <button class="space home" aria-label="Home" title="Home: direct messages and rooms in no space" :aria-current="currentSpaceId === null" @click="openSpace(null)">
        <span aria-hidden="true">⌂</span>
      </button>
      <span v-if="homeUnread" class="count">{{ badge(homeUnread) }}</span>
    </div>
    <div class="divider" />
    <div
      v-for="space in spaces"
      :key="space.roomId"
      class="slot"
      :class="{ active: currentSpaceId === space.roomId, unread: spaceUnread(space) }"
      @contextmenu.prevent="openMenu($event, space)"
    >
      <span class="pill" />
      <button class="space" :aria-label="space.name" :title="space.name" :aria-current="currentSpaceId === space.roomId" @click="openSpace(space.roomId)">
        <UserAvatar :name="space.name" :mxc="space.getMxcAvatarUrl()" :size="48" square />
      </button>
      <span v-if="spaceUnread(space)" class="count">{{ badge(spaceUnread(space)) }}</span>
    </div>
    <div class="slot">
      <button class="space action" aria-label="Create a space" title="Create a space" @click="dialog = 'createSpace'">＋</button>
    </div>
    <div class="slot">
      <button class="space action" aria-label="Explore" title="Explore public rooms and spaces" @click="dialog = 'explore'">🧭</button>
    </div>
    <ContextMenu v-if="menu" :x="menu.x" :y="menu.y" :items="menu.items" @close="menu = null" />
  </nav>
</template>

<style scoped>
.rail { background: var(--bg); display: flex; flex-direction: column; align-items: center; gap: 8px; padding: 12px 0; overflow-y: auto; scrollbar-width: none; }
.slot { position: relative; width: 72px; display: flex; justify-content: center; }
.space {
  width: 48px; height: 48px; padding: 0; border: none; border-radius: 50%; overflow: hidden;
  display: flex; align-items: center; justify-content: center; background: var(--panel); color: var(--text);
  font-size: 1.4rem; transition: border-radius 0.15s, background 0.15s, color 0.15s;
}
.space:hover:not(:disabled), .slot.active .space { border-radius: 16px; }
.home:hover:not(:disabled), .slot.active .home { background: var(--accent); color: #fff; }
.action { color: var(--ok); font-size: 1.5rem; }
.action:hover:not(:disabled) { background: var(--ok); color: #fff; }
.pill { position: absolute; left: 0; top: 50%; width: 4px; height: 0; border-radius: 0 4px 4px 0; background: var(--strong); transform: translateY(-50%); transition: height 0.15s; }
.slot.unread .pill { height: 8px; }
.slot:hover .pill { height: 20px; }
.slot.active .pill { height: 40px; }
.count {
  position: absolute; right: 10px; bottom: -2px; min-width: 16px; padding: 0 4px; border-radius: 8px;
  background: var(--danger); color: #fff; font-size: 0.68rem; font-weight: 700; text-align: center;
  box-shadow: 0 0 0 3px var(--bg); pointer-events: none;
}
.divider { width: 32px; height: 2px; border-radius: 1px; background: var(--border-strong); flex-shrink: 0; }

/* Phones: the rail becomes a strip across the top of the conversation. */
@media (max-width: 48rem) {
  .rail {
    flex-direction: row; align-items: center; gap: 6px;
    height: 56px; padding: 0 8px; overflow-x: auto; overflow-y: hidden;
    border-bottom: 1px solid var(--border);
  }
  .slot { width: auto; flex-shrink: 0; }
  .space { width: 40px; height: 40px; font-size: 1.2rem; }
  .action { font-size: 1.3rem; }
  .divider { width: 2px; height: 28px; }
  .pill { display: none; }
  .count { right: -4px; bottom: -3px; }
}
</style>
