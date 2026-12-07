<script setup lang="ts">
// The artifact panel: a document (Markdown, text or CSV) beside the chat, rendered,
// with its versions and a download. Opened from a document's card in the timeline.
// One person at a time edits the latest version and saves it as the next one.
import type { Room } from "matrix-js-sdk";
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import {
  activeEditors,
  artifactText,
  EDIT_RENEW_MS,
  parseCsv,
  renderMarkdown,
  saveText,
  saveVersion,
  sendEditing,
} from "../lib/artifacts";
import { formatSize } from "../lib/media";
import { errorText, me, track } from "../lib/session";
import { artifactView, artifactWidth, leaveEditing, notify, panel, setArtifactWidth } from "../lib/store";
import { type ArtifactVersion, buildTimeline, nameOf } from "../lib/timeline";

const props = defineProps<{ room: Room }>();
const c = me();

const MAX_ROWS = 2000;

const built = computed(() => {
  track();
  return buildTimeline(props.room, c.getUserId()!);
});
const versions = computed(() => (artifactView.value ? (built.value.artifacts.get(artifactView.value.id) ?? []) : []));
const latest = computed(() => versions.value.at(-1));
/** The version shown: the one picked, or the latest. */
const shown = computed(() => {
  const picked = artifactView.value?.version;
  return (picked !== null && picked !== undefined && versions.value.find((v) => v.version === picked)) || latest.value;
});
const isLatest = computed(() => !!shown.value && shown.value.eventId === latest.value?.eventId);

const text = ref<string | null>(null);
const error = ref("");
const source = ref(false);

watch(
  () => shown.value?.media.mxc,
  async (mxc) => {
    text.value = null;
    error.value = "";
    if (!mxc) return;
    try {
      const value = await artifactText(mxc);
      if (shown.value?.media.mxc === mxc) text.value = value;
    } catch (e) {
      error.value = errorText(e);
    }
  },
  { immediate: true },
);

const html = computed(() => (text.value !== null && shown.value?.kind === "markdown" ? renderMarkdown(text.value) : ""));
const table = computed(() => {
  if (text.value === null || shown.value?.kind !== "csv") return null;
  const rows = parseCsv(text.value);
  return { header: rows[0] ?? [], body: rows.slice(1, MAX_ROWS + 1), more: Math.max(0, rows.length - 1 - MAX_ROWS) };
});

function pick(event: Event): void {
  if (!artifactView.value) return;
  const value = Number((event.target as HTMLSelectElement).value);
  artifactView.value = { id: artifactView.value.id, version: value === latest.value?.version ? null : value };
}

function showLatest(): void {
  if (artifactView.value) artifactView.value = { id: artifactView.value.id, version: null };
}

function download(): void {
  if (text.value === null || !shown.value) return;
  saveText(text.value, shown.value.media.name, shown.value.media.mimetype ?? "text/plain");
}

// --- editing ---------------------------------------------------------------------

const myId = c.getUserId()!;
const now = ref(Date.now());
const editors = computed(() => {
  track();
  return artifactView.value ? activeEditors(props.room, artifactView.value.id, now.value) : [];
});
const others = computed(() => editors.value.filter((e) => e.userId !== myId));
const othersNames = computed(() => others.value.map((e) => nameOf(props.room, e.userId)).join(" and "));

interface EditSession {
  id: string;
  base: ArtifactVersion;
  startedTs: number;
  title: string;
  text: string;
  original: string;
}
const edit = ref<EditSession | null>(null);
const saving = ref(false);
let renewTimer: number | undefined;

const dirty = computed(
  () => !!edit.value && (edit.value.text !== edit.value.original || edit.value.title.trim() !== edit.value.base.title),
);
/** Someone else started editing before me (we both clicked Edit at about the same time). */
const firstOther = computed(() => {
  const session = edit.value;
  return session ? others.value.find((e) => e.startedTs <= session.startedTs) : undefined;
});
/** A version saved since I started editing: saving replaces it. */
const changed = computed(() => {
  const session = edit.value;
  return session && latest.value && latest.value.eventId !== session.base.eventId ? latest.value : undefined;
});
const kindHint = computed(
  () =>
    ({
      markdown: "Markdown",
      text: "Plain text",
      csv: "CSV: one row per line, commas between fields, the first row is the header",
    })[edit.value?.base.kind ?? "text"],
);

