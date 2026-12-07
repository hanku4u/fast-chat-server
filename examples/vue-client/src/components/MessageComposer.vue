<script setup lang="ts">
import { EventType, MsgType, type Room } from "matrix-js-sdk";
import { computed, inject, onUnmounted, ref, watch } from "vue";
import { uploadMessageContent } from "../lib/media";
import { errorText, me, track } from "../lib/session";
import { isAgent, isDirect, notify } from "../lib/store";
import { nameOf } from "../lib/timeline";
import { COMPOSER, type ComposerTarget } from "./composer";

const props = defineProps<{ room: Room; threadRoot?: string; latestInThread?: string; placeholder?: string }>();
const c = me();
const target = inject<ComposerTarget>(COMPOSER)!;
const text = ref("");
const input = ref<HTMLTextAreaElement | null>(null);
const fileInput = ref<HTMLInputElement | null>(null);
const uploading = ref(false);
const mentioned = new Map<string, string>(); // display name -> user ID
const suggestIndex = ref(0);

target.focus = () => setTimeout(() => input.value?.focus());
// Editing starts with the message's current text.
watch(
  () => target.editing,
  (item) => {
    if (item) text.value = item.body;
  },
);

// --- @mention completion (agents answer to mentions) -------------------------------
const mentionQuery = computed(() => {
  const m = /(^|\s)@([^\s@]*)$/.exec(text.value);
  return m ? m[2].toLowerCase() : null;
});
const suggestions = computed(() => {
  track();
  const q = mentionQuery.value;
  if (q === null) return [];
  return props.room
    .getJoinedMembers()
    .filter((m) => m.userId !== c.getUserId())
    .filter((m) => m.name.toLowerCase().includes(q) || m.userId.toLowerCase().includes(q))
    .slice(0, 6);
});

function complete(userId: string): void {
  const name = nameOf(props.room, userId);
  mentioned.set(name, userId);
  text.value = text.value.replace(/@([^\s@]*)$/, `${name} `);
  suggestIndex.value = 0;
  input.value?.focus();
}

// --- typing notifications ----------------------------------------------------------
let typing = false;
let typingTimer: number | undefined;
function setTyping(on: boolean): void {
  window.clearTimeout(typingTimer);
  if (on) typingTimer = window.setTimeout(() => setTyping(false), 5000);
  if (on === typing) return;
  typing = on;
  c.sendTyping(props.room.roomId, on, 30000).catch(() => {});
}
onUnmounted(() => setTyping(false));

function onInput(): void {
  setTyping(text.value.length > 0);
}

function relationFor(): Record<string, unknown> | undefined {
  if (props.threadRoot) {
    return {
      rel_type: "m.thread",
      event_id: props.threadRoot,
      is_falling_back: !target.replyTo,
      "m.in_reply_to": { event_id: target.replyTo?.id ?? props.latestInThread ?? props.threadRoot },
    };
  }
  if (target.replyTo) return { "m.in_reply_to": { event_id: target.replyTo.id } };
  return undefined;
}

async function send(): Promise<void> {
  const body = text.value.trim();
  if (!body) return;
  const userIds = [...mentioned].filter(([name]) => body.includes(name)).map(([, id]) => id);
  if (target.replyTo && !userIds.includes(target.replyTo.sender) && target.replyTo.sender !== c.getUserId()) {
    userIds.push(target.replyTo.sender);
  }
  let content: Record<string, unknown>;
  if (target.editing) {
    content = {
      msgtype: MsgType.Text,
      body: `* ${body}`,
      "m.new_content": { msgtype: MsgType.Text, body, "m.mentions": { user_ids: userIds } },
      "m.relates_to": { rel_type: "m.replace", event_id: target.editing.id },
      "m.mentions": { user_ids: userIds },
    };
  } else {
    const emote = body.startsWith("/me ");
    content = {
      msgtype: emote ? MsgType.Emote : MsgType.Text,
      body: emote ? body.slice(4) : body,
      "m.mentions": { user_ids: userIds },
    };
    const rel = relationFor();
    if (rel) content["m.relates_to"] = rel;
  }
  text.value = "";
  mentioned.clear();
  target.clear();
  setTyping(false);
  try {
    await c.sendEvent(props.room.roomId, EventType.RoomMessage, content as never);
  } catch (e) {
    notify(`Couldn't send: ${errorText(e)}`, true);
  }
}

async function upload(files: FileList | File[] | null): Promise<void> {
  if (!files?.length) return;
  uploading.value = true;
  try {
    for (const file of Array.from(files)) {
      const content = await uploadMessageContent(file);
      const rel = relationFor();
      if (rel) content["m.relates_to"] = rel;
      await c.sendEvent(props.room.roomId, EventType.RoomMessage, content as never);
    }
    target.clear();
  } catch (e) {
    notify(`Upload failed: ${errorText(e)}`, true);
  } finally {
    uploading.value = false;
    if (fileInput.value) fileInput.value.value = "";
  }
}

