<script setup lang="ts">
import { onMounted, onUnmounted, ref } from "vue";
import { type Destination, admin, formatTs } from "../../lib/fcs";
import { errorText } from "../../lib/session";
import { notify } from "../../lib/store";

const mode = ref("");
const destinations = ref<Destination[]>([]);

async function load(): Promise<void> {
  try {
    const res = await admin.destinations();
    mode.value = res.mode;
    destinations.value = res.destinations;
  } catch (e) {
    notify(errorText(e), true);
  }
}

async function retry(d: Destination): Promise<void> {
  try {
    await admin.retry(d.destination);
    notify(`Retrying ${d.destination} now`);
    setTimeout(load, 1000);
  } catch (e) {
    notify(errorText(e), true);
  }
}

let timer: number | undefined;
onMounted(() => {
  void load();
  timer = window.setInterval(load, 5000);
});
onUnmounted(() => window.clearInterval(timer));
</script>

<template>
  <p class="muted">
    Federation mode: <b>{{ mode }}</b>. Servers this one delivers events to; refreshed every 5 seconds.
    Events for a server that is down are kept and sent when it comes back (with backoff, or now with Retry).
  </p>
  <table class="data">
    <thead><tr><th>Server</th><th>Status</th><th>Behind by</th><th>Failures</th><th>Next retry</th><th /></tr></thead>
    <tbody>
      <tr v-for="d in destinations" :key="d.destination">
        <td class="mono">{{ d.destination }}</td>
        <td>
          <span v-if="d.backing_off" class="badge danger">backing off</span>
          <span v-else-if="d.failures" class="badge warn">failing</span>
          <span v-else class="badge ok">ok</span>
        </td>
        <td>{{ d.stream_lag }} events</td>
        <td>{{ d.failures }}</td>
        <td class="small">{{ d.backing_off ? formatTs(d.retry_after_ts) : "—" }}</td>
        <td><button :disabled="!d.failures && !d.stream_lag" @click="retry(d)">Retry now</button></td>
      </tr>
    </tbody>
  </table>
  <p v-if="!destinations.length" class="muted">This server hasn't federated with anyone yet.</p>
</template>
