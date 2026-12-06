<script setup lang="ts">
// The profile's "Connections" section: my accounts on company services (GitLab,
// Jira, ...) that agents use to act as me. I paste a personal access token; the
// server checks it with the service and never shows it again.
import { computed, nextTick, onMounted, reactive, ref } from "vue";
import { type ConnectionService, type ConnectionsAccount, connections } from "../lib/fcs";
import { errorText } from "../lib/session";
import { agents, loadConnections, notify } from "../lib/store";

/** The service to scroll to and focus once loaded (opened from an agent's notice). */
const props = defineProps<{ focus?: string | null; open?: boolean }>();
const section = ref<HTMLElement | null>(null);

const account = ref<ConnectionsAccount | null>(null);
const forms = reactive<Record<string, { token: string; username: string; editing: boolean; busy: string; error: string }>>({});
const shown = computed(() => !!account.value?.available && account.value.services.length > 0);

function form(id: string) {
  forms[id] ??= { token: "", username: "", editing: false, busy: "", error: "" };
  return forms[id];
}

/** Agents that work with this service as me. */
function usedBy(id: string): string {
  return agents.value
    .filter((a) => a.connections?.some((s) => s.id === id))
    .map((a) => a.display_name)
    .join(", ");
}

function host(url: string): string {
  try {
    return new URL(url).host;
  } catch {
    return url;
  }
}

async function load(): Promise<void> {
  account.value = await connections.get().catch(() => null);
  for (const s of account.value?.services ?? []) {
    const f = form(s.id);
    f.username = s.connection?.username ?? f.username;
    f.editing = !s.connection?.usable;
    f.token = "";
  }
}

onMounted(async () => {
  await load();
  if ((props.focus || props.open) && shown.value) {
    await nextTick();
    const target = props.focus ? section.value?.querySelector<HTMLElement>(`[data-service="${props.focus}"]`) : section.value;
    (target ?? section.value)?.scrollIntoView({ block: "start" });
    if (props.focus) section.value?.querySelector<HTMLElement>(`#conn-token-${props.focus}`)?.focus();
  }
});

async function afterChange(message: string): Promise<void> {
  notify(message);
  await Promise.all([load(), loadConnections()]);
}

async function save(s: ConnectionService, recheck = false): Promise<void> {
  const f = form(s.id);
  f.busy = recheck ? "check" : "save";
  f.error = "";
  try {
    const body: { token?: string; username?: string } = {};
    if (!recheck) body.token = f.token.trim();
    if (s.needs_username) body.username = f.username.trim();
    const { connection } = await connections.save(s.id, body);
    await afterChange(
      recheck
        ? `${s.name}: your token works`
        : `Connected ${s.name}${connection.account_name ? ` as ${connection.account_name}` : ""}`,
    );
  } catch (e) {
    f.error = errorText(e);
    if (recheck) await Promise.all([load(), loadConnections()]);
  } finally {
    f.busy = "";
  }
}

async function remove(s: ConnectionService): Promise<void> {
  if (!confirm(`Disconnect ${s.name}? Agents can't work with it as you until you connect it again.`)) return;
  const f = form(s.id);
  f.busy = "remove";
  try {
    await connections.remove(s.id);
    await afterChange(`Disconnected ${s.name}`);
  } catch (e) {
    f.error = errorText(e);
  } finally {
    f.busy = "";
  }
}

function ready(s: ConnectionService): boolean {
  const f = form(s.id);
  return !!f.token.trim() && (!s.needs_username || !!f.username.trim());
}
</script>

