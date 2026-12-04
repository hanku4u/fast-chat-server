<script setup lang="ts">
import { onMounted, ref } from "vue";
import ChatView from "./ChatView.vue";
import { client, logout, resumeSession, startLogin } from "./matrix";

const loading = ref(true);
const error = ref("");

onMounted(async () => {
  try {
    await resumeSession();
  } catch (e) {
    error.value = String(e);
  } finally {
    loading.value = false;
  }
});
</script>

<template>
  <p v-if="loading">Loading…</p>
  <div v-else-if="!client" class="login">
    <h1>Department chat</h1>
    <p v-if="error" class="error">{{ error }}</p>
    <button @click="startLogin">Sign in with GitLab</button>
  </div>
  <div v-else>
    <header>
      Signed in as <b>{{ client.getUserId() }}</b>
      <button @click="logout">Sign out</button>
    </header>
    <ChatView />
  </div>
</template>

<style>
body { font-family: system-ui, sans-serif; margin: 0; }
header { padding: 0.5rem 1rem; border-bottom: 1px solid #ddd; display: flex; gap: 1rem; align-items: center; }
.login { max-width: 20rem; margin: 5rem auto; text-align: center; }
.error { color: #b00020; }
</style>
