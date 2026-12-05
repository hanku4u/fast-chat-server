<script setup lang="ts">
// Search the server's user directory, or enter a full Matrix ID (needed for users
// on other servers: the directory only lists local users).
import { computed, ref, watch } from "vue";
import UserAvatar from "./UserAvatar.vue";
import { agents, isAgent } from "../lib/store";
import { me } from "../lib/session";

const props = withDefaults(defineProps<{ exclude?: string[]; includeAgents?: boolean }>(), {
  exclude: () => [],
  includeAgents: true,
});
const emit = defineEmits<{ pick: [userId: string] }>();
const c = me();
const term = ref("");
const results = ref<{ user_id: string; display_name?: string; avatar_url?: string }[]>([]);
let seq = 0;

const fullId = computed(() => (/^@[^:\s]+:[^\s]+$/.test(term.value.trim()) ? term.value.trim() : null));

watch(term, async (value) => {
  const mine = ++seq;
  const q = value.trim().replace(/^@/, "");
  if (!q) {
    results.value = props.includeAgents
      ? agents.value.map((a) => ({ user_id: a.user_id, display_name: a.display_name, avatar_url: a.avatar_url ?? undefined }))
      : [];
    return;
  }
  try {
    const res = await c.searchUserDirectory({ term: q, limit: 10 });
    if (mine === seq) results.value = res.results;
  } catch {
    if (mine === seq) results.value = [];
  }
}, { immediate: true });

const shown = computed(() =>
  results.value.filter((u) => u.user_id !== c.getUserId() && !props.exclude.includes(u.user_id)),
);

function pick(userId: string): void {
  emit("pick", userId);
  term.value = "";
}
</script>

<template>
  <div class="picker">
    <input v-model="term" placeholder="Search by name, or enter @user:server" aria-label="Find a user" autofocus />
    <ul>
      <li v-if="fullId && !shown.some((u) => u.user_id === fullId)">
        <button class="item" @click="pick(fullId)">
          <UserAvatar :name="fullId" :size="26" />
          <span><b>{{ fullId }}</b><br /><span class="small muted">Invite by Matrix ID (works across servers)</span></span>
        </button>
      </li>
      <li v-for="u in shown" :key="u.user_id">
        <button class="item" @click="pick(u.user_id)">
          <UserAvatar :name="u.display_name ?? u.user_id" :mxc="u.avatar_url" :size="26" :agent="isAgent(u.user_id)" />
          <span>
            <b>{{ u.display_name ?? u.user_id }}</b>
            <span v-if="isAgent(u.user_id)" class="badge agent">agent</span>
            <br /><span class="small muted">{{ u.user_id }}</span>
          </span>
        </button>
      </li>
      <li v-if="term && !shown.length && !fullId" class="small muted empty">
        No users found. People appear here once they have signed in at least once.
      </li>
    </ul>
  </div>
</template>

<style scoped>
.picker input { width: 100%; }
ul { list-style: none; padding: 0; margin: 0.4rem 0 0; max-height: 16rem; overflow-y: auto; }
.item { display: flex; gap: 0.6rem; align-items: center; width: 100%; text-align: left; border: none; padding: 0.4rem 0.5rem; background: none; }
.item:hover:not(:disabled) { background: var(--hover); }
.empty { padding: 0.5rem; }
</style>
