<script setup lang="ts">
import type { IMyDevice } from "matrix-js-sdk";
import { onMounted, ref } from "vue";
import AiProviderSettings from "./AiProviderSettings.vue";
import ConnectionsSettings from "./ConnectionsSettings.vue";
import ModalDialog from "./ModalDialog.vue";
import UserAvatar from "./UserAvatar.vue";
import { type Account, account, formatTs } from "../lib/fcs";
import { uploadAvatar } from "../lib/media";
import { changePassword, errorText, logout, me } from "../lib/session";
import { connectionFocus, loadMyProfile, myProfile, notify, profileSection } from "../lib/store";
import { type ThemeChoice, themeChoice } from "../lib/theme";

const themes: { id: ThemeChoice; label: string }[] = [
  { id: "dark", label: "Dark" },
  { id: "light", label: "Light" },
  { id: "system", label: "Match my system" },
];

const emit = defineEmits<{ close: [] }>();
// Opened at the AI provider section (from an agent's notice)?
const focusAi = profileSection.value === "ai";
// Or at Connections (from an agent that needs one), at one service.
const openConnections = profileSection.value === "connections";
const focusConnection = connectionFocus.value;
profileSection.value = null;
connectionFocus.value = null;
const c = me();
const displayName = ref(myProfile.value.displayname ?? "");
const devices = ref<IMyDevice[]>([]);
const fileInput = ref<HTMLInputElement | null>(null);

async function loadDevices(): Promise<void> {
  devices.value = (await c.getDevices()).devices.sort((a, b) => (b.last_seen_ts ?? 0) - (a.last_seen_ts ?? 0));
}
const acct = ref<Account | null>(null);
onMounted(async () => {
  await loadDevices();
  acct.value = await account().catch(() => null);
});

const pw = ref({ current: "", next: "", confirm: "", keepOthers: false });
const pwBusy = ref(false);
const pwError = ref("");
async function savePassword(): Promise<void> {
  pwError.value = "";
  if (pw.value.next !== pw.value.confirm) {
    pwError.value = "The new passwords don't match.";
    return;
  }
  pwBusy.value = true;
  try {
    await changePassword(pw.value.current, pw.value.next, pw.value.keepOthers);
    notify(pw.value.keepOthers ? "Password changed" : "Password changed; your other sessions were signed out");
    pw.value = { current: "", next: "", confirm: "", keepOthers: false };
    await loadDevices();
  } catch (e) {
    pwError.value = errorText(e);
  } finally {
    pwBusy.value = false;
  }
}

async function saveName(): Promise<void> {
  try {
    await c.setDisplayName(displayName.value.trim());
    await loadMyProfile();
    notify("Display name updated in all your rooms");
  } catch (e) {
    notify(errorText(e), true);
  }
}

async function changeAvatar(files: FileList | null): Promise<void> {
  const file = files?.[0];
  if (!file) return;
  try {
    await c.setAvatarUrl(await uploadAvatar(file));
    await loadMyProfile();
    notify("Avatar updated");
  } catch (e) {
    notify(errorText(e), true);
  }
}

async function removeDevice(id: string): Promise<void> {
  if (!confirm("Sign out this session?")) return;
  try {
    await c.deleteDevice(id);
    await loadDevices();
  } catch (e) {
    notify(errorText(e), true);
  }
}
</script>

