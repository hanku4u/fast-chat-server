<script setup lang="ts">
import { onMounted, ref, watch } from "vue";
import ModalDialog from "../ModalDialog.vue";
import { type AdminUser, type AdminUserDetails, admin, formatTs, PROVIDER_LABELS, serverInfo } from "../../lib/fcs";
import { errorText, me } from "../../lib/session";
import { notify } from "../../lib/store";

// Password accounts can be created and reset only when the server has password login on.
const passwordLogin = ref(false);
const minLength = ref(8);
onMounted(async () => {
  const info = await serverInfo();
  passwordLogin.value = !!info?.password_login;
  minLength.value = info?.password_min_length ?? 8;
});

const creating = ref(false);
const form = ref({ username: "", display_name: "", password: "", admin: false });
const formError = ref("");
async function createUser(): Promise<void> {
  formError.value = "";
  try {
    const u = await admin.createUser({
      username: form.value.username.trim(),
      password: form.value.password,
      display_name: form.value.display_name.trim() || undefined,
      admin: form.value.admin,
    });
    notify(`Created ${u.user_id}`);
    creating.value = false;
    form.value = { username: "", display_name: "", password: "", admin: false };
    await load();
  } catch (e) {
    formError.value = errorText(e);
  }
}

const resetting = ref<AdminUser | null>(null);
const newPassword = ref("");
const signOut = ref(true);
async function resetPassword(): Promise<void> {
  const u = resetting.value;
  if (!u) return;
  formError.value = "";
  try {
    await admin.setPassword(u.user_id, newPassword.value, signOut.value);
    notify(`Set a new password for ${u.user_id}`);
    resetting.value = null;
    newPassword.value = "";
    if (details.value?.user_id === u.user_id) details.value = await admin.user(u.user_id);
  } catch (e) {
    formError.value = errorText(e);
  }
}
function startReset(u: AdminUser): void {
  formError.value = "";
  newPassword.value = "";
  signOut.value = true;
  resetting.value = u;
}

function toggleAdmin(u: AdminUser): void {
  if (!u.admin && !confirm(`Make ${u.user_id} a server admin? They can manage every user, room and file.`)) return;
  void act(() => admin.setAdmin(u.user_id, !u.admin), u.admin ? `${u.user_id} is no longer an admin` : `${u.user_id} is now an admin`, u.user_id);
}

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

function removeLlm(userId: string): void {
  if (!confirm(`Remove ${userId}'s AI provider and API key? Agents on people's own providers stop answering them until they set one up again.`)) return;
  void act(() => admin.removeLlmProvider(userId), `Removed ${userId}'s AI provider`, userId);
}

