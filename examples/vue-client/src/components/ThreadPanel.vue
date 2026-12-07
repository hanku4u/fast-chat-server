<script setup lang="ts">
import type { Room } from "matrix-js-sdk";
import { computed, provide } from "vue";
import MessageComposer from "./MessageComposer.vue";
import MessageView from "./MessageView.vue";
import { COMPOSER, createComposerTarget } from "./composer";
import { me, track } from "../lib/session";
import { panel, threadRootId } from "../lib/store";
import { buildTimeline } from "../lib/timeline";

const props = defineProps<{ room: Room }>();
const c = me();
provide(COMPOSER, createComposerTarget());

const built = computed(() => {
  track();
  return buildTimeline(props.room, c.getUserId()!);
});
const root = computed(() => (threadRootId.value ? built.value.byId.get(threadRootId.value) : undefined));
const replies = computed(() => (threadRootId.value ? (built.value.threads.get(threadRootId.value) ?? []) : []));
</script>

<template>
  <aside class="panel thread-panel">
    <header class="row">
      <h3>Thread</h3>
      <span class="spacer" />
      <button class="icon" aria-label="Close thread" @click="panel = 'none'">✕</button>
    </header>
    <div class="messages">
      <template v-if="root">
        <MessageView :room="room" :item="root" :by-id="built.byId" in-thread />
        <div class="divider small muted">{{ replies.length }} {{ replies.length === 1 ? "reply" : "replies" }}</div>
        <MessageView v-for="r in replies" :key="r.id" :room="room" :item="r" :by-id="built.byId" in-thread />
      </template>
      <p v-else class="muted pad">The start of this thread isn't loaded. Scroll up in the room to load older messages.</p>
    </div>
    <MessageComposer
      v-if="threadRootId"
      :room="room"
      :thread-root="threadRootId"
      :latest-in-thread="replies.at(-1)?.id"
      placeholder="Reply in thread"
    />
  </aside>
</template>

<style scoped>
.panel { background: var(--panel); border-left: 1px solid var(--border); display: flex; flex-direction: column; min-height: 0; }
header { height: 48px; flex-shrink: 0; padding: 0 0.75rem 0 1rem; box-shadow: 0 1px 0 rgba(0, 0, 0, 0.2); }
h3 { margin: 0; font-size: 1rem; }
.messages { flex: 1; overflow-y: auto; padding: 0.5rem 0; }
.divider { margin: 0.5rem 1.25rem; border-bottom: 1px solid var(--border); padding-bottom: 0.25rem; }
.pad { padding: 1rem; }

/* Phones: a thread is a full-screen sheet over the room, like the member list. */
@media (max-width: 48rem) {
  .panel { position: fixed; inset: 56px 0 0; z-index: 30; border-left: none; }
  .messages { padding-bottom: max(0.5rem, env(safe-area-inset-bottom)); }
}
</style>
