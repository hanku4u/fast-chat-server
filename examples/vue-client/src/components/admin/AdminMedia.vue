<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { type AdminMedia, type AdminRemoteMedia, admin, formatTs } from "../../lib/fcs";
import { formatSize, mediaUrl } from "../../lib/media";
import { errorText } from "../../lib/session";
import { notify } from "../../lib/store";

type Source = "local" | "remote";
const source = ref<Source>("local");
const filter = ref("");
const quarantinedOnly = ref(false);
const media = ref<AdminMedia[]>([]);
const remote = ref<AdminRemoteMedia[]>([]);
const next = ref<number | undefined>();
const previews = ref<Record<string, string>>({});
const cacheDays = ref<number | null>(null);

const empty = computed(() => (source.value === "local" ? !media.value.length : !remote.value.length));

function preview(mxc: string, contentType: string | null, quarantined: boolean): void {
  if (contentType?.startsWith("image/") && !quarantined && !previews.value[mxc]) {
    mediaUrl(mxc)
      .then((url) => (previews.value = { ...previews.value, [mxc]: url }))
      .catch(() => {});
  }
}

async function load(from = 0): Promise<void> {
  const quarantined = quarantinedOnly.value ? true : undefined;
  const text = filter.value.trim() || undefined;
  try {
    if (source.value === "local") {
      const page = await admin.media({ user_id: text, quarantined, from, limit: 25 });
      media.value = from ? [...media.value, ...page.media] : page.media;
      next.value = page.next_from;
      for (const m of page.media) preview(m.mxc, m.content_type, m.quarantined);
    } else {
      const page = await admin.remoteMedia({ origin: text, quarantined, from, limit: 25 });
      remote.value = from ? [...remote.value, ...page.media] : page.media;
      next.value = page.next_from;
      for (const m of page.media) preview(m.mxc, m.content_type, m.quarantined);
    }
  } catch (e) {
    notify(errorText(e), true);
  }
}
let timer: number | undefined;
watch([filter, quarantinedOnly], () => {
  window.clearTimeout(timer);
  timer = window.setTimeout(() => load(), 250);
});
watch(source, () => {
  filter.value = "";
  void load();
});
onMounted(async () => {
  await load();
  cacheDays.value = (await admin.server().catch(() => null))?.media.remote.cache_days ?? null;
});

async function act(fn: () => Promise<unknown>, message: string): Promise<void> {
  try {
    await fn();
    notify(message);
    await load();
  } catch (e) {
    notify(errorText(e), true);
  }
}

function remove(m: AdminMedia): void {
  if (confirm(`Delete ${m.upload_name ?? m.media_id} permanently?`)) {
    void act(() => admin.deleteMedia(m.media_id), "Media deleted");
  }
}

function removeCopy(m: AdminRemoteMedia): void {
  if (confirm(`Remove the copy of ${m.upload_name ?? m.mxc}? It is fetched again if someone opens it; quarantine it to block it.`)) {
    void act(() => admin.deleteRemote(m.origin, m.media_id), "Copy removed");
  }
}

function purge(): void {
  const answer = prompt("Remove copies nobody has viewed for how many days? Quarantined copies are kept.", String(cacheDays.value || 30));
  if (answer === null) return;
  const days = Number(answer);
  if (!Number.isFinite(days) || days < 0) {
    notify("Enter a number of days", true);
    return;
  }
  admin
    .purgeRemote(days)
    .then((result) => {
      notify(`Removed ${result.removed} copies (${formatSize(result.bytes)})`);
      return load();
    })
    .catch((e) => notify(errorText(e), true));
}
</script>

