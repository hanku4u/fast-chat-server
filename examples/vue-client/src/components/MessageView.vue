<script setup lang="ts">
import { EventType, RelationType, type Room } from "matrix-js-sdk";
import { computed, inject, ref, watchEffect } from "vue";
import ApprovalCard from "./ApprovalCard.vue";
import UserAvatar from "./UserAvatar.vue";
import { sanitizeHtml } from "../lib/html";
import { formatSize, mediaUrl } from "../lib/media";
import { errorText, me, track } from "../lib/session";
import {
  connectedServices,
  isAgent,
  notify,
  openAiSettings,
  openConnections,
  openThread,
  powerLevel,
  providerConfigured,
  serviceNames,
} from "../lib/store";
import { type MessageItem, nameOf } from "../lib/timeline";
import { COMPOSER, type ComposerTarget } from "./composer";

const props = defineProps<{
  room: Room;
  item: MessageItem;
  byId: Map<string, MessageItem>;
  continuation?: boolean;
  inThread?: boolean;
}>();

const c = me();
const target = inject<ComposerTarget>(COMPOSER)!;
const QUICK = ["👍", "❤️", "😄", "🎉", "👀", "✅"];
const showPicker = ref(false);

const senderName = computed(() => {
  track();
  return nameOf(props.room, props.item.sender);
});
const senderAvatar = computed(() => {
  track();
  return props.room.getMember(props.item.sender)?.getMxcAvatarUrl() ?? null;
});
const mine = computed(() => props.item.sender === c.getUserId());
const fromAgent = computed(() => !!props.item.agent || isAgent(props.item.sender));
const time = computed(() => new Date(props.item.ts).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }));
const canRedact = computed(
  () =>
    !props.item.redacted &&
    (mine.value || powerLevel(props.room, c.getUserId()!) >= (props.room.currentState.getStateEvents(EventType.RoomPowerLevels, "")?.getContent().redact ?? 50)),
);
const canEdit = computed(() => mine.value && !props.item.redacted && !props.item.media && props.item.msgtype === "m.text");
const replyParent = computed(() => (props.item.replyTo ? props.byId.get(props.item.replyTo) : undefined));
/** For an agent's "connect first" notice to me: the services I still haven't connected. */
const connectAsked = computed(() => {
  const agent = props.item.agent;
  if (agent?.status !== "needs_connection" || agent.user !== c.getUserId() || agent.reason === "remote") return [];
  const services = agent.services ?? [];
  // A refused or unreadable token: what this client knows may be out of date, so always offer it.
  return agent.reason === "missing" ? services.filter((s) => !connectedServices.value.has(s)) : services;
});
const isImage = computed(() => props.item.media && (props.item.msgtype === "m.image" || props.item.media.mimetype?.startsWith("image/")));

const mediaSrc = ref<string | null>(null);
const mediaError = ref("");
watchEffect(async () => {
  mediaSrc.value = null;
  mediaError.value = "";
  if (props.item.media && isImage.value) {
    try {
      mediaSrc.value = await mediaUrl(props.item.media.mxc);
    } catch (e) {
      mediaError.value = errorText(e);
    }
  }
});

async function download(): Promise<void> {
  if (!props.item.media) return;
  try {
    const url = await mediaUrl(props.item.media.mxc);
    const a = document.createElement("a");
    a.href = url;
    a.download = props.item.media.name;
    a.click();
  } catch (e) {
    notify(`Download failed: ${errorText(e)}`, true);
  }
}

// Formatted text (headings, lists, tables, code), sanitized: it comes from the network.
const richHtml = computed(() => (props.item.html && !props.item.media ? sanitizeHtml(props.item.html) : ""));

// Plain text with links and mentions (rendered as text nodes: no HTML from the network).
const segments = computed(() => {
  const parts: { text: string; kind: "text" | "link" | "mention" }[] = [];
  const re = /(https?:\/\/[^\s<]+)|(@[a-z0-9._=\-/]+:[a-z0-9.\-]+(?::\d+)?)/gi;
  let last = 0;
  for (const m of props.item.body.matchAll(re)) {
    if (m.index! > last) parts.push({ text: props.item.body.slice(last, m.index), kind: "text" });
    parts.push({ text: m[0], kind: m[1] ? "link" : "mention" });
    last = m.index! + m[0].length;
  }
  if (last < props.item.body.length) parts.push({ text: props.item.body.slice(last), kind: "text" });
  return parts;
});

