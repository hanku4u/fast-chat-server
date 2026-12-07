<script setup lang="ts">
import { Direction, EventType, type Room } from "matrix-js-sdk";
import { computed, nextTick, onMounted, onUnmounted, provide, ref, watch } from "vue";
import MessageComposer from "./MessageComposer.vue";
import MessageView from "./MessageView.vue";
import { COMPOSER, createComposerTarget } from "./composer";
import { errorText, me, serverOf, track } from "../lib/session";
import {
  canInvite,
  isAgent,
  isDirect,
  missingConnections,
  navOpen,
  notify,
  openAiSettings,
  openConnections,
  openRoomDialog,
  ownProviderAgent,
  panel,
  providerConfigured,
  toggleNav,
} from "../lib/store";
import { buildTimeline, type TimelineItem } from "../lib/timeline";

const props = defineProps<{ room: Room }>();
const c = me();
provide(COMPOSER, createComposerTarget());

const scroller = ref<HTMLElement | null>(null);
const loadingOlder = ref(false);
const atStart = ref(false);

const built = computed(() => {
  track();
  return buildTimeline(props.room, c.getUserId()!);
});

type Row =
  | { kind: "date"; id: string; label: string }
  | (TimelineItem & { continuation?: boolean });

const rows = computed<Row[]>(() => {
  const out: Row[] = [];
  let lastDay = "";
  let prev: TimelineItem | null = null;
  for (const item of built.value.main) {
    const day = new Date(item.ts).toDateString();
    if (day !== lastDay) {
      out.push({ kind: "date", id: `date-${day}`, label: dayLabel(item.ts) });
      lastDay = day;
      prev = null;
    }
    const continuation =
      item.kind === "message" &&
      prev?.kind === "message" &&
      prev.sender === item.sender &&
      !item.replyTo &&
      !item.approval &&
      item.ts - prev.ts < 5 * 60_000;
    out.push({ ...item, continuation });
    prev = item;
  }
  return out;
});

function dayLabel(ts: number): string {
  const d = new Date(ts);
  const today = new Date();
  const yesterday = new Date(Date.now() - 86_400_000);
  if (d.toDateString() === today.toDateString()) return "Today";
  if (d.toDateString() === yesterday.toDateString()) return "Yesterday";
  return d.toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long", year: "numeric" });
}

const topic = computed(() => {
  track();
  return props.room.currentState.getStateEvents(EventType.RoomTopic, "")?.getContent().topic ?? "";
});
const memberCount = computed(() => {
  track();
  return props.room.getJoinedMembers().length;
});
const direct = computed(() => {
  track();
  return isDirect(props.room);
});
// Agents here that run on my own AI provider, while I haven't set one up.
const needProvider = computed(() => {
  track();
  if (providerConfigured.value) return [];
  return props.room
    .getMembers()
    .filter((m) => ["join", "invite"].includes(m.membership ?? ""))
    .map((m) => ownProviderAgent(m.userId))
    .filter((a) => a !== undefined);
});
const needProviderNames = computed(() => needProvider.value.map((a) => a.display_name).join(", "));
/** A direct chat with such an agent: nothing to say until a provider is set up. */
const providerGate = computed(() => {
  track();
  if (!direct.value || !needProvider.value.length) return false;
  return props.room
    .getMembers()
    .filter((m) => m.userId !== c.getUserId() && ["join", "invite"].includes(m.membership ?? ""))
    .every((m) => ownProviderAgent(m.userId));
});
// Agents here that work with company services as me, which I haven't connected.
const needConnections = computed(() => {
  track();
  return props.room
    .getMembers()
    .filter((m) => ["join", "invite"].includes(m.membership ?? ""))
    .map((m) => ({ userId: m.userId, missing: missingConnections(m.userId) }))
    .filter((a) => a.missing.length > 0);
});
const connectionNames = computed(() =>
  [...new Map(needConnections.value.flatMap((a) => a.missing).map((s) => [s.id, s.name])).values()].join(" and "),
);
const firstMissing = computed(() => needConnections.value[0]?.missing[0]?.id);
const needConnectionAgents = computed(() =>
  needConnections.value.map((a) => nameOfAgent(a.userId)).join(", "),
);
function nameOfAgent(userId: string): string {
  return props.room.getMember(userId)?.name ?? userId;
}
/** A direct chat with such an agent: nothing to say until I connect. */
const connectionGate = computed(() => {
  track();
  if (providerGate.value || !direct.value || !needConnections.value.length) return false;
  const waiting = new Set(needConnections.value.map((a) => a.userId));
  return props.room
    .getMembers()
    .filter((m) => m.userId !== c.getUserId() && ["join", "invite"].includes(m.membership ?? ""))
    .every((m) => waiting.has(m.userId));
});
const connectionHintKey = computed(() => `fcs.connectionHintDismissed.${props.room.roomId}`);
const connectionHintDismissed = ref(false);
watch(connectionHintKey, (key) => (connectionHintDismissed.value = localStorage.getItem(key) === "1"), {
  immediate: true,
});
function dismissConnectionHint(): void {
  localStorage.setItem(connectionHintKey.value, "1");
  connectionHintDismissed.value = true;
}