async function startEdit(): Promise<void> {
  const version = shown.value;
  if (!version || text.value === null || !isLatest.value || others.value.length) return;
  const startedTs = Date.now();
  edit.value = { id: version.id, base: version, startedTs, title: version.title, text: text.value, original: text.value };
  source.value = false;
  leaveEditing.value = confirmLeave;
  renewTimer = window.setInterval(() => {
    const session = edit.value;
    if (session) sendEditing(props.room.roomId, session.id, true, session.startedTs).catch(() => {});
  }, EDIT_RENEW_MS);
  try {
    await sendEditing(props.room.roomId, version.id, true, startedTs);
  } catch (e) {
    notify(errorText(e), true);
  }
}

function endEdit(): void {
  const session = edit.value;
  edit.value = null;
  window.clearInterval(renewTimer);
  if (leaveEditing.value === confirmLeave) leaveEditing.value = null;
  if (session) sendEditing(props.room.roomId, session.id, false, session.startedTs).catch(() => {});
}

/** Stop editing, after asking when there are unsaved changes. False: keep editing. */
function confirmLeave(): boolean {
  if (dirty.value && !window.confirm("Discard your changes to this document?")) return false;
  endEdit();
  return true;
}

async function save(): Promise<void> {
  const session = edit.value;
  if (!session || !latest.value || saving.value) return;
  const title = session.title.trim();
  if (!title) {
    notify("A document needs a title.", true);
    return;
  }
  saving.value = true;
  try {
    const version = await saveVersion(props.room, latest.value, title, session.text);
    endEdit();
    if (artifactView.value) artifactView.value = { id: artifactView.value.id, version: null };
    notify(`Saved version ${version}.`);
  } catch (e) {
    notify(errorText(e), true);
  } finally {
    saving.value = false;
  }
}

function close(): void {
  if (edit.value && !confirmLeave()) return;
  panel.value = "none";
}

function onUnload(event: BeforeUnloadEvent): void {
  if (dirty.value) event.preventDefault();
}
let clock: number | undefined;
onMounted(() => {
  clock = window.setInterval(() => (now.value = Date.now()), 15_000);
  window.addEventListener("beforeunload", onUnload);
});
onBeforeUnmount(() => {
  window.clearInterval(clock);
  window.removeEventListener("beforeunload", onUnload);
  endEdit();
});

// --- resizing: drag the left edge (or arrow keys on it; double-click resets) ---

const MIN_WIDTH = 320;
/** Room left for the conversation: the rail, the room list and 20rem. */
const maxWidth = (): number => Math.max(MIN_WIDTH, window.innerWidth - 72 - 240 - 320);
const clampWidth = (w: number): number => Math.min(maxWidth(), Math.max(MIN_WIDTH, w));
const panelEl = ref<HTMLElement | null>(null);
const resizing = ref(false);

function startResize(event: PointerEvent): void {
  event.preventDefault();
  const handle = event.currentTarget as HTMLElement;
  handle.setPointerCapture(event.pointerId);
  resizing.value = true;
  const startX = event.clientX;
  const startWidth = panelEl.value?.getBoundingClientRect().width ?? MIN_WIDTH;
  const move = (e: PointerEvent): void => setArtifactWidth(clampWidth(startWidth + startX - e.clientX));
  const up = (): void => {
    resizing.value = false;
    handle.removeEventListener("pointermove", move);
    handle.removeEventListener("pointerup", up);
    handle.removeEventListener("pointercancel", up);
  };
  handle.addEventListener("pointermove", move);
  handle.addEventListener("pointerup", up);
  handle.addEventListener("pointercancel", up);
}

function resizeBy(delta: number): void {
  const current = artifactWidth.value ?? panelEl.value?.getBoundingClientRect().width ?? MIN_WIDTH;
  setArtifactWidth(clampWidth(current + delta));
}

function when(ts: number): string {
  return new Date(ts).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}
</script>