function onKeydown(e: KeyboardEvent): void {
  if (suggestions.value.length) {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      const n = suggestions.value.length;
      suggestIndex.value = (suggestIndex.value + (e.key === "ArrowDown" ? 1 : n - 1)) % n;
      return;
    }
    if (e.key === "Tab" || e.key === "Enter") {
      e.preventDefault();
      complete(suggestions.value[Math.min(suggestIndex.value, suggestions.value.length - 1)].userId);
      return;
    }
  }
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    void send();
  } else if (e.key === "Escape") {
    target.clear();
  } else if (e.key === "ArrowUp" && !text.value) {
    // Edit my last message, like most chat apps (not one that is still sending).
    const events = [...props.room.getLiveTimeline().getEvents(), ...props.room.getPendingEvents()];
    const last = events
      .filter((ev) => ev.getSender() === c.getUserId() && ev.getType() === EventType.RoomMessage && !ev.isRedacted())
      .filter((ev) => (ev.getContent()["m.relates_to"]?.rel_type ?? null) === null)
      .at(-1);
    if (last?.getId()?.startsWith("$") && last.getContent().msgtype === MsgType.Text) {
      e.preventDefault();
      target.edit({ id: last.getId()!, sender: last.getSender()!, body: String(last.getContent().body ?? "") } as never);
    }
  }
}

function onPaste(e: ClipboardEvent): void {
  const files = e.clipboardData?.files;
  if (files?.length) {
    e.preventDefault();
    void upload(files);
  }
}
</script>

<template>
  <div class="composer" @dragover.prevent @drop.prevent="upload($event.dataTransfer?.files ?? null)">
    <div v-if="target.replyTo || target.editing" class="context row small">
      <span v-if="target.editing">✎ Editing your message</span>
      <span v-else>↩ Replying to <b>{{ nameOf(room, target.replyTo!.sender) }}</b>: {{ target.replyTo!.body.slice(0, 80) }}</span>
      <span class="spacer" />
      <button class="icon" aria-label="Cancel" @click="target.clear(); text = ''">✕</button>
    </div>
    <ul v-if="suggestions.length" class="suggestions" role="listbox">
      <li
        v-for="(m, i) in suggestions"
        :key="m.userId"
        :class="{ active: i === suggestIndex }"
        role="option"
        @mousedown.prevent="complete(m.userId)"
      >
        <b>{{ m.name }}</b> <span class="muted small">{{ m.userId }}</span>
        <span v-if="isAgent(m.userId)" class="badge agent">agent</span>
      </li>
    </ul>
    <div class="row inputs">
      <button class="icon attach" title="Attach a file" aria-label="Attach a file" :disabled="uploading" @click="fileInput?.click()">＋</button>
      <input ref="fileInput" type="file" multiple hidden @change="upload(($event.target as HTMLInputElement).files)" />
      <textarea
        ref="input"
        v-model="text"
        rows="1"
        :placeholder="uploading ? 'Uploading…' : (placeholder ?? `Message ${isDirect(room) ? '@' : '#'}${room.name}`)"
        :title="'Enter to send, Shift+Enter for a new line, @ to mention'"
        @input="onInput"
        @keydown="onKeydown"
        @paste="onPaste"
        @blur="setTyping(false)"
      />
      <button class="send" :class="{ ready: text.trim() }" :disabled="!text.trim()" :aria-label="target.editing ? 'Save' : 'Send'" @click="send">
        {{ target.editing ? "Save" : "➤" }}
      </button>
    </div>
  </div>
</template>

<style scoped>
.composer { position: relative; padding: 0 1rem 1.25rem; background: var(--panel); }
.context { background: var(--panel-alt); color: var(--muted); border-radius: 8px 8px 0 0; padding: 0.35rem 0.75rem; overflow: hidden; white-space: nowrap; }
.context b { color: var(--text); }
.inputs { align-items: flex-end; gap: 0.25rem; background: var(--input-bg); border-radius: 8px; padding: 0.3rem 0.4rem; }
.context + .inputs, .suggestions + .inputs { border-top-left-radius: 0; border-top-right-radius: 0; }
textarea { flex: 1; resize: none; min-height: 2.2rem; max-height: 12rem; field-sizing: content; background: none; border: none; padding: 0.45rem 0.3rem; line-height: 1.375; }
textarea:focus { border: none; }
.attach { font-size: 1.15rem; width: 2rem; height: 2rem; border-radius: 50%; }
.send { background: none; color: var(--muted); padding: 0.35rem 0.6rem; font-size: 1rem; }
.send.ready { color: var(--accent); }
.send:hover:not(:disabled) { background: var(--hover); }
.suggestions { position: absolute; bottom: calc(100% - 0.5rem); left: 1rem; right: 1rem; list-style: none; margin: 0; padding: 0.4rem; background: var(--elevated); border: 1px solid var(--border); border-radius: 8px; box-shadow: var(--shadow); z-index: 3; }
.suggestions li { padding: 0.4rem 0.5rem; border-radius: 4px; cursor: pointer; }
.suggestions li.active, .suggestions li:hover { background: var(--hover); }

/* Phones: tighter side padding, finger-sized attach and send, and clear of the
   home indicator. 16px text (style.css) stops iOS zooming on focus. */
@media (max-width: 48rem) {
  .composer { padding: 0 0.6rem max(0.75rem, env(safe-area-inset-bottom)); }
  .inputs { border-radius: 10px; }
  .attach { width: 2.5rem; height: 2.5rem; }
  .send { min-width: 2.5rem; min-height: 2.5rem; }
  .suggestions { left: 0.6rem; right: 0.6rem; bottom: calc(100% - 0.25rem); }
}
</style>
