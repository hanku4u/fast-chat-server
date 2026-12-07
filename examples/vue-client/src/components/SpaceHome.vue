<script setup lang="ts">
// A space's home page: what it is, who's in it, and all its rooms to open or join.
import type { Room } from "matrix-js-sdk";
import { computed, ref } from "vue";
import UserAvatar from "./UserAvatar.vue";
import { errorText, me, serverOf, track } from "../lib/session";
import { canManageRooms, hierarchyError, spaceRooms } from "../lib/spaces";
import { canInvite, dialog, navOpen, notify, openRoom, openRoomDialog, toggleNav } from "../lib/store";

const props = defineProps<{ space: Room }>();
const c = me();
const joining = ref<string | null>(null);

const info = computed(() => {
  track();
  return {
    topic: props.space.currentState.getStateEvents("m.room.topic", "")?.getContent().topic as string | undefined,
    members: props.space.getJoinedMemberCount(),
  };
});

const rooms = computed(() => {
  track();
  return spaceRooms(props.space)
    .map((child) => {
      const membership = child.room?.getMyMembership();
      const summary = child.summary;
      return {
        roomId: child.roomId,
        name: child.room?.name ?? summary?.name ?? summary?.canonical_alias ?? child.roomId,
        topic: summary?.topic ?? (child.room?.currentState.getStateEvents("m.room.topic", "")?.getContent().topic as string | undefined),
        members: summary?.num_joined_members ?? child.room?.getJoinedMemberCount() ?? 0,
        isSpace: summary?.room_type === "m.space" || !!child.room?.isSpaceRoom(),
        joined: membership === "join",
        invited: membership === "invite",
        // Neither joined nor in the hierarchy: the user may not see it.
        hidden: membership !== "join" && membership !== "invite" && !summary,
      };
    })
    .filter((r) => !r.hidden && !r.isSpace);
});

async function join(roomId: string): Promise<void> {
  joining.value = roomId;
  try {
    await c.joinRoom(roomId, { viaServers: [serverOf(roomId)] });
    openRoom(roomId);
  } catch (e) {
    notify(`Couldn't join: ${errorText(e)}`, true);
  } finally {
    joining.value = null;
  }
}
</script>

<template>
  <section class="space-home">
    <header class="hero">
      <UserAvatar :name="space.name" :mxc="space.getMxcAvatarUrl()" :size="72" square class="hero-avatar" />
      <div class="grow">
        <h1>{{ space.name }}</h1>
        <p v-if="info.topic" class="topic">{{ info.topic }}</p>
        <p class="small muted">{{ info.members }} {{ info.members === 1 ? "member" : "members" }} · {{ rooms.length }} {{ rooms.length === 1 ? "room" : "rooms" }}</p>
      </div>
      <div class="row actions">
        <button
          class="icon nav-toggle"
          aria-label="Open room list"
          aria-controls="room-list"
          :aria-expanded="navOpen"
          @click="toggleNav"
        >
          <span aria-hidden="true">☰</span>
        </button>
        <button v-if="canInvite(space)" class="primary" @click="openRoomDialog('invite', space.roomId)">＋ Invite people</button>
        <button v-if="canManageRooms(space)" @click="dialog = 'create'">Create a room</button>
        <button class="icon" aria-label="Space settings" title="Space settings" @click="openRoomDialog('settings', space.roomId)">⚙</button>
      </div>
    </header>

    <h2>Rooms</h2>
    <p v-if="hierarchyError" class="error small">Couldn't load all of the space's rooms: {{ hierarchyError }}</p>
    <p v-if="!rooms.length" class="muted">
      No rooms yet.
      <template v-if="canManageRooms(space)">Create one, or add rooms you already have from the space menu.</template>
    </p>
    <ul class="rooms">
      <li v-for="r in rooms" :key="r.roomId" class="room" :class="{ joined: r.joined }">
        <span class="hash" aria-hidden="true">#</span>
        <div class="grow">
          <div class="name">{{ r.name }}</div>
          <div class="small muted">
            <span v-if="r.topic">{{ r.topic }} · </span>{{ r.members }} {{ r.members === 1 ? "member" : "members" }}
          </div>
        </div>
        <button v-if="r.joined" @click="openRoom(r.roomId)">Open</button>
        <span v-else-if="r.invited" class="badge">invited</span>
        <button v-else class="primary" :disabled="joining === r.roomId" :aria-label="`Join ${r.name}`" @click="join(r.roomId)">
          {{ joining === r.roomId ? "Joining…" : "Join" }}
        </button>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.space-home { background: var(--panel); overflow-y: auto; padding: 2rem clamp(1rem, 4vw, 3rem); }
.hero { display: flex; align-items: center; gap: 1.25rem; padding-bottom: 1.5rem; border-bottom: 1px solid var(--border); flex-wrap: wrap; }
.hero .hero-avatar { border-radius: 20px; }
h1 { margin: 0; font-size: 1.6rem; color: var(--strong); }
.topic { margin: 0.25rem 0; }
.grow { flex: 1; min-width: 0; }
.actions { gap: 0.5rem; }
h2 { font-size: 0.75rem; text-transform: uppercase; color: var(--muted); margin: 1.5rem 0 0.5rem; }
.rooms { list-style: none; margin: 0; padding: 0; max-width: 48rem; }
.room { display: flex; align-items: center; gap: 0.9rem; padding: 0.7rem 0.75rem; border-radius: 6px; }
.room:hover { background: var(--hover); }
.hash { font-size: 1.4rem; color: var(--muted); width: 1.5rem; text-align: center; }
.name { font-weight: 600; color: var(--strong); }
.nav-toggle { display: none; }

@media (max-width: 48rem) {
  .space-home { padding: 1.25rem 1rem; }
  .hero { gap: 0.8rem; padding-bottom: 1rem; }
  h1 { font-size: 1.35rem; }
  .actions { width: 100%; }
  .nav-toggle { display: inline-flex; font-size: 1.15rem; padding: 0.4rem 0.5rem; }
  .room { gap: 0.6rem; padding: 0.7rem 0.4rem; }
}
</style>