<template>
  <ModalDialog title="Your profile" wide @close="emit('close')">
    <div class="row top">
      <button class="avatar-button" title="Change avatar" @click="fileInput?.click()">
        <UserAvatar :name="myProfile.displayname || c.getUserId()!" :mxc="myProfile.avatar_url" :size="72" />
        <span class="small">Change</span>
      </button>
      <input ref="fileInput" type="file" accept="image/*" hidden @change="changeAvatar(($event.target as HTMLInputElement).files)" />
      <div class="grow">
        <label for="dn">Display name</label>
        <form class="row" @submit.prevent="saveName">
          <input id="dn" v-model="displayName" class="grow" />
          <button class="primary" :disabled="!displayName.trim()">Save</button>
        </form>
        <p class="small muted mono">{{ c.getUserId() }}</p>
        <p v-if="acct?.identity_providers.includes('gitlab')" class="small muted">Your account comes from GitLab. Group membership decides which servers you can use.</p>
      </div>
    </div>

    <h3>Appearance</h3>
    <div class="themes" role="radiogroup" aria-label="Theme">
      <label v-for="t in themes" :key="t.id" class="theme" :class="[t.id, { on: themeChoice === t.id }]">
        <input v-model="themeChoice" type="radio" name="theme" :value="t.id" />
        <span class="swatch" aria-hidden="true" />
        {{ t.label }}
      </label>
    </div>

    <AiProviderSettings :focus="focusAi" />
    <ConnectionsSettings :open="openConnections" :focus="focusConnection" />

    <template v-if="acct?.has_password">
      <h3>Password</h3>
      <form class="password" @submit.prevent="savePassword">
        <label for="pw-current">Current password</label>
        <input id="pw-current" v-model="pw.current" type="password" autocomplete="current-password" required />
        <div class="row pair">
          <div>
            <label for="pw-new">New password</label>
            <input id="pw-new" v-model="pw.next" type="password" autocomplete="new-password" required />
          </div>
          <div>
            <label for="pw-confirm">Confirm new password</label>
            <input id="pw-confirm" v-model="pw.confirm" type="password" autocomplete="new-password" required />
          </div>
        </div>
        <label class="inline"><input v-model="pw.keepOthers" type="checkbox" /> Keep my other sessions signed in</label>
        <p v-if="pwError" class="error small" role="alert">{{ pwError }}</p>
        <button class="primary" :disabled="pwBusy || !pw.current || !pw.next">{{ pwBusy ? "Changing…" : "Change password" }}</button>
      </form>
    </template>

    <h3>Sessions</h3>
    <table class="data small">
      <thead><tr><th>Session</th><th>Last seen</th><th /></tr></thead>
      <tbody>
        <tr v-for="d in devices" :key="d.device_id">
          <td>
            {{ d.display_name ?? "Unnamed" }}
            <span v-if="d.device_id === c.getDeviceId()" class="badge ok">this one</span>
            <div class="muted mono">{{ d.device_id }}</div>
          </td>
          <td>{{ formatTs(d.last_seen_ts) }}<div class="muted">{{ d.last_seen_ip }}</div></td>
          <td><button v-if="d.device_id !== c.getDeviceId()" class="danger" @click="removeDevice(d.device_id)">Sign out</button></td>
        </tr>
      </tbody>
    </table>
    <template #footer>
      <button class="danger" @click="logout(true)">Sign out everywhere</button>
      <button @click="logout()">Sign out</button>
    </template>
  </ModalDialog>
</template>

<style scoped>
.top { align-items: flex-start; gap: 1rem; }
.grow { flex: 1; min-width: 0; }
.avatar-button { border: none; display: flex; flex-direction: column; align-items: center; gap: 0.2rem; padding: 0.25rem; }
.password input:not([type="checkbox"]) { width: 100%; margin-bottom: 0.6rem; }
.password .pair { gap: 0.75rem; align-items: flex-start; }
.password .pair > div { flex: 1; }
.password .inline { margin: 0.25rem 0 0.6rem; }
h3 { font-size: 0.75rem; text-transform: uppercase; color: var(--muted); margin: 1.5rem 0 0.5rem; }
.themes { display: flex; gap: 0.75rem; flex-wrap: wrap; }
.theme { display: flex; flex-direction: column; align-items: center; gap: 0.4rem; margin: 0; cursor: pointer; font-size: 0.85rem; font-weight: 500; text-transform: none; letter-spacing: 0; color: var(--text); }
.theme input { position: absolute; opacity: 0; pointer-events: none; }
.swatch { width: 4.5rem; height: 3rem; border-radius: 8px; border: 2px solid var(--border-strong); }
.theme.on .swatch { border-color: var(--accent); box-shadow: 0 0 0 2px var(--accent-soft); }
.theme input:focus-visible + .swatch { outline: 2px solid var(--accent); outline-offset: 2px; }
.dark .swatch { background: linear-gradient(90deg, #2b2d31 35%, #313338 35%); }
.light .swatch { background: linear-gradient(90deg, #f2f3f5 35%, #ffffff 35%); }
.system .swatch { background: linear-gradient(135deg, #313338 50%, #ffffff 50%); }
</style>
