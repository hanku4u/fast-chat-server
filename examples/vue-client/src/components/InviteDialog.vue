<script setup lang="ts">
// Invite people (and agents) to a room. Pick several, then send the invites
// together. Users on other servers are invited by their full Matrix ID.
import type { Room } from "matrix-js-sdk";
import { computed, ref } from "vue";
import ModalDialog from "./ModalDialog.vue";
import UserAvatar from "./UserAvatar.vue";
import UserPicker from "./UserPicker.vue";
import { errorText, me, track } from "../lib/session";
import { agents, notify } from "../lib/store";

const props = defineProps<{ room: Room }>();
const emit = defineEmits<{ close: [] }>();
const c = me();
const picked = ref<string[]>([]);
const busy = ref(false);
const error = ref("");

// Already in the room, or already invited.
const present = computed(() => {
  track();
  return props.room
    .getMembers()
    .filter((m) => m.membership === "join" || m.membership === "invite")
    .map((m) => m.userId);
});

const agentChoices = computed(() => agents.value.filter((a) => !present.value.includes(a.user_id)));

function toggle(userId: string): void {
  picked.value = picked.value.includes(userId) ? picked.value.filter((u) => u !== userId) : [...picked.value, userId];
}

function label(userId: string): string {
  return agents.value.find((a) => a.user_id === userId)?.display_name ?? userId;
}

async function send(): Promise<void> {
  busy.value = true;
  error.value = "";
  const failed: string[] = [];
  for (const userId of picked.value) {
    try {
      await c.invite(props.room.roomId, userId);
    } catch (e) {
      failed.push(`${userId}: ${errorText(e)}`);
    }
  }
  busy.value = false;
  const sent = picked.value.length - failed.length;
  if (failed.length) {
    error.value = failed.join("\n");
    picked.value = picked.value.filter((u) => failed.some((f) => f.startsWith(`${u}:`)));
    if (sent) notify(`Invited ${sent} of ${sent + failed.length}`);
  } else {
    notify(sent === 1 ? `Invited ${label(picked.value[0])}` : `Invited ${sent} people`);
    emit("close");
  }
}
</script>

<template>
  <ModalDialog :title="`Invite people to ${room.name}`" @close="emit('close')">
    <p class="muted small intro">
      Search for colleagues on this server, or enter a full Matrix ID such as <span class="mono">@carol:sales.example</span>
      to invite someone on another server.
    </p>
    <div v-if="picked.length" class="chips">
      <span v-for="u in picked" :key="u" class="chip">
        {{ label(u) }}
        <button type="button" class="icon" :aria-label="`Remove ${u}`" @click="toggle(u)">✕</button>
      </span>
    </div>
    <UserPicker :exclude="[...present, ...picked]" :include-agents="false" @pick="toggle" />

    <template v-if="agentChoices.length">
      <label>Agents</label>
      <div class="agents">
        <button
          v-for="a in agentChoices"
          :key="a.user_id"
          type="button"
          class="agent"
          :class="{ on: picked.includes(a.user_id) }"
          :aria-pressed="picked.includes(a.user_id)"
          :title="a.description"
          @click="toggle(a.user_id)"
        >
          <UserAvatar :name="a.display_name" :mxc="a.avatar_url" :size="20" agent />
          {{ a.display_name }}
        </button>
      </div>
    </template>
    <p v-if="error" class="error small pre">{{ error }}</p>

    <template #footer>
      <button @click="emit('close')">Cancel</button>
      <button class="primary" :disabled="!picked.length || busy" @click="send">
        {{ busy ? "Inviting…" : picked.length > 1 ? `Invite ${picked.length}` : "Invite" }}
      </button>
    </template>
  </ModalDialog>
</template>

<style scoped>
.intro { margin-top: 0; }
.chips { display: flex; flex-wrap: wrap; gap: 0.3rem; margin-bottom: 0.5rem; }
.chip { display: inline-flex; align-items: center; background: var(--accent-soft); color: var(--accent-text); border-radius: 4px; padding: 0.1rem 0.1rem 0.1rem 0.5rem; font-size: 0.85rem; }
.agents { display: flex; flex-wrap: wrap; gap: 0.4rem; }
.agent { display: inline-flex; align-items: center; gap: 0.4rem; padding: 0.3rem 0.6rem; }
.agent.on { background: var(--accent); color: #fff; }
.pre { white-space: pre-line; }
</style>