<template>
  <section v-if="shown" id="connections" ref="section" class="connections">
    <h3>Connections</h3>
    <p class="small muted">
      Agents can work with these services as you, with your access. Connect your account with a personal access token:
      it's stored encrypted and never shown again.
    </p>

    <div v-for="s in account!.services" :key="s.id" class="service" :data-service="s.id">
      <div class="row head">
        <b>{{ s.name }}</b>
        <span class="muted small mono">{{ host(s.base_url) }}</span>
        <span class="spacer" />
        <span v-if="s.connection?.usable" class="badge ok">connected</span>
        <span v-else-if="s.connection?.status === 'refused'" class="badge danger">token refused</span>
        <span v-else-if="s.connection" class="badge warn">needs your token</span>
      </div>
      <p v-if="usedBy(s.id)" class="small muted used-by">Used by {{ usedBy(s.id) }}</p>

      <div v-if="s.connection?.usable" class="small status">
        ✓ Connected<template v-if="s.connection.account_name"> as <b>{{ s.connection.account_name }}</b></template
        ><template v-if="s.connection.token_hint">, token ending in {{ s.connection.token_hint }}</template>.
      </div>
      <div v-else-if="s.connection?.status === 'refused'" class="small status warn">
        {{ s.name }} refused your saved token: it may have expired or been revoked. Paste a new one.
      </div>
      <div v-else-if="s.connection" class="small status warn">Your saved token can't be used any more. Paste it again.</div>

      <form v-if="form(s.id).editing" class="form" @submit.prevent="save(s)">
        <template v-if="s.needs_username">
          <label :for="`conn-user-${s.id}`">User name</label>
          <input :id="`conn-user-${s.id}`" v-model="form(s.id).username" autocomplete="username" spellcheck="false" />
        </template>
        <label :for="`conn-token-${s.id}`">
          Personal access token
          <a v-if="s.token_url" :href="s.token_url" target="_blank" rel="noopener noreferrer" class="small">Create one</a>
        </label>
        <input
          :id="`conn-token-${s.id}`"
          v-model="form(s.id).token"
          type="password"
          autocomplete="off"
          spellcheck="false"
          :placeholder="`Your ${s.name} token`"
        />
        <p v-if="form(s.id).error" class="error small" role="alert">{{ form(s.id).error }}</p>
        <div class="row actions">
          <button class="primary" :disabled="!!form(s.id).busy || !ready(s)">
            {{ form(s.id).busy === "save" ? (s.checks_token ? "Checking…" : "Saving…") : s.connection ? "Save token" : "Connect" }}
          </button>
          <button v-if="s.connection?.usable" type="button" @click="form(s.id).editing = false">Cancel</button>
          <button v-else-if="s.connection" type="button" class="danger" :disabled="!!form(s.id).busy" @click="remove(s)">
            Remove
          </button>
        </div>
      </form>
      <template v-else>
        <p v-if="form(s.id).error" class="error small" role="alert">{{ form(s.id).error }}</p>
        <div class="row actions">
          <button type="button" @click="form(s.id).editing = true">Replace token</button>
          <button v-if="s.checks_token" type="button" :disabled="!!form(s.id).busy" @click="save(s, true)">
            {{ form(s.id).busy === "check" ? "Checking…" : "Check again" }}
          </button>
          <button type="button" class="danger" :disabled="!!form(s.id).busy" @click="remove(s)">Disconnect</button>
        </div>
      </template>
    </div>
  </section>
</template>

<style scoped>
h3 { font-size: 0.75rem; text-transform: uppercase; color: var(--muted); margin: 1.5rem 0 0.5rem; }
.service { border: 1px solid var(--border); border-radius: 8px; padding: 0.6rem 0.75rem; margin-bottom: 0.6rem; }
.head { gap: 0.5rem; align-items: baseline; }
.used-by { margin: 0.15rem 0 0; }
.status { background: var(--panel-alt); border-radius: 6px; padding: 0.4rem 0.6rem; margin: 0.45rem 0; }
.status.warn { background: var(--warn-soft); }
.form { margin-top: 0.5rem; }
.form input { width: 100%; margin-bottom: 0.5rem; }
.form label { display: flex; gap: 0.5rem; align-items: baseline; }
.actions { gap: 0.5rem; margin-top: 0.25rem; flex-wrap: wrap; }
</style>
