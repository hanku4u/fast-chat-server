<script setup lang="ts">
import { onMounted, ref } from "vue";
import { type ServerInfo, serverInfo } from "../lib/fcs";
import { config, startLogin } from "../lib/session";

defineProps<{ error?: string }>();
const info = ref<ServerInfo | null>(null);
onMounted(async () => (info.value = await serverInfo()));
</script>

<template>
  <div class="login">
    <div class="card">
      <div class="logo">💬</div>
      <h1>{{ config.brand }}</h1>
      <p class="muted">
        Sign in with your GitLab account to chat with your department
        <template v-if="info">on <b>{{ info.server_name }}</b></template>.
      </p>
      <p v-if="error" class="error">{{ error }}</p>
      <button class="primary big" @click="startLogin">Sign in with GitLab</button>
      <dl v-if="info" class="facts small muted">
        <div><dt>Server</dt><dd>fast-chat-server {{ info.version }}</dd></div>
        <div><dt>Federation</dt><dd>{{ info.federation.mode }}</dd></div>
        <div><dt>Room version</dt><dd>{{ info.default_room_version }}</dd></div>
      </dl>
      <p class="small muted">Homeserver: <span class="mono">{{ config.homeserverUrl }}</span></p>
    </div>
  </div>
</template>

<style scoped>
.login { height: 100%; display: flex; align-items: center; justify-content: center; background: linear-gradient(160deg, #e9eefc, #f6f7f9 60%); }
.card { background: var(--panel); border-radius: 16px; padding: 2.5rem 2.25rem; width: min(26rem, 92vw); text-align: center; box-shadow: 0 10px 40px rgba(30, 40, 80, 0.12); }
.logo { font-size: 2.5rem; }
h1 { margin: 0.5rem 0; font-size: 1.5rem; }
.big { font-size: 1rem; padding: 0.6rem 1.4rem; margin: 1rem 0; }
.facts { display: flex; justify-content: center; gap: 1.25rem; margin: 0.5rem 0; }
.facts dt { font-weight: 600; }
.facts dd { margin: 0; }
</style>
