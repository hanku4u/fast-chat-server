<script setup lang="ts">
// An agent's request to run tools that need a human decision. Approving or denying
// is a reaction on the request (the server also accepts a reply such as "approve").
import { EventType, RelationType, type Room } from "matrix-js-sdk";
import { computed, ref } from "vue";
import { errorText, me, track } from "../lib/session";
import { notify, powerLevel } from "../lib/store";
import { type MessageItem, nameOf } from "../lib/timeline";

const props = defineProps<{ room: Room; item: MessageItem }>();
const c = me();
const busy = ref(false);

const approval = computed(() => props.item.approval!);
const needed = computed(() => approval.value.min_power_level ?? 50);
const myLevel = computed(() => {
  track();
  return powerLevel(props.room, c.getUserId()!);
});
/** Tools that act as the requester (their connections): only they may approve. */
const requesterOnly = computed(() => approval.value.approval_by === "requester");
const isRequester = computed(() => approval.value.requester === c.getUserId());
const canApprove = computed(() => (requesterOnly.value ? isRequester.value : myLevel.value >= needed.value));
const canDeny = computed(() => isRequester.value || myLevel.value >= needed.value);
const decisions = computed(() =>
  props.item.reactions.filter((r) => [approval.value.approve_key, approval.value.deny_key].includes(r.key)),
);
const decided = computed(() => props.item.approvalOutcome ?? null);

function args(a: Record<string, unknown>): string {
  return Object.entries(a)
    .map(([k, v]) => `${k}=${JSON.stringify(v)}`)
    .join(", ");
}

async function decide(key: string): Promise<void> {
  busy.value = true;
  try {
    await c.sendEvent(props.room.roomId, EventType.Reaction, {
      "m.relates_to": { rel_type: RelationType.Annotation, event_id: props.item.id, key },
    });
  } catch (e) {
    notify(errorText(e), true);
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <div class="approval" :class="decided ?? 'waiting'">
    <div class="title row">
      <span>🔐 Approval needed</span>
      <span class="spacer" />
      <span v-if="decided === 'approved'" class="badge ok">approved</span>
      <span v-else-if="decided === 'denied'" class="badge danger">denied</span>
      <span v-else class="badge warn">waiting</span>
    </div>
    <ul class="calls">
      <li v-for="t in approval.tools" :key="t.tool_call_id ?? t.tool_name" class="mono">
        {{ t.tool_name }}({{ args(t.args) }})
      </li>
    </ul>
    <div v-if="!decided" class="row actions">
      <button class="primary" :disabled="busy || !canApprove" @click="decide(approval.approve_key)">
        {{ approval.approve_key }} Approve
      </button>
      <button class="danger" :disabled="busy || !canDeny" @click="decide(approval.deny_key)">
        {{ approval.deny_key }} Deny
      </button>
      <span v-if="requesterOnly" class="small muted">
        <template v-if="isRequester">It acts as you, so only you can approve.</template>
        <template v-else>
          Only {{ nameOf(room, approval.requester ?? "") }} can approve: it acts as them.
          <template v-if="canDeny">You can still deny.</template>
        </template>
      </span>
      <span v-else class="small muted">
        Needs power level {{ needed }} (you have {{ myLevel }}).
        <template v-if="!canApprove">The person who asked can still deny.</template>
      </span>
    </div>
    <p v-if="decisions.length" class="small muted">
      <template v-for="d in decisions" :key="d.key">
        {{ d.key }} {{ d.senders.map((s) => nameOf(room, s)).join(", ") }}&nbsp;
      </template>
    </p>
  </div>
</template>

<style scoped>
.approval { border-left: 4px solid var(--agent); background: var(--panel-alt); border-radius: 6px; padding: 0.7rem 0.9rem; margin-top: 0.35rem; max-width: 34rem; }
.approval.approved { border-left-color: var(--ok); }
.approval.denied { border-left-color: var(--danger); }
.title { font-weight: 600; }
.calls { margin: 0.4rem 0; padding-left: 1.1rem; }
.actions { flex-wrap: wrap; }
p { margin: 0.35rem 0 0; }
</style>
