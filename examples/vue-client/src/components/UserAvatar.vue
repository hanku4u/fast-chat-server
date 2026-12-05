<script setup lang="ts">
// A user's or room's avatar (fetched through authenticated media), or initials.
import { computed, ref, watchEffect } from "vue";
import { mediaUrl } from "../lib/media";

const props = withDefaults(defineProps<{ name: string; mxc?: string | null; size?: number; agent?: boolean; square?: boolean }>(), {
  size: 32,
  mxc: null,
  agent: false,
  square: false,
});

const src = ref<string | null>(null);
watchEffect(async () => {
  src.value = null;
  if (props.mxc) {
    try {
      src.value = await mediaUrl(props.mxc);
    } catch {
      src.value = null;
    }
  }
});

const initials = computed(() => {
  const clean = props.name.replace(/^[@#!]/, "");
  // A space shows up to three initials, like "ET" for "Engineering Team".
  if (props.square) {
    const words = clean.split(/\s+/).filter(Boolean);
    if (words.length > 1) return words.slice(0, 3).map((w) => w[0].toUpperCase()).join("");
  }
  return (clean[0] ?? "?").toUpperCase();
});

const colour = computed(() => {
  let hash = 0;
  for (const ch of props.name) hash = (hash * 31 + ch.charCodeAt(0)) | 0;
  return `hsl(${Math.abs(hash) % 360} 55% 48%)`;
});
</script>

<template>
  <span
    class="avatar"
    :class="{ agent, square }"
    :style="{ width: `${size}px`, height: `${size}px`, fontSize: `${size * (initials.length > 1 ? 0.33 : 0.45)}px`, background: src ? 'none' : colour }"
    :title="name"
  >
    <img v-if="src" :src="src" alt="" />
    <template v-else>{{ initials }}</template>
  </span>
</template>

<style scoped>
.avatar {
  display: inline-flex; align-items: center; justify-content: center; flex-shrink: 0;
  border-radius: 50%; color: #fff; font-weight: 600; overflow: hidden; user-select: none;
}
.avatar.agent { border-radius: 30%; }
.avatar.square { border-radius: inherit; }
img { width: 100%; height: 100%; object-fit: cover; }
</style>
