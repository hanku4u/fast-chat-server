<script setup lang="ts">
import { Direction, EventType, type Room } from "matrix-js-sdk";
import { computed, nextTick, onMounted, onUnmounted, provide, ref, watch } from "vue";
import MessageComposer from "./MessageComposer.vue";
import MessageView from "./MessageView.vue";
import { COMPOSER, createComposerTarget } from "./composer";
import { errorText, me, serverOf, track } from "../lib/session";
import { isAgent, notify, panel } from "../lib/store";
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
    <header class="room-header row">
      <div class="titles">
        <h2>{{ room.name }}</h2>
        <div class="small muted sub">
          <span>{{ memberCount }} {{ memberCount === 1 ? "member" : "members" }}</span>
          <span v-if="servers.length > 1" class="badge" :title="servers.join(', ')">⇄ {{ servers.length }} servers</span>
          <span v-if="topic" class="topic">· {{ topic }}</span>
        </div>
      </div>
      <span class="spacer" />
      <button class="icon" :class="{ on: panel === 'info' }" title="Room details" @click="panel = panel === 'info' ? 'none' : 'info'">ⓘ Details</button>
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
    <MessageComposer :room="room" />
  </section>
</template>

<style scoped>
.room { display: flex; flex-direction: column; min-width: 0; min-height: 0; background: var(--panel); }
.room-header { padding: 0.7rem 1.25rem; border-bottom: 1px solid var(--border); }
.titles { min-width: 0; }
h2 { margin: 0; font-size: 1.1rem; }
.sub { display: flex; gap: 0.4rem; align-items: center; white-space: nowrap; overflow: hidden; }
.topic { overflow: hidden; text-overflow: ellipsis; }
.icon.on { background: var(--accent-soft); color: var(--accent); }
.timeline { flex: 1; overflow-y: auto; padding-bottom: 0.5rem; }
.history-edge { text-align: center; padding: 0.75rem; }
.date { display: flex; align-items: center; margin: 0.75rem 1.25rem; color: var(--muted); font-size: 0.78rem; font-weight: 600; }
.date::before, .date::after { content: ""; flex: 1; border-top: 1px solid var(--border); }
.date span { padding: 0 0.75rem; }
.state { padding: 0.15rem 1.25rem 0.15rem 4.4rem; }
.typing { height: 1.3rem; padding: 0 1.25rem; }
</style>