const hintKey = computed(() => `fcs.aiHintDismissed.${props.room.roomId}`);
const hintDismissed = ref(false);
watch(hintKey, (key) => (hintDismissed.value = localStorage.getItem(key) === "1"), { immediate: true });
function dismissHint(): void {
  localStorage.setItem(hintKey.value, "1");
  hintDismissed.value = true;
}

const mayInvite = computed(() => {
  track();
  return canInvite(props.room);
});
const servers = computed(() => {
  track();
  return [...new Set(props.room.getJoinedMembers().map((m) => serverOf(m.userId)))].sort();
});
const typingNames = computed(() => {
  track();
  return props.room
    .getMembers()
    .filter((m) => m.typing && m.userId !== c.getUserId())
    .map((m) => ({ name: m.name, agent: isAgent(m.userId) }));
});
const typingText = computed(() => {
  const t = typingNames.value;
  if (!t.length) return "";
  if (t.length === 1) return t[0].agent ? `${t[0].name} is thinking…` : `${t[0].name} is typing…`;
  return `${t.map((x) => x.name).join(", ")} are typing…`;
});

// --- scrolling and history -----------------------------------------------------------
let stickToBottom = true;

function onScroll(): void {
  const el = scroller.value;
  if (!el) return;
  stickToBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
  if (el.scrollTop < 60) void loadOlder();
}

function scrollToBottom(): void {
  const el = scroller.value;
  if (el) el.scrollTop = el.scrollHeight;
}

async function loadOlder(): Promise<void> {
  if (loadingOlder.value || atStart.value) return;
  const timeline = props.room.getLiveTimeline();
  if (!timeline.getPaginationToken(Direction.Backward)) {
    // Before the join completes there is no token yet; don't give up for good.
    if (props.room.getMyMembership() === "join") atStart.value = true;
    return;
  }
  loadingOlder.value = true;
  const el = scroller.value;
  const fromBottom = el ? el.scrollHeight - el.scrollTop : 0;
  try {
    // On a room from another server this asks that server for older history (/backfill).
    await c.scrollback(props.room, 30);
    atStart.value = !props.room.getLiveTimeline().getPaginationToken(Direction.Backward);
    await nextTick();
    if (el) el.scrollTop = el.scrollHeight - fromBottom;
  } catch (e) {
    notify(`Couldn't load older messages: ${errorText(e)}`, true);
  } finally {
    loadingOlder.value = false;
  }
}

watch(
  () => built.value.main.length,
  async () => {
    if (stickToBottom) {
      await nextTick();
      scrollToBottom();
    }
    markRead();
    void fillScreen();
  },
);

// Thread replies don't grow the main timeline but still need a receipt.
watch(
  () => {
    track();
    return props.room.getLiveTimeline().getEvents().at(-1)?.getId();
  },
  () => markRead(),
);

// --- read receipts -------------------------------------------------------------------
let lastReceipt = "";
function markRead(): void {
  if (document.visibilityState !== "visible") return;
  const events = props.room.getLiveTimeline().getEvents();
  const last = [...events].reverse().find((e) => e.getId()?.startsWith("$") && e.getSender() !== c.getUserId());
  const id = last?.getId();
  if (!last || !id || id === lastReceipt || props.room.getEventReadUpTo(c.getUserId()!) === id) return;
  lastReceipt = id;
  c.sendReadReceipt(last).catch(() => {});
}