<template>
  <aside ref="panelEl" class="panel artifact-panel" :class="{ resizing }" aria-label="Document">
    <div
      class="resize-handle"
      role="separator"
      aria-orientation="vertical"
      aria-label="Resize document panel"
      :aria-valuenow="artifactWidth ?? undefined"
      tabindex="0"
      title="Drag to resize · double-click to reset"
      @pointerdown="startResize"
      @dblclick="setArtifactWidth(null)"
      @keydown.left.prevent="resizeBy(32)"
      @keydown.right.prevent="resizeBy(-32)"
    />
    <header class="row">
      <span class="kind" aria-hidden="true">{{ shown?.kind === "csv" ? "▦" : "📄" }}</span>
      <h3 :title="shown?.title">{{ shown?.title ?? "Document" }}</h3>
      <span class="spacer" />
      <template v-if="edit">
        <button class="small" :disabled="saving" @click="confirmLeave">Cancel</button>
        <button class="small primary" :disabled="saving" @click="save">
          {{ saving ? "Saving…" : changed || firstOther ? "Save anyway" : "Save" }}
        </button>
      </template>
      <template v-else>
        <button
          v-if="shown?.kind === 'markdown'"
          class="small"
          :aria-pressed="source"
          @click="source = !source"
        >{{ source ? "Preview" : "Source" }}</button>
        <button
          class="small"
          :disabled="text === null || !isLatest || others.length > 0"
          :title="others.length ? `${othersNames} ${others.length === 1 ? 'is' : 'are'} editing it` : !isLatest ? 'Only the latest version can be edited' : 'Edit this document'"
          @click="startEdit"
        >Edit</button>
        <button class="small" :disabled="text === null" @click="download">Download</button>
      </template>
      <button class="icon" aria-label="Close document" @click="close">✕</button>
    </header>

    <template v-if="shown">
      <div class="meta row small muted">
        <label class="row">
          Version
          <select :value="shown.version" aria-label="Version" :disabled="!!edit" @change="pick">
            <option v-for="v in [...versions].reverse()" :key="v.eventId" :value="v.version">
              {{ v.version }}{{ v.eventId === latest?.eventId ? " (latest)" : "" }}
            </option>
          </select>
        </label>
        <span>by {{ nameOf(room, shown.sender) }}, {{ when(shown.ts) }}</span>
        <span class="spacer" />
        <span>{{ shown.media.name }} · {{ formatSize(shown.media.size) }}</span>
      </div>
      <div v-if="!edit && others.length" class="notice row small" role="status">
        ✎ {{ othersNames }} {{ others.length === 1 ? "is" : "are" }} editing this document.
      </div>
      <div v-if="firstOther" class="older row small" role="alert">
        {{ nameOf(room, firstOther.userId) }} started editing first. Saving may replace their changes: you can cancel and leave it to them.
      </div>
      <div v-if="changed" class="older row small" role="alert">
        {{ nameOf(room, changed.sender) }} saved version {{ changed.version }} while you were editing. Saving replaces it with
        your text, as version {{ changed.version + 1 }}.
      </div>
      <div v-if="!isLatest && !edit" class="older row small">
        You're looking at an older version.
        <button class="link" @click="showLatest">Show the latest (version {{ latest?.version }})</button>
      </div>

      <div v-if="edit" class="editor">
        <input v-model="edit.title" class="title-input" aria-label="Title" maxlength="200" />
        <textarea v-model="edit.text" aria-label="Document text" spellcheck="true" />
        <p class="small muted">Editing version {{ edit.base.version }} · {{ kindHint }}</p>
      </div>
      <div v-else class="content">
        <p v-if="error" class="muted pad">Couldn't load this document: {{ error }}</p>
        <p v-else-if="text === null" class="muted pad">Loading…</p>
        <pre v-else-if="shown.kind === 'text' || (shown.kind === 'markdown' && source)" class="plain">{{ text }}</pre>
        <!-- eslint-disable-next-line vue/no-v-html -- sanitized by renderMarkdown -->
        <div v-else-if="shown.kind === 'markdown'" class="md doc" v-html="html" />
        <div v-else-if="table" class="csv">
          <table>
            <thead>
              <tr><th v-for="(cell, i) in table.header" :key="i">{{ cell }}</th></tr>
            </thead>
            <tbody>
              <tr v-for="(row, r) in table.body" :key="r">
                <td v-for="(cell, i) in row" :key="i">{{ cell }}</td>
              </tr>
            </tbody>
          </table>
          <p v-if="table.more" class="muted small pad">{{ table.more }} more rows: download the file to see them all.</p>
        </div>
      </div>
    </template>
    <p v-else class="muted pad">
      This document isn't in the loaded messages. Scroll up in the room to load older messages.
    </p>
  </aside>
