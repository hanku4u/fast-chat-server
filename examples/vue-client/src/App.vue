<script setup lang="ts">
import { onMounted, ref, watch } from "vue";
import AdminView from "./components/admin/AdminView.vue";
import ChatLayout from "./components/ChatLayout.vue";
import LoginView from "./components/LoginView.vue";
import { loadExtras, toast, view } from "./lib/store";
import { client, config, errorText, loadConfig, ready, resumeSession } from "./lib/session";

const loading = ref(true);
const error = ref("");

onMounted(async () => {
  await loadConfig();
  document.title = config.value.brand;
  try {
    await resumeSession();
  } catch (e) {
    error.value = `Sign-in failed: ${errorText(e)}`;
  } finally {
    loading.value = false;
  }
});

watch(ready, (isReady) => {
  if (isReady) void loadExtras();
});
</script>

<template>
  <div v-if="loading || (client && !ready)" class="splash">
    <div class="spinner" />
    <p class="muted">{{ client ? "Syncing…" : "Loading…" }}</p>
  </div>
  <LoginView v-else-if="!client" :error="error" />
  <AdminView v-else-if="view === 'admin'" />
  <ChatLayout v-else />
  <div v-if="toast" class="toast" :class="{ error: toast.error }" role="status">{{ toast.text }}</div>
</template>

<style scoped>
.splash { height: 100%; display: flex; flex-direction: column; align-items: center; justify-content: center; }
.spinner { width: 2rem; height: 2rem; border: 3px solid var(--border); border-top-color: var(--accent); border-radius: 50%; animation: spin 0.8s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }
</style>