onMounted(async () => {
  await nextTick();
  scrollToBottom();
  markRead();
  document.addEventListener("visibilitychange", markRead);
  void fillScreen();
});

// A fresh room may not fill the screen yet: pull in some history.
async function fillScreen(): Promise<void> {
  await nextTick();
  const el = scroller.value;
  if (el && el.scrollHeight <= el.clientHeight) await loadOlder();
}

// Joining (e.g. accepting an invite to a room on another server) brings a timeline
// and a pagination token with it: start looking for older history again.
watch(
  () => {
    track();
    return props.room.getMyMembership();
  },
  () => {
    atStart.value = false;
    void fillScreen();
  },
);
onUnmounted(() => document.removeEventListener("visibilitychange", markRead));
</script>

<template>
  <section class="room">
    <header class="room-header">
      <button
        class="icon nav-toggle"
        aria-label="Open room list"
        aria-controls="room-list"
        :aria-expanded="navOpen"
        @click="toggleNav"
      >
        <span aria-hidden="true">☰</span>
      </button>
      <span class="kind" aria-hidden="true">{{ direct ? "@" : "#" }}</span>
      <h2>{{ room.name }}</h2>
      <span v-if="servers.length > 1" class="badge" :title="servers.join(', ')">⇄ {{ servers.length }} servers</span>
      <template v-if="topic">
        <span class="divider" aria-hidden="true" />
        <span class="topic" :title="topic">{{ topic }}</span>
      </template>
      <span class="spacer" />
      <button v-if="mayInvite" class="icon tool" title="Invite people" aria-label="Invite people" @click="openRoomDialog('invite', room.roomId)">
        <span class="tool-glyph">👤＋</span>
      </button>
      <button
        class="icon tool"
        :class="{ on: panel === 'info' }"
        :title="panel === 'info' ? 'Hide members' : 'Show members'"
        aria-label="Members"
        :aria-pressed="panel === 'info'"
        @click="panel = panel === 'info' ? 'none' : 'info'"
      >
        <span class="tool-glyph">👥</span><span class="tool-count">{{ memberCount }}</span>
      </button>
      <button v-if="!direct" class="icon tool" title="Room settings" aria-label="Room settings" @click="openRoomDialog('settings', room.roomId)">
        <span class="tool-glyph">⚙</span>
      </button>
    </header>

    <div ref="scroller" class="timeline" @scroll.passive="onScroll">
      <div class="history-edge small muted">
        <span v-if="loadingOlder">Loading older messages…</span>
        <span v-else-if="atStart">This is the start of the room.</span>
        <button v-else class="link" @click="loadOlder">Load older messages</button>
      </div>
      <template v-for="row in rows" :key="row.id">
        <div v-if="row.kind === 'date'" class="date"><span>{{ row.label }}</span></div>
        <div v-else-if="row.kind === 'state'" class="state small muted">{{ row.text }}</div>
        <MessageView v-else :room="room" :item="row" :by-id="built.byId" :continuation="row.continuation" />
      </template>
    </div>

    <div class="typing small muted">{{ typingText }}</div>
    <div v-if="providerGate" class="provider-gate" role="status">
      <p>
        <b>{{ needProviderNames }}</b> runs on your own AI provider, so it answers with your account and model.
        Set one up to chat with it.
      </p>
      <button class="primary" @click="openAiSettings">Set up AI provider</button>
    </div>
    <div v-else-if="connectionGate" class="provider-gate connection-gate" role="status">
      <p>
        <b>{{ needConnectionAgents }}</b> works with {{ connectionNames }} as you, with your access. Connect your
        account to chat with it.
      </p>
      <button class="primary" @click="openConnections(firstMissing)">Connect {{ connectionNames }}</button>
    </div>
    <template v-else>
      <div v-if="needProvider.length && !hintDismissed" class="provider-hint small" role="status">
        <span>
          <b>{{ needProviderNames }}</b> {{ needProvider.length === 1 ? "runs" : "run" }} on your own AI provider and won't
          answer you until you set one up.
        </span>
        <button class="link" @click="openAiSettings">Set up AI provider</button>
        <button class="icon dismiss" title="Dismiss" aria-label="Dismiss" @click="dismissHint">✕</button>
      </div>
      <div v-if="needConnections.length && !connectionHintDismissed" class="provider-hint connection-hint small" role="status">
        <span>
          <b>{{ needConnectionAgents }}</b> {{ needConnections.length === 1 ? "works" : "work" }} with
          {{ connectionNames }} as you and won't answer you until you connect it.
        </span>
        <button class="link" @click="openConnections(firstMissing)">Connect {{ connectionNames }}</button>
        <button class="icon dismiss" title="Dismiss" aria-label="Dismiss" @click="dismissConnectionHint">✕</button>
      </div>
      <MessageComposer :room="room" />
    </template>
  </section>
