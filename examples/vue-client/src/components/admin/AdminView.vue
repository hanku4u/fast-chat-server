<script setup lang="ts">
import { ref } from "vue";
import AdminAudit from "./AdminAudit.vue";
import AdminFederation from "./AdminFederation.vue";
import AdminMedia from "./AdminMedia.vue";
import AdminOverview from "./AdminOverview.vue";
import AdminRooms from "./AdminRooms.vue";
import AdminUsers from "./AdminUsers.vue";
import { view } from "../../lib/store";

const tabs = [
  { id: "overview", label: "Overview", component: AdminOverview },
  { id: "users", label: "Users", component: AdminUsers },
  { id: "rooms", label: "Rooms", component: AdminRooms },
  { id: "media", label: "Media", component: AdminMedia },
  { id: "federation", label: "Federation", component: AdminFederation },
  { id: "audit", label: "Audit log", component: AdminAudit },
] as const;
const tab = ref<(typeof tabs)[number]["id"]>("overview");
</script>

<template>
  <div class="admin">
    <header class="row">
      <button class="link" @click="view = 'chat'">← Back to chat</button>
      <h1>🛡 Server admin</h1>
    </header>
    <nav class="tabs">
      <button v-for="t in tabs" :key="t.id" :class="{ active: tab === t.id }" @click="tab = t.id">{{ t.label }}</button>
    </nav>
    <main>
      <KeepAlive>
        <component :is="tabs.find((t) => t.id === tab)!.component" />
      </KeepAlive>
    </main>
  </div>
</template>

<style scoped>
.admin { height: 100%; overflow-y: auto; background: var(--panel); }
header { padding: 1rem 2rem 0; gap: 1.5rem; }
h1 { font-size: 1.3rem; margin: 0; }
.tabs { display: flex; gap: 0.25rem; padding: 0.75rem 2rem 0; border-bottom: 1px solid var(--border); }
.tabs button { border: none; border-bottom: 2px solid transparent; border-radius: 0; background: none; padding: 0.5rem 0.9rem; color: var(--muted); }
.tabs button:hover:not(:disabled) { background: none; color: var(--text); }
.tabs button.active { border-bottom-color: var(--accent); color: var(--text); font-weight: 600; }
main { padding: 1.25rem 2rem 3rem; max-width: 72rem; }

/* Phones: the tabs scroll sideways and the tables (style.css) scroll instead of
   squeezing every column into the width of the screen. */
@media (max-width: 48rem) {
  header { padding: 0.75rem 1rem 0; gap: 0.75rem; }
  h1 { font-size: 1.1rem; }
  .tabs { padding: 0.5rem 0.75rem 0; overflow-x: auto; }
  .tabs button { padding: 0.55rem 0.7rem; white-space: nowrap; }
  main { padding: 0.9rem 0.85rem 2rem; }
}
</style>
