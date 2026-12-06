<script setup lang="ts">
// The artifact panel: a document (Markdown, text or CSV) beside the chat, rendered,
// with its versions and a download. Opened from a document's card in the timeline.
import type { Room } from "matrix-js-sdk";
import { computed, ref, watch } from "vue";
import { artifactText, parseCsv, renderMarkdown, saveText } from "../lib/artifacts";
import { formatSize } from "../lib/media";
import { errorText, me, track } from "../lib/session";
import { artifactView, panel } from "../lib/store";
import { buildTimeline, nameOf } from "../lib/timeline";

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

function when(ts: number): string {
  return new Date(ts).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}
</script>

<template>
  <aside class="panel artifact-panel" aria-label="Document">
    <header class="row">
      <span class="kind" aria-hidden="true">{{ shown?.kind === "csv" ? "▦" : "📄" }}</span>
      <h3 :title="shown?.title">{{ shown?.title ?? "Document" }}</h3>
      <span class="spacer" />
      <button
        v-if="shown?.kind === 'markdown'"
        class="small"
        :aria-pressed="source"
        @click="source = !source"
      >{{ source ? "Preview" : "Source" }}</button>
      <button class="small" :disabled="text === null" @click="download">Download</button>
      <button class="icon" aria-label="Close document" @click="panel = 'none'">✕</button>
    </header>

    <template v-if="shown">
      <div class="meta row small muted">
        <label class="row">
          Version
          <select :value="shown.version" aria-label="Version" @change="pick">
            <option v-for="v in [...versions].reverse()" :key="v.eventId" :value="v.version">
              {{ v.version }}{{ v.eventId === latest?.eventId ? " (latest)" : "" }}
            </option>
          </select>
        </label>
        <span>by {{ nameOf(room, shown.sender) }}, {{ when(shown.ts) }}</span>
        <span class="spacer" />
        <span>{{ shown.media.name }} · {{ formatSize(shown.media.size) }}</span>
      </div>
      <div v-if="!isLatest" class="older row small">
        You're looking at an older version.
        <button class="link" @click="showLatest">Show the latest (version {{ latest?.version }})</button>
      </div>

      <div class="content">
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
.panel { background: var(--panel); border-left: 1px solid var(--border); display: flex; flex-direction: column; min-height: 0; min-width: 0; }
header { height: 48px; flex-shrink: 0; padding: 0 0.75rem 0 1rem; gap: 0.5rem; box-shadow: 0 1px 0 rgba(0, 0, 0, 0.2); }
h3 { margin: 0; font-size: 1rem; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.kind { font-size: 1.05rem; }
.meta { padding: 0.5rem 1rem; gap: 0.75rem; border-bottom: 1px solid var(--border); flex-wrap: wrap; }
.meta label { gap: 0.35rem; }
.meta select { padding: 0.15rem 0.3rem; }
.older { padding: 0.45rem 1rem; gap: 0.5rem; background: var(--warn-soft); color: var(--warn); }
.link { background: none; border: none; padding: 0; color: inherit; text-decoration: underline; cursor: pointer; }
.content { flex: 1; overflow: auto; min-height: 0; }
.doc { padding: 1rem 1.5rem 2rem; line-height: 1.55; max-width: 52rem; }
.plain { margin: 0; padding: 1rem 1.25rem; white-space: pre-wrap; word-break: break-word; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.85rem; }
.csv { padding: 0.75rem 1rem; }
.csv table { border-collapse: collapse; font-size: 0.88rem; }
.csv th, .csv td { border: 1px solid var(--border-strong); padding: 0.3rem 0.6rem; text-align: left; vertical-align: top; }
.csv th { background: var(--panel-alt); font-weight: 600; position: sticky; top: 0; }
.pad { padding: 1rem; }
</style>