</template>

<style scoped>
.panel { position: relative; background: var(--panel); border-left: 1px solid var(--border); display: flex; flex-direction: column; min-height: 0; min-width: 0; }
.resize-handle { position: absolute; left: -4px; top: 0; bottom: 0; width: 8px; cursor: col-resize; z-index: 2; touch-action: none; }
.resize-handle:hover, .resize-handle:focus-visible, .resizing .resize-handle { background: var(--accent-soft); outline: none; box-shadow: inset 2px 0 0 var(--accent); }
.resizing { user-select: none; }
header { height: 48px; flex-shrink: 0; padding: 0 0.75rem 0 1rem; gap: 0.5rem; box-shadow: 0 1px 0 rgba(0, 0, 0, 0.2); }
h3 { margin: 0; font-size: 1rem; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.kind { font-size: 1.05rem; }
.meta { padding: 0.5rem 1rem; gap: 0.75rem; border-bottom: 1px solid var(--border); flex-wrap: wrap; }
.meta label { gap: 0.35rem; }
.meta select { padding: 0.15rem 0.3rem; }
.older { padding: 0.45rem 1rem; gap: 0.5rem; background: var(--warn-soft); color: var(--warn); }
.notice { padding: 0.45rem 1rem; gap: 0.5rem; background: var(--accent-soft); color: var(--accent-text); }
.editor { flex: 1; display: flex; flex-direction: column; gap: 0.5rem; padding: 0.75rem 1rem; min-height: 0; }
.editor .title-input { font-weight: 600; margin: 0; }
.editor textarea {
  flex: 1; min-height: 12rem; resize: none; margin: 0;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.85rem; line-height: 1.5;
}
.editor p { margin: 0; }
.link { background: none; border: none; padding: 0; color: inherit; text-decoration: underline; cursor: pointer; }
.content { flex: 1; overflow: auto; min-height: 0; }
.doc { padding: 1rem 1.5rem 2rem; line-height: 1.55; max-width: 52rem; }
.plain { margin: 0; padding: 1rem 1.25rem; white-space: pre-wrap; word-break: break-word; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.85rem; }
.csv { padding: 0.75rem 1rem; }
.csv table { border-collapse: collapse; font-size: 0.88rem; }
.csv th, .csv td { border: 1px solid var(--border-strong); padding: 0.3rem 0.6rem; text-align: left; vertical-align: top; }
.csv th { background: var(--panel-alt); font-weight: 600; position: sticky; top: 0; }
.pad { padding: 1rem; }

/* Phones: the document is a full-screen sheet: no resize edge, and its header
   wraps rather than pushing the actions off the screen. */
@media (max-width: 48rem) {
  .panel { position: fixed; inset: 56px 0 0; z-index: 30; border-left: none; }
  .resize-handle { display: none; }
  header { height: auto; min-height: 48px; flex-wrap: wrap; row-gap: 0.35rem; padding: 0.4rem 0.6rem; }
  h3 { flex: 1 1 60%; }
  header .small { padding: 0.4rem 0.6rem; }
  .meta { padding: 0.45rem 0.75rem; gap: 0.4rem 0.75rem; }
  .doc { padding: 1rem 0.85rem 2rem; }
  .plain { padding: 0.75rem; }
  .csv { padding: 0.5rem; overflow-x: auto; }
  .editor { padding: 0.6rem 0.75rem max(0.75rem, env(safe-area-inset-bottom)); }
  .editor textarea { font-size: 1rem; }
}
</style>