function removeConnection(userId: string, serviceId: string, name: string): void {
  if (!confirm(`Remove ${userId}'s ${name} connection and token? Agents can't work with ${name} as them until they connect it again.`)) return;
  void act(() => admin.removeConnection(userId, serviceId), `Removed ${userId}'s ${name} connection`, userId);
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
    <span class="spacer" />
    <button v-if="passwordLogin" class="primary" @click="(creating = true), (formError = '')">＋ Create user</button>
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
            <button v-if="passwordLogin && !u.deactivated && u.user_type !== 'agent'" @click="startReset(u)">Set password</button>
            <template v-if="u.user_id !== myId">
              <button v-if="!u.deactivated && u.user_type !== 'agent'" @click="toggleAdmin(u)">{{ u.admin ? "Remove admin" : "Make admin" }}</button>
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
                <h4>Sign-in</h4>
                <div v-if="details.has_password">Password</div>
                <div v-for="x in details.external_ids" :key="x.subject">{{ x.provider }}: {{ x.subject }}</div>
                <p v-if="!details.has_password && !details.external_ids.length" class="muted">None</p>
              </div>
              <div v-if="details.llm_provider !== undefined">
                <h4>AI provider</h4>
                <p v-if="!details.llm_provider" class="muted">None</p>
                <template v-else>
                  <div>{{ PROVIDER_LABELS[details.llm_provider.provider] }} · {{ details.llm_provider.model }}</div>
                  <div v-if="details.llm_provider.base_url" class="muted mono">{{ details.llm_provider.base_url }}</div>
                  <div class="muted">
                    {{ details.llm_provider.has_api_key ? "Key saved" : "No key" }} · {{ formatTs(details.llm_provider.updated_ts) }}
                    <span v-if="!details.llm_provider.usable" class="badge danger">unusable</span>
                  </div>
                  <button class="danger remove-llm" @click="removeLlm(details.user_id)">Remove key</button>
                </template>
              </div>
              <div v-if="details.connections?.length" class="connections">
                <h4>Connections</h4>
                <div v-for="conn in details.connections" :key="conn.service" class="connection">
                  <div>
                    {{ conn.name }}<template v-if="conn.account_name"> · {{ conn.account_name }}</template>
                    <span v-if="conn.status === 'refused'" class="badge danger">token refused</span>
                    <span v-else-if="!conn.usable" class="badge danger">unusable</span>
                  </div>
                  <div class="muted">
                    Token saved · {{ formatTs(conn.updated_ts) }}
                    <button class="link danger remove-connection" @click="removeConnection(details.user_id, conn.service, conn.name)">Remove</button>
                  </div>
                </div>
              </div>
            </div>
          </td>
        </tr>
      </template>
    </tbody>
  </table>
  <button v-if="next !== undefined" class="more" @click="load(next)">Load more</button>

  <ModalDialog v-if="creating" title="Create a user" @close="creating = false">
    <form id="create-user" @submit.prevent="createUser">
      <label for="cu-name">User name</label>
      <input id="cu-name" v-model="form.username" autocomplete="off" autocapitalize="none" spellcheck="false" required />
      <label for="cu-display">Display name (optional)</label>
      <input id="cu-display" v-model="form.display_name" autocomplete="off" />
      <label for="cu-password">Password</label>
      <input id="cu-password" v-model="form.password" type="password" autocomplete="new-password" required />
      <p class="small muted">At least {{ minLength }} characters. Give it to them privately; they can change it in their profile.</p>
      <label class="inline"><input v-model="form.admin" type="checkbox" /> Server admin</label>
      <p v-if="formError" class="error small" role="alert">{{ formError }}</p>
    </form>
    <template #footer>
      <button @click="creating = false">Cancel</button>
      <button class="primary" form="create-user" :disabled="!form.username.trim() || !form.password">Create user</button>
    </template>
  </ModalDialog>

  <ModalDialog v-if="resetting" :title="`Set a password for ${resetting.display_name ?? resetting.user_id}`" @close="resetting = null">
    <form id="reset-password" @submit.prevent="resetPassword">
      <p class="small muted mono">{{ resetting.user_id }}</p>
      <label for="rp-password">New password</label>
      <input id="rp-password" v-model="newPassword" type="password" autocomplete="new-password" required />
      <p class="small muted">At least {{ minLength }} characters.</p>
      <label class="inline"><input v-model="signOut" type="checkbox" /> Sign them out everywhere</label>
      <p v-if="formError" class="error small" role="alert">{{ formError }}</p>
    </form>
    <template #footer>
      <button @click="resetting = null">Cancel</button>
      <button class="primary" form="reset-password" :disabled="!newPassword">Set password</button>
    </template>
  </ModalDialog>
</template>

<style scoped>
.filters { margin-bottom: 0.75rem; gap: 1rem; }
form input:not([type="checkbox"]) { width: 100%; margin-bottom: 0.6rem; }
.filters input:not([type="checkbox"]) { width: 20rem; }
.actions { white-space: nowrap; text-align: right; }
.actions button { margin-left: 0.3rem; }
.details td { background: var(--panel-alt); }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(12rem, 1fr)); gap: 1rem; }
.remove-llm { margin-top: 0.4rem; }
.connection { margin-bottom: 0.35rem; }
h4 { margin: 0 0 0.3rem; }
.more { margin-top: 0.75rem; }
</style>
