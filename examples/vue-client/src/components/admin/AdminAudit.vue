<script setup lang="ts">
import { onActivated, ref } from "vue";
import { type AuditEntry, admin, formatTs } from "../../lib/fcs";
import { errorText } from "../../lib/session";
import { notify } from "../../lib/store";

const entries = ref<AuditEntry[]>([]);
const next = ref<number | undefined>();
const target = ref("");

async function load(from = 0): Promise<void> {
  try {
    const page = await admin.audit({ target: target.value.trim() || undefined, from, limit: 50 });
    entries.value = from ? [...entries.value, ...page.entries] : page.entries;
    next.value = page.next_from;
  } catch (e) {
    notify(errorText(e), true);
  }
}
onActivated(() => load());
</script>

<template>
  <form class="row filters" @submit.prevent="load()">
    <input v-model="target" placeholder="Filter by target (user, room, media or server)" />
    <button>Filter</button>
  </form>
  <table class="data">
    <thead><tr><th>When</th><th>Admin</th><th>Action</th><th>Target</th><th>Detail</th></tr></thead>
    <tbody>
      <tr v-for="(e, i) in entries" :key="i">
        <td class="small">{{ formatTs(e.ts) }}</td>
        <td class="small mono">{{ e.admin }}</td>
        <td><span class="badge">{{ e.action }}</span></td>
        <td class="small mono">{{ e.target }}</td>
        <td class="small mono">{{ Object.keys(e.detail).length ? JSON.stringify(e.detail) : "" }}</td>
      </tr>
    </tbody>
  </table>
  <p v-if="!entries.length" class="muted">No admin actions yet.</p>
  <button v-if="next !== undefined" class="more" @click="load(next)">Load more</button>
</template>

<style scoped>
.filters { margin-bottom: 0.75rem; }
.filters input:not([type="checkbox"]) { width: 24rem; }
.more { margin-top: 0.75rem; }
</style>
