<script setup lang="ts">
import type { IPublicRoomsChunkRoom } from "matrix-js-sdk";
import { onMounted, ref, watch } from "vue";
import ModalDialog from "./ModalDialog.vue";
import UserAvatar from "./UserAvatar.vue";
import { errorText, me, serverOf } from "../lib/session";
import { notify, openRoom } from "../lib/store";

const emit = defineEmits<{ close: [] }>();
const c = me();
const search = ref("");
const rooms = ref<IPublicRoomsChunkRoom[]>([]);
const loading = ref(false);
const address = ref("");
const joining = ref<string | null>(null);

async function load(): Promise<void> {
  loading.value = true;
  try {
    const term = search.value.trim();
    const res = await c.publicRooms({ limit: 50, ...(term ? { filter: { generic_search_term: term } } : {}) });
    rooms.value = res.chunk;
  } catch (e) {
    notify(errorText(e), true);
  } finally {
    loading.value = false;
  }
}

let timer: number | undefined;
watch(search, () => {
  window.clearTimeout(timer);
  timer = window.setTimeout(load, 250);
});
onMounted(load);

const joined = (roomId: string) => c.getRoom(roomId)?.getMyMembership() === "join";

async function join(idOrAlias: string): Promise<void> {
  joining.value = idOrAlias;
  try {
    // For a room on another server, its server name is the place to ask.
    const room = await c.joinRoom(idOrAlias, { viaServers: [serverOf(idOrAlias)] });
    openRoom(room.roomId);
    emit("close");
  } catch (e) {
    notify(`Couldn't join: ${errorText(e)}`, true);
  } finally {
    joining.value = null;
  }
}
</script>

<template>
  <ModalDialog title="Explore rooms and spaces" wide @close="emit('close')">
    <form class="row join-by" @submit.prevent="join(address.trim())">
      <input v-model="address" placeholder="Join by address or ID: #room:other.server or !id:server" />
      <button class="primary" :disabled="!address.trim() || !!joining">Join</button>
    </form>
    <p class="small muted">
      Rooms on other department servers can be joined by their address (federation must allow that server).
    </p>
    <input v-model="search" placeholder="Search public rooms and spaces on this server" style="width: 100%" />
    <p v-if="loading" class="muted">Loading…</p>
    <p v-else-if="!rooms.length" class="muted">No public rooms{{ search ? " match" : " yet" }}.</p>
    <ul class="rooms">
      <li v-for="r in rooms" :key="r.room_id" class="row">
        <UserAvatar :name="r.name ?? r.room_id" :mxc="r.avatar_url" :size="36" :square="r.room_type === 'm.space'" :class="{ 'space-avatar': r.room_type === 'm.space' }" />
        <div class="info">
          <div><b>{{ r.name ?? r.canonical_alias ?? r.room_id }}</b> <span v-if="r.room_type === 'm.space'" class="badge">space</span> <span class="small muted mono">{{ r.canonical_alias }}</span></div>
          <div class="small muted">{{ r.num_joined_members }} members<template v-if="r.topic"> · {{ r.topic }}</template></div>
        </div>
        <button v-if="joined(r.room_id)" @click="openRoom(r.room_id); emit('close')">Open</button>
        <button v-else class="primary" :disabled="!!joining" @click="join(r.canonical_alias ?? r.room_id)">Join</button>
      </li>
    </ul>
  </ModalDialog>
</template>

<style scoped>
.join-by input { flex: 1; }
.rooms { list-style: none; padding: 0; margin: 0.5rem 0 0; }
.rooms li { padding: 0.5rem 0; border-bottom: 1px solid var(--border); }
.info { flex: 1; min-width: 0; }
.rooms .space-avatar { border-radius: 10px; }
</style>