async function toggleReaction(key: string): Promise<void> {
  showPicker.value = false;
  const existing = props.item.reactions.find((r) => r.key === key && r.mine);
  try {
    if (existing?.mine) {
      await c.redactEvent(props.room.roomId, existing.mine);
    } else {
      await c.sendEvent(props.room.roomId, EventType.Reaction, {
        "m.relates_to": { rel_type: RelationType.Annotation, event_id: props.item.id, key },
      });
    }
  } catch (e) {
    notify(errorText(e), true);
  }
}

async function remove(): Promise<void> {
  if (!confirm("Delete this message for everyone?")) return;
  try {
    await c.redactEvent(props.room.roomId, props.item.id);
  } catch (e) {
    notify(`Couldn't delete: ${errorText(e)}`, true);
  }
}

function retry(): void {
  c.resendEvent(props.item.event, props.room).catch((e) => notify(errorText(e), true));
}

function scrollTo(id: string): void {
  document.getElementById(`msg-${id}`)?.scrollIntoView({ behavior: "smooth", block: "center" });
}

function readerName(userId: string): string {
  return nameOf(props.room, userId);
}
</script>

<template>
  <article
    :id="`msg-${item.id}`"
    class="message"
    :class="{ continuation, pending: item.pending, notice: item.msgtype === 'm.notice', agent: fromAgent, mine }"
  >
    <div class="gutter">
      <UserAvatar v-if="!continuation" :name="senderName" :mxc="senderAvatar" :size="40" :agent="fromAgent" />
      <span v-else class="hover-time">{{ time }}</span>
    </div>
    <div class="main">
      <header v-if="!continuation" class="row">
        <span class="sender" :title="item.sender">{{ senderName }}</span>
        <span v-if="fromAgent" class="badge agent" :title="item.agent?.model">agent<template v-if="item.agent?.model"> · {{ item.agent.model }}</template></span>
        <span v-if="item.agent?.status === 'error'" class="badge danger">error</span>
        <span class="time">{{ time }}</span>
      </header>

      <a v-if="replyParent || item.replyTo" href="#" class="quote" @click.prevent="item.replyTo && scrollTo(item.replyTo)">
        <template v-if="replyParent">
          <b>{{ nameOf(room, replyParent.sender) }}</b>
          {{ replyParent.redacted ? "(deleted)" : replyParent.media ? `📎 ${replyParent.media.name}` : replyParent.body.slice(0, 140) }}
        </template>
        <template v-else>In reply to an earlier message</template>
      </a>

      <p v-if="item.redacted" class="body deleted">Message deleted</p>
      <template v-else-if="item.media">
        <div v-if="isImage" class="image">
          <img v-if="mediaSrc" :src="mediaSrc" :alt="item.media.name" @click="download" />
          <p v-else-if="mediaError" class="muted small">🖼 {{ item.media.name }}: {{ mediaError }}</p>
          <div v-else class="placeholder" :style="{ aspectRatio: item.media.width && item.media.height ? `${item.media.width} / ${item.media.height}` : '4 / 3' }" />
        </div>
        <button v-else class="file" @click="download">
          📎 <span>{{ item.media.name }}</span> <span class="muted small">{{ formatSize(item.media.size) }}</span>
        </button>
        <!-- A caption: body differs from the file name (Matrix's convention). -->
        <p v-if="item.body && item.body !== item.media.name" class="body caption">{{ item.body }}</p>
      </template>
      <div v-else-if="richHtml" class="body rich" :class="{ emote: item.msgtype === 'm.emote' }">
        <span v-if="item.msgtype === 'm.emote'">* {{ senderName }} </span>
        <!-- eslint-disable-next-line vue/no-v-html -- sanitized by sanitizeHtml -->
        <div class="md" v-html="richHtml" />
        <span v-if="item.edited" class="edited">(edited)</span>
      </div>
      <p v-else class="body" :class="{ emote: item.msgtype === 'm.emote' }">
        <template v-if="item.msgtype === 'm.emote'">* {{ senderName }} </template>
        <template v-for="(seg, i) in segments" :key="i">
          <a v-if="seg.kind === 'link'" :href="seg.text" target="_blank" rel="noopener noreferrer">{{ seg.text }}</a>
          <span v-else-if="seg.kind === 'mention'" class="mention" :class="{ me: seg.text === c.getUserId() }">{{ nameOf(room, seg.text) }}</span>
          <template v-else>{{ seg.text }}</template>
        </template>
        <span v-if="item.edited" class="edited">(edited)</span>
      </p>

      <ApprovalCard v-if="item.approval" :room="room" :item="item" />
      <div v-if="item.agent?.status === 'needs_provider' && item.agent.user === c.getUserId() && !providerConfigured" class="provider-cta">
        <button class="primary" @click="openAiSettings">Set up AI provider</button>
      </div>
      <div v-if="connectAsked.length" class="provider-cta">
        <button class="primary" @click="openConnections(connectAsked[0])">
          {{ item.agent?.reason === "missing" ? "Connect" : "Reconnect" }} {{ connectAsked.map((s) => serviceNames[s] ?? s).join(" and ") }}
        </button>
      </div>

      <div v-if="item.failed" class="failed small">
        Not sent. <button class="link" @click="retry">Retry</button>
        <button class="link" @click="c.cancelPendingEvent(item.event)">Discard</button>
      </div>

      <div v-if="item.reactions.length" class="reactions">
        <button
          v-for="r in item.reactions"
          :key="r.key"
          class="reaction"
          :class="{ mine: r.mine }"
          :title="r.senders.map(readerName).join(', ')"
          @click="toggleReaction(r.key)"
        >
          {{ r.key }} <span>{{ r.senders.length }}</span>
        </button>
      </div>

      <button v-if="item.thread && !inThread" class="thread-summary" @click="openThread(item.id)">
        💬 {{ item.thread.count }} {{ item.thread.count === 1 ? "reply" : "replies" }}
        <span class="muted small">· last from {{ nameOf(room, item.thread.lastSender) }}</span>
      </button>

      <div v-if="item.readBy.length" class="readers" :title="`Seen by ${item.readBy.map(readerName).join(', ')}`">
        <UserAvatar v-for="u in item.readBy.slice(0, 5)" :key="u" :name="readerName(u)" :mxc="room.getMember(u)?.getMxcAvatarUrl()" :size="16" />
        <span v-if="item.readBy.length > 5" class="small muted">+{{ item.readBy.length - 5 }}</span>
      </div>
    </div>

    <div v-if="!item.redacted && !item.pending" class="toolbar">
      <div class="picker-wrap">
        <button class="icon" title="React" @click="showPicker = !showPicker">☺</button>
        <div v-if="showPicker" class="picker">
          <button v-for="e in QUICK" :key="e" class="icon" @click="toggleReaction(e)">{{ e }}</button>
        </div>
      </div>
      <button class="icon" title="Reply" @click="target.reply(item)">↩</button>
      <button v-if="!inThread" class="icon" title="Reply in thread" @click="openThread(item.id)">🧵</button>
      <button v-if="canEdit" class="icon" title="Edit" @click="target.edit(item)">✎</button>
      <button v-if="canRedact" class="icon" title="Delete" @click="remove">🗑</button>
    </div>
  </article>
</template>

<style scoped>
.message { position: relative; display: flex; gap: 1rem; padding: 0.2rem 1rem 0.2rem 1rem; margin-top: 1rem; }
.message:hover { background: var(--hover); }
.message.continuation { margin-top: 0; padding-top: 0.05rem; padding-bottom: 0.05rem; }
.message.pending { opacity: 0.55; }
.gutter { width: 40px; flex-shrink: 0; display: flex; justify-content: center; }
.hover-time { visibility: hidden; font-size: 0.68rem; color: var(--muted); padding-top: 0.25rem; white-space: nowrap; }
.message:hover .hover-time { visibility: visible; }
.main { flex: 1; min-width: 0; }
.sender { font-weight: 600; color: var(--strong); }
.agent .sender { color: var(--agent); }
.time { color: var(--muted); font-size: 0.75rem; }
.body { margin: 0.1rem 0 0; white-space: pre-wrap; word-wrap: break-word; line-height: 1.375; }
.notice .body { color: var(--muted); }
.agent.notice .body { background: var(--agent-soft); color: var(--text); border-radius: 6px; padding: 0.4rem 0.6rem; display: inline-block; }
.emote { font-style: italic; }
.deleted { color: var(--muted); font-style: italic; }
.edited { color: var(--muted); font-size: 0.7rem; margin-left: 0.3rem; }
.mention { background: var(--accent-soft); color: var(--accent-text); border-radius: 3px; padding: 0 0.2rem; font-weight: 500; }
.mention.me { background: var(--warn-soft); color: var(--warn); }
/* Formatted text (sanitized HTML: styled with :deep, since it isn't in this template). */
.rich { white-space: normal; }
.md :deep(> :first-child) { margin-top: 0; }
.md :deep(> :last-child) { margin-bottom: 0; }
.md :deep(p) { margin: 0 0 0.5rem; }
.md :deep(h1), .md :deep(h2), .md :deep(h3), .md :deep(h4), .md :deep(h5), .md :deep(h6) {
  margin: 0.75rem 0 0.35rem; line-height: 1.25;
}
.md :deep(h1) { font-size: 1.3rem; }
.md :deep(h2) { font-size: 1.15rem; }
.md :deep(h3) { font-size: 1.02rem; }
.md :deep(h4), .md :deep(h5), .md :deep(h6) { font-size: 0.95rem; }
.md :deep(ul), .md :deep(ol) { margin: 0.25rem 0 0.5rem; padding-left: 1.4rem; }
.md :deep(li) { margin: 0.1rem 0; }
.md :deep(blockquote) { margin: 0.35rem 0; padding: 0.1rem 0 0.1rem 0.75rem; border-left: 3px solid var(--border-strong); color: var(--muted); }
.md :deep(code) { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.85em; background: var(--panel-alt); border-radius: 4px; padding: 0.1rem 0.3rem; }
.md :deep(pre) {
  background: var(--panel-alt); border: 1px solid var(--border); border-radius: 6px; padding: 0.6rem 0.75rem;
  overflow-x: auto; margin: 0.35rem 0 0.5rem; max-width: 100%;
}
.md :deep(pre code) { background: none; padding: 0; font-size: 0.85rem; white-space: pre; }
.md :deep(table) { border-collapse: collapse; margin: 0.35rem 0 0.5rem; display: block; overflow-x: auto; max-width: 100%; }
.md :deep(th), .md :deep(td) { border: 1px solid var(--border-strong); padding: 0.3rem 0.6rem; text-align: left; }
.md :deep(th) { background: var(--panel-alt); font-weight: 600; }
.md :deep(hr) { border: none; border-top: 1px solid var(--border); margin: 0.6rem 0; }
.md :deep(a.mention) { background: var(--accent-soft); color: var(--accent-text); border-radius: 3px; padding: 0 0.2rem; font-weight: 500; text-decoration: none; }
.quote { display: block; border-left: 3px solid var(--quote-bar); padding: 0.1rem 0.5rem; margin: 0.15rem 0; color: var(--muted); text-decoration: none; font-size: 0.88em; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 36rem; }
.image img { max-width: min(24rem, 100%); max-height: 20rem; border-radius: 8px; margin-top: 0.25rem; cursor: zoom-in; display: block; }
.placeholder { width: min(16rem, 100%); background: var(--placeholder); border-radius: 8px; margin-top: 0.25rem; }
.file { margin-top: 0.25rem; display: inline-flex; gap: 0.4rem; align-items: center; background: var(--panel-alt); border: 1px solid var(--border); border-radius: 6px; padding: 0.5rem 0.7rem; }
.reactions { display: flex; flex-wrap: wrap; gap: 0.25rem; margin-top: 0.3rem; }
.reaction { padding: 0.1rem 0.45rem; border-radius: 8px; font-size: 0.85rem; background: var(--panel-alt); border: 1px solid transparent; }
.reaction:hover:not(:disabled) { border-color: var(--border-strong); background: var(--panel-alt); }
.reaction.mine { background: var(--accent-soft); border-color: var(--accent); }
.reaction span { font-size: 0.75rem; color: var(--muted); font-weight: 600; }
.reaction.mine span { color: var(--accent-text); }
.thread-summary { margin-top: 0.3rem; font-size: 0.85rem; background: var(--panel-alt); color: var(--accent-text); }
.readers { display: flex; justify-content: flex-end; gap: 2px; align-items: center; margin-top: 0.1rem; }
.failed { color: var(--danger); }
.provider-cta { margin-top: 0.4rem; }
.toolbar { position: absolute; right: 1rem; top: -1rem; display: none; background: var(--panel); border: 1px solid var(--border); border-radius: 6px; padding: 0.1rem; box-shadow: var(--shadow); z-index: 2; }
.message:hover .toolbar, .toolbar:focus-within { display: flex; }
.picker-wrap { position: relative; }
.picker { position: absolute; right: 0; top: 1.9rem; display: flex; background: var(--elevated); border: 1px solid var(--border); border-radius: 6px; padding: 0.15rem; z-index: 5; box-shadow: var(--shadow); }
</style>
