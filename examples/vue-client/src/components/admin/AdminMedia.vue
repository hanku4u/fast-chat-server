<script setup lang="ts">
import { onMounted, ref, watch } from "vue";
import { type AdminMedia, admin, formatTs } from "../../lib/fcs";
import { formatSize, mediaUrl } from "../../lib/media";
import { errorText } from "../../lib/session";
import { notify } from "../../lib/store";

const userId = ref("");
const quarantinedOnly = ref(false);
const media = ref<AdminMedia[]>([]);
const next = ref<number | undefined>();
const previews = ref<Record<string, string>>({});

async function load(from = 0): Promise<void> {
  try {
    const page = await admin.media({
      user_id: userId.value.trim() || undefined,
      quarantined: quarantinedOnly.value ? true : undefined,
      from,
      limit: 25,
    });
    media.value = from ? [...media.value, ...page.media] : page.media;
    next.value = page.next_from;
    for (const m of page.media) {
      if (m.content_type?.startsWith("image/") && !m.quarantined && !previews.value[m.media_id]) {
        mediaUrl(m.mxc)
          .then((url) => (previews.value = { ...previews.value, [m.media_id]: url }))
          .catch(() => {});
      }
    }
  } catch (e) {
    notify(errorText(e), true);
  }
}
let timer: number | undefined;
watch([userId, quarantinedOnly], () => {
  window.clearTimeout(timer);
  timer = window.setTimeout(() => load(), 250);
});
onMounted(() => load());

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
</script>

<template>
  <div class="row filters">
    <input v-model="userId" placeholder="Uploaded by (@user:server)" />
    <label class="inline"><input v-model="quarantinedOnly" type="checkbox" /> Quarantined only</label>
  </div>
  <table class="data">
    <thead><tr><th /><th>File</th><th>Uploader</th><th>Size</th><th>Uploaded</th><th /></tr></thead>
    <tbody>
      <tr v-for="m in media" :key="m.media_id">
        <td class="thumb"><img v-if="previews[m.media_id]" :src="previews[m.media_id]" alt="" /></td>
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
  <p v-if="!media.length" class="muted">No media.</p>
  <button v-if="next !== undefined" class="more" @click="load(next)">Load more</button>
</template>

<style scoped>
.filters { margin-bottom: 0.75rem; gap: 1rem; }
.filters input:not([type="checkbox"]) { width: 18rem; }
.thumb { width: 3.5rem; }
.thumb img { width: 3rem; height: 3rem; object-fit: cover; border-radius: 6px; }
.actions { white-space: nowrap; text-align: right; }
.actions button { margin-left: 0.3rem; }
.more { margin-top: 0.75rem; }
</style>
