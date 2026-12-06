<script setup lang="ts">
import { onMounted, ref } from "vue";
import { type AdminServer, admin } from "../../lib/fcs";
import { formatSize } from "../../lib/media";
import { errorText } from "../../lib/session";

const info = ref<AdminServer | null>(null);
const error = ref("");
async function load(): Promise<void> {
  try {
    info.value = await admin.server();
  } catch (e) {
    error.value = errorText(e);
  }
}
onMounted(load);
</script>

<template>
  <p v-if="error" class="error">{{ error }}</p>
  <div v-if="info">
    <div class="cards">
      <div class="card"><div class="n">{{ info.users.active }}</div><div class="muted">active users <span class="small">({{ info.users.total }} total)</span></div></div>
      <div class="card"><div class="n">{{ info.rooms }}</div><div class="muted">rooms</div></div>
      <div class="card"><div class="n">{{ info.events }}</div><div class="muted">events</div></div>
      <div class="card"><div class="n">{{ info.media.count }}</div><div class="muted">media files ({{ formatSize(info.media.bytes) }})</div></div>
      <div class="card"><div class="n">{{ info.media.remote.count }}</div><div class="muted">copies from other servers ({{ formatSize(info.media.remote.bytes) }})</div></div>
      <div v-if="info.agents?.own_providers_available" class="card">
        <div class="n">{{ info.agents.users_with_provider }}</div>
        <div class="muted">people with their own AI provider</div>
      </div>
      <div class="card">
        <div class="n">{{ info.federation.destinations }}</div>
        <div class="muted">federated servers</div>
        <span v-if="info.federation.failing_destinations" class="badge danger">{{ info.federation.failing_destinations }} failing</span>
      </div>
    </div>
    <table class="data">
      <tbody>
        <tr><th>Server name</th><td class="mono">{{ info.server_name }}</td></tr>
        <tr><th>Version</th><td>fast-chat-server {{ info.version }}</td></tr>
        <tr><th>Database</th><td>{{ info.database }}</td></tr>
        <tr><th>Bus</th><td>{{ info.bus }}</td></tr>
        <tr><th>Federation</th><td>{{ info.federation.mode }}</td></tr>
        <tr><th>Media storage</th><td>{{ info.media.backend === "s3" ? "S3" : "Local disk" }}</td></tr>
        <tr>
          <th>Other servers' media</th>
          <td>{{ info.media.remote.cache_days ? `Copies not viewed for ${info.media.remote.cache_days} days are removed` : "Copies are kept forever" }}</td>
        </tr>
        <tr v-if="info.agents?.registered">
          <th>Agents</th>
          <td>
            {{ info.agents.registered }} {{ info.agents.registered === 1 ? "agent" : "agents" }}.
            {{ info.agents.credentials === "user" ? "By default they run on each person's own AI provider" : "By default they run on the server's model and key" }}
            (an agent can override this).
          </td>
        </tr>
        <tr v-if="info.agents?.connections?.length">
          <th>Connections</th>
          <td>
            <span v-for="(s, i) in info.agents.connections" :key="s.id">
              {{ i ? " · " : "" }}{{ s.name }}: {{ s.users }} {{ s.users === 1 ? "person" : "people" }} connected
            </span>
          </td>
        </tr>
      </tbody>
    </table>
    <button class="refresh" @click="load">Refresh</button>
  </div>
</template>

<style scoped>
.cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(11rem, 1fr)); gap: 0.75rem; margin-bottom: 1.25rem; }
.card { background: var(--panel-alt); border-radius: 8px; padding: 0.9rem 1rem; }
.n { font-size: 1.6rem; font-weight: 700; }
.refresh { margin-top: 1rem; }
table.data th { width: 10rem; }
</style>
