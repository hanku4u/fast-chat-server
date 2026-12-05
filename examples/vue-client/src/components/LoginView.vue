<script setup lang="ts">
import { onMounted, ref } from "vue";
import { type ServerInfo, serverInfo } from "../lib/fcs";
import { config, devLogin, errorText, startLogin } from "../lib/session";

const props = defineProps<{ error?: string }>();
const info = ref<ServerInfo | null>(null);
const busy = ref(false);
const devError = ref("");
onMounted(async () => (info.value = await serverInfo()));

async function continueAsTemporaryUser(): Promise<void> {
  busy.value = true;
  devError.value = "";
  try {
    await devLogin();
  } catch (e) {
    devError.value = `Couldn't sign in: ${errorText(e)}`;
    busy.value = false;
  }
}
</script>

<template>
  <div class="login">
    <div class="card">
      <div class="logo">💬</div>
      <h1>{{ config.brand }}</h1>
      <p class="muted">
        <template v-if="info?.sso.enabled === false && info.dev_login">Chat</template>
        <template v-else>Sign in with your GitLab account to chat with your department</template>
        <template v-if="info"> on <b>{{ info.server_name }}</b></template>.
      </p>
      <p v-if="props.error || devError" class="error">{{ devError || props.error }}</p>
      <button v-if="info?.sso.enabled !== false" class="primary big" @click="startLogin">Sign in with GitLab</button>
      <div v-if="info?.dev_login" class="dev">
        <button :class="info.sso.enabled ? 'big' : 'primary big'" :disabled="busy" @click="continueAsTemporaryUser">
          {{ busy ? "Signing in…" : "Continue as a temporary user" }}
        </button>
        <p class="small muted">
          Development mode: you get a new user with a random name and no password.
          After you sign out you can't sign back in as that user.
        </p>
      </div>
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
.login { height: 100%; display: flex; align-items: center; justify-content: center; background: radial-gradient(circle at 20% 10%, var(--accent-soft), transparent 45%), radial-gradient(circle at 85% 90%, var(--agent-soft), transparent 40%), var(--bg); }
.card { background: var(--modal); border-radius: 8px; padding: 2.5rem 2.25rem; width: min(28rem, 92vw); text-align: center; box-shadow: var(--shadow); }
.logo { font-size: 2.5rem; }
h1 { margin: 0.5rem 0; font-size: 1.5rem; }
.big { font-size: 1rem; padding: 0.6rem 1.4rem; margin: 1rem 0; }
.dev { border-top: 1px solid var(--border); margin: 0.25rem 0 1rem; padding-top: 0.5rem; }
.dev .big { margin: 0.75rem 0 0.4rem; }
.dev p { margin: 0; }
.facts { display: flex; justify-content: center; gap: 1.25rem; margin: 0.5rem 0; }
.facts dt { font-weight: 600; }
.facts dd { margin: 0; }
</style>
