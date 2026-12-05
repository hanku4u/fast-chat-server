<script setup lang="ts">
import { onMounted, onUnmounted } from "vue";

defineProps<{ title: string; wide?: boolean; flush?: boolean }>();
const emit = defineEmits<{ close: [] }>();

function onKey(e: KeyboardEvent): void {
  if (e.key === "Escape") emit("close");
}
onMounted(() => document.addEventListener("keydown", onKey));
onUnmounted(() => document.removeEventListener("keydown", onKey));
</script>

<template>
  <div class="backdrop" @mousedown.self="emit('close')">
    <div class="modal" :class="{ wide, flush }" role="dialog" aria-modal="true" :aria-label="title">
      <header class="row">
        <h2>{{ title }}</h2>
        <span class="spacer" />
        <button class="icon close" aria-label="Close" @click="emit('close')">✕</button>
      </header>
      <div class="content"><slot /></div>
      <footer v-if="$slots.footer" class="row"><span class="spacer" /><slot name="footer" /></footer>
    </div>
  </div>
</template>

<style scoped>
.backdrop {
  position: fixed; inset: 0; background: var(--backdrop);
  display: flex; align-items: flex-start; justify-content: center; padding-top: 8vh; z-index: 50;
}
.modal {
  background: var(--modal); border-radius: 8px; width: min(30rem, 94vw); max-height: 84vh;
  display: flex; flex-direction: column; box-shadow: var(--shadow); overflow: hidden;
}
.modal.wide { width: min(48rem, 94vw); }
header { padding: 1rem 1.1rem 0.6rem; }
h2 { margin: 0; font-size: 1.2rem; }
.close { font-size: 1.1rem; }
.content { padding: 0 1.1rem 1.1rem; overflow-y: auto; }
.flush .content { padding: 0; border-top: 1px solid var(--border); display: flex; flex-direction: column; }
.flush .content > * { flex: 1; min-height: 0; }
footer { padding: 0.8rem 1.1rem; background: var(--panel-alt); }
</style>
