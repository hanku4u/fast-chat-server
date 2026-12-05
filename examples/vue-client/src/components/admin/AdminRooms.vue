<script setup lang="ts">
import { onMounted, ref, watch } from "vue";
import { type AdminRoom, type AdminRoomDetails, admin, formatTs } from "../../lib/fcs";
import { errorText } from "../../lib/session";
import { notify } from "../../lib/store";

const search = ref("");
const rooms = ref<AdminRoom[]>([]);
const next = ref<number | undefined>();
const details = ref<AdminRoomDetails | null>(null);

async function load(from = 0): Promise<void> {
  try {
    const page = await admin.rooms({ search: search.value.trim() || undefined, from, limit: 25 });
    rooms.value = from ? [...rooms.value, ...page.rooms] : page.rooms;
    next.value = page.next_from;
  } catch (e) {
    notify(errorText(e), true);
  }
}
let timer: number | undefined;
watch(search, () => {
  window.clearTimeout(timer);
  timer = window.setTimeout(() => load(), 250);
});
onMounted(() => load());

async function open(roomId: string): Promise<void> {
  try {
    details.value = details.value?.room_id === roomId ? null : await admin.room(roomId);
  } catch (e) {
    notify(errorText(e), true);
  }
}

async function shutdown(r: AdminRoom): Promise<void> {
  const reason = prompt(
    `Shut down "${r.name ?? r.room_id}"? Local members are removed, its local addresses deleted, and nobody here can join it again until unblocked.\n\nReason:`,
  );
  if (reason === null) return;
  try {
    const res = await admin.shutdown(r.room_id, reason);
    notify(`Shut down: removed ${res.removed_members.length} members`);
    await load();
    if (details.value?.room_id === r.room_id) details.value = await admin.room(r.room_id);
  } catch (e) {
    notify(errorText(e), true);
  }
}

async function unblock(r: AdminRoom): Promise<void> {
  try {
    await admin.unblock(r.room_id);
    notify("Room unblocked");
    await load();
  } catch (e) {
    notify(errorText(e), true);
  }
}
</script>

<template>
  <input v-model="search" class="search" placeholder="Search rooms by name, address or ID" />
  <table class="data">
    <thead><tr><th>Room</th><th>Members</th><th>Created</th><th>Status</th><th /></tr></thead>
    <tbody>
      <template v-for="r in rooms" :key="r.room_id">
        <tr>
          <td>
            <button class="link" @click="open(r.room_id)">{{ r.name ?? "(unnamed)" }}</button>
            <div class="small muted mono">{{ r.canonical_alias ?? r.room_id }}</div>
          </td>
          <td>{{ r.joined_local_members }} local<span v-if="r.joined_members > r.joined_local_members" class="muted"> / {{ r.joined_members }} total</span></td>
          <td class="small">{{ formatTs(r.created_ts) }}<div class="muted">v{{ r.room_version }}</div></td>
          <td>
            <span v-if="r.public" class="badge">public</span>
            <span v-if="r.blocked" class="badge danger">blocked</span>
          </td>
          <td class="actions">
            <button v-if="r.blocked" @click="unblock(r)">Unblock</button>
            <button v-else class="danger" @click="shutdown(r)">Shut down</button>
          </td>
        </tr>
        <tr v-if="details?.room_id === r.room_id" class="details">
          <td colspan="5" class="small">
            <p v-if="details.block">Blocked by {{ details.block.by }} on {{ formatTs(details.block.ts) }}: {{ details.block.reason ?? "no reason given" }}</p>
            <p>Creator: <span class="mono">{{ details.creator }}</span>. Local addresses: {{ details.local_aliases.join(", ") || "none" }}</p>
            <h4>Members</h4>
            <div class="members">
              <span v-for="(m, u) in details.members" :key="u" class="mono">{{ u }} <span class="badge">{{ m }}</span></span>
            </div>
          </td>
        </tr>
      </template>
    </tbody>
  </table>
  <button v-if="next !== undefined" class="more" @click="load(next)">Load more</button>
</template>

<style scoped>
.search { width: 24rem; margin-bottom: 0.75rem; }
.actions { text-align: right; }
.details td { background: var(--panel-alt); }
.members { display: flex; flex-wrap: wrap; gap: 0.25rem 1rem; }
h4 { margin: 0.5rem 0 0.25rem; }
.more { margin-top: 0.75rem; }
</style>