<template>
  <div class="row filters">
    <div class="segmented" role="tablist">
      <button role="tab" :class="{ active: source === 'local' }" :aria-selected="source === 'local'" @click="source = 'local'">Uploaded here</button>
      <button role="tab" :class="{ active: source === 'remote' }" :aria-selected="source === 'remote'" @click="source = 'remote'">From other servers</button>
    </div>
    <input v-model="filter" :placeholder="source === 'local' ? 'Uploaded by (@user:server)' : 'From server (e.g. sales.example.com)'" />
    <label class="inline"><input v-model="quarantinedOnly" type="checkbox" /> Quarantined only</label>
    <span class="spacer" />
    <button v-if="source === 'remote'" @click="purge">Remove unused copies…</button>
  </div>
  <p v-if="source === 'remote'" class="small muted note">
    Images and files from other servers are copied here the first time someone opens them.
    <template v-if="cacheDays">Copies nobody has viewed for {{ cacheDays }} days are removed automatically and fetched again if needed.</template>
    <template v-else-if="cacheDays === 0">Copies are kept until removed here.</template>
    Quarantine a copy to block it on this server.
  </p>

  <table v-if="source === 'local'" class="data">
    <thead><tr><th /><th>File</th><th>Uploader</th><th>Size</th><th>Uploaded</th><th /></tr></thead>
    <tbody>
      <tr v-for="m in media" :key="m.media_id">
        <td class="thumb"><img v-if="previews[m.mxc]" :src="previews[m.mxc]" alt="" /></td>
        <td>
          {{ m.upload_name ?? "(no name)" }}
          <span v-if="m.quarantined" class="badge danger">quarantined</span>
          <div class="small muted mono">{{ m.mxc }} · {{ m.content_type }}</div>
        </td>
        <td class="small mono">{{ m.user_id ?? "—" }}</td>
        <td class="small">{{ formatSize(m.size) }}</td>
        <td class="small">{{ formatTs(m.created_ts) }}</td>
        <td class="actions">
          <button v-if="!m.quarantined" @click="act(() => admin.quarantine(m.media_id, true), 'Quarantined: downloads now fail')">Quarantine</button>
          <button v-else @click="act(() => admin.quarantine(m.media_id, false), 'Released from quarantine')">Release</button>
          <button class="danger" @click="remove(m)">Delete</button>
        </td>
      </tr>
    </tbody>
  </table>

  <table v-else class="data">
    <thead><tr><th /><th>File</th><th>From</th><th>Size</th><th>Last viewed</th><th /></tr></thead>
    <tbody>
      <tr v-for="m in remote" :key="m.mxc">
        <td class="thumb"><img v-if="previews[m.mxc]" :src="previews[m.mxc]" alt="" /></td>
        <td>
          {{ m.upload_name ?? "(no name)" }}
          <span v-if="m.quarantined" class="badge danger">quarantined</span>
          <div class="small muted mono">{{ m.mxc }} · {{ m.content_type }}</div>
        </td>
        <td class="small mono">{{ m.origin }}</td>
        <td class="small">{{ m.fetched_ts ? formatSize(m.size) : "not fetched" }}</td>
        <td class="small">{{ formatTs(m.last_access_ts) }}</td>
        <td class="actions">
          <button v-if="!m.quarantined" @click="act(() => admin.quarantineRemote(m.origin, m.media_id, true), 'Quarantined: blocked on this server')">Quarantine</button>
          <button v-else @click="act(() => admin.quarantineRemote(m.origin, m.media_id, false), 'Released from quarantine')">Release</button>
          <button v-if="!m.quarantined" class="danger" @click="removeCopy(m)">Remove copy</button>
        </td>
      </tr>
    </tbody>
  </table>

  <p v-if="empty" class="muted">{{ source === "local" ? "No media." : "No copies of other servers' media." }}</p>
  <button v-if="next !== undefined" class="more" @click="load(next)">Load more</button>
</template>

<style scoped>
.filters { margin-bottom: 0.75rem; gap: 1rem; flex-wrap: wrap; }
.filters input:not([type="checkbox"]) { width: 18rem; }
.segmented { display: inline-flex; border: 1px solid var(--border); border-radius: 6px; overflow: hidden; }
.segmented button { border: 0; border-radius: 0; background: transparent; padding: 0.35rem 0.8rem; }
.segmented button.active { background: var(--accent-soft); color: var(--accent); font-weight: 600; }
.note { margin: -0.25rem 0 0.75rem; }
.thumb { width: 3.5rem; }
.thumb img { width: 3rem; height: 3rem; object-fit: cover; border-radius: 6px; }
.actions { white-space: nowrap; text-align: right; }
.actions button { margin-left: 0.3rem; }
.more { margin-top: 0.75rem; }
</style>
