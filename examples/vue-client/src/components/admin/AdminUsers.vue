<script setup lang="ts">
import { onMounted, ref, watch } from "vue";
import { type AdminUser, type AdminUserDetails, admin, formatTs } from "../../lib/fcs";
import { errorText, me } from "../../lib/session";
import { notify } from "../../lib/store";

const search = ref("");
const onlyDeactivated = ref(false);
const users = ref<AdminUser[]>([]);
const next = ref<number | undefined>();
const details = ref<AdminUserDetails | null>(null);
const myId = me().getUserId();

async function load(from = 0): Promise<void> {
  try {
    const page = await admin.users({
      search: search.value.trim() || undefined,
      deactivated: onlyDeactivated.value ? true : undefined,
      from,
      limit: 25,
    });
    users.value = from ? [...users.value, ...page.users] : page.users;
    next.value = page.next_from;
  } catch (e) {
    notify(errorText(e), true);
  }
}

let timer: number | undefined;
watch([search, onlyDeactivated], () => {
  window.clearTimeout(timer);
  timer = window.setTimeout(() => load(), 250);
});
onMounted(() => load());

async function open(userId: string): Promise<void> {
  try {
    details.value = details.value?.user_id === userId ? null : await admin.user(userId);
  } catch (e) {
    notify(errorText(e), true);
  }
}

async function act(fn: () => Promise<unknown>, message: string, userId: string): Promise<void> {
  try {
    await fn();
    notify(message);
    await load();
    if (details.value?.user_id === userId) details.value = await admin.user(userId);
  } catch (e) {
    notify(errorText(e), true);
  }
}

function deactivate(u: AdminUser): void {
  if (!confirm(`Deactivate ${u.user_id}? They are signed out everywhere and can't sign in again until reactivated.`)) return;
  const leave = confirm("Also remove them from all their rooms?");
  void act(() => admin.deactivate(u.user_id, leave), `Deactivated ${u.user_id}`, u.user_id);
}
</script>

<template>
  <div class="row filters">
    <input v-model="search" placeholder="Search users" />
    <label class="inline"><input v-model="onlyDeactivated" type="checkbox" /> Deactivated only</label>
  </div>
  <table class="data">
    <thead><tr><th>User</th><th>Status</th><th>Created</th><th /></tr></thead>
    <tbody>
      <template v-for="u in users" :key="u.user_id">
        <tr>
          <td>
            <button class="link" @click="open(u.user_id)">{{ u.display_name ?? u.user_id }}</button>
            <div class="small muted mono">{{ u.user_id }}</div>
          </td>
          <td>
            <span v-if="u.deactivated" class="badge danger">deactivated</span>
            <span v-else class="badge ok">active</span>
            <span v-if="u.admin" class="badge">admin</span>
            <span v-if="u.user_type === 'bot' || u.user_type === 'agent'" class="badge agent">{{ u.user_type }}</span>
          </td>
          <td class="small">{{ formatTs(u.created_ts) }}</td>
          <td class="actions">
            <template v-if="u.user_id !== myId">
              <button v-if="!u.deactivated" @click="act(() => admin.logoutUser(u.user_id), `Signed out ${u.user_id} everywhere`, u.user_id)">Sign out</button>
              <button v-if="!u.deactivated" class="danger" @click="deactivate(u)">Deactivate</button>
              <button v-else @click="act(() => admin.reactivate(u.user_id), `Reactivated ${u.user_id}`, u.user_id)">Reactivate</button>
            </template>
          </td>
        </tr>
        <tr v-if="details?.user_id === u.user_id" class="details">
          <td colspan="4">
            <div class="grid small">
              <div>
                <h4>Rooms</h4>
                <p v-if="!Object.keys(details.rooms).length" class="muted">None</p>
                <div v-for="(m, r) in details.rooms" :key="r" class="mono">{{ r }} <span class="badge">{{ m }}</span></div>
              </div>
              <div>
                <h4>Sessions</h4>
                <p v-if="!details.devices.length" class="muted">None</p>
                <div v-for="d in details.devices" :key="d.device_id">
                  {{ d.display_name ?? d.device_id }} <span class="muted">· {{ formatTs(d.last_seen_ts) }}</span>
                </div>
              </div>
              <div>
                <h4>Identity</h4>
                <div v-for="x in details.external_ids" :key="x.subject">{{ x.provider }}: {{ x.subject }}</div>
              </div>
            </div>
          </td>
        </tr>
      </template>
    </tbody>
  </table>
  <button v-if="next !== undefined" class="more" @click="load(next)">Load more</button>
</template>

<style scoped>
.filters { margin-bottom: 0.75rem; gap: 1rem; }
.filters input:not([type="checkbox"]) { width: 20rem; }
.actions { white-space: nowrap; text-align: right; }
.actions button { margin-left: 0.3rem; }
.details td { background: var(--panel-alt); }
.grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 1rem; }
h4 { margin: 0 0 0.3rem; }
.more { margin-top: 0.75rem; }
</style>