</template>

<style scoped>
.room { display: flex; flex-direction: column; min-width: 0; min-height: 0; background: var(--panel); }
.room-header {
  height: 48px; flex-shrink: 0; display: flex; align-items: center; gap: 0.5rem; padding: 0 0.75rem 0 1rem;
  box-shadow: 0 1px 0 rgba(0, 0, 0, 0.2); z-index: 1; white-space: nowrap; min-width: 0;
}
.kind { font-size: 1.4rem; color: var(--muted); }
h2 { margin: 0; font-size: 1rem; overflow: hidden; text-overflow: ellipsis; flex-shrink: 0; max-width: 40%; }
.divider { width: 1px; height: 24px; background: var(--border-strong); margin: 0 0.35rem; flex-shrink: 0; }
.topic { color: var(--muted); font-size: 0.88rem; overflow: hidden; text-overflow: ellipsis; min-width: 0; }
.tool { display: inline-flex; align-items: center; gap: 0.25rem; padding: 0.35rem 0.45rem; font-size: 1rem; }
.tool-count { font-size: 0.78rem; font-weight: 600; }
.timeline { flex: 1; overflow-y: auto; padding-bottom: 0.5rem; }
.history-edge { text-align: center; padding: 0.75rem; }
.nav-toggle { display: none; }
.date { display: flex; align-items: center; margin: 1rem 1rem 0.5rem; color: var(--muted); font-size: 0.75rem; font-weight: 600; }
.date::before, .date::after { content: ""; flex: 1; border-top: 1px solid var(--border); }
.date span { padding: 0 0.6rem; }
.state { padding: 0.15rem 1rem 0.15rem 4.5rem; }
.typing { height: 1.4rem; padding: 0.1rem 1rem 0; font-weight: 500; }
.provider-gate {
  margin: 0 1rem 1.25rem; padding: 0.9rem 1rem; border-radius: 8px; background: var(--agent-soft);
  display: flex; align-items: center; gap: 1rem; flex-wrap: wrap;
}
.provider-gate p { margin: 0; flex: 1; min-width: 14rem; }
.provider-hint {
  margin: 0 1rem 0.4rem; padding: 0.35rem 0.6rem; border-radius: 6px; background: var(--agent-soft);
  display: flex; align-items: center; gap: 0.6rem;
}
.provider-hint span { flex: 1; }
.provider-hint .dismiss { padding: 0 0.3rem; font-size: 0.8rem; }

/* Phones: the room list opens from a button here, and the header keeps only
   what is needed to read the room and act on it. */
@media (max-width: 48rem) {
  .room-header { height: 48px; padding: 0 0.35rem; gap: 0.2rem; }
  .nav-toggle { display: inline-flex; font-size: 1.15rem; padding: 0.4rem 0.5rem; }
  .kind { font-size: 1.15rem; }
  h2 { max-width: none; flex: 1 1 auto; min-width: 0; }
  .divider, .topic { display: none; }
  .tool { padding: 0.4rem 0.4rem; }
  .tool-count { display: none; }
  .state { padding-left: 3.4rem; padding-right: 0.75rem; }
  .date { margin: 0.9rem 0.75rem 0.4rem; }
  .provider-gate { margin: 0 0.75rem 0.75rem; padding: 0.75rem; gap: 0.6rem; }
  .provider-gate p { min-width: 0; }
  .provider-hint { margin: 0 0.6rem 0.4rem; flex-wrap: wrap; }
  .provider-hint span { flex: 1 1 100%; }
}
</style>
